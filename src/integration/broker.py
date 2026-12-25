"""RabbitMQ: topology, publisher (có publisher confirm) và consumer (retry + DLQ).

Topology:
  feedmill.integration (topic) ──rk──► q.sales_order / q.weighing_ticket
  feedmill.retry (topic) ──► q.retry.5s (TTL 5s) ──dead-letter──► feedmill.integration   (retry có trễ)
  feedmill.dlx (topic) ──► q.*.dlq                                                    (lỗi vĩnh viễn)
"""
import json
import logging
import time
from typing import Callable

import pika

from . import config, metrics
from .errors import RetryableError

log = logging.getLogger(__name__)

EXCHANGE = "feedmill.integration"
RETRY_EXCHANGE = "feedmill.retry"
DLX = "feedmill.dlx"
RETRY_QUEUE = "q.retry.5s"
RETRY_DELAY_MS = 5000
MAX_RETRIES = 5

ROUTES = {
    "erp.sales_order.changed": "q.sales_order",
    "weighbridge.ticket.created": "q.weighing_ticket",
}


def all_queues() -> list[str]:
    return [*ROUTES.values(), *(q + ".dlq" for q in ROUTES.values()), RETRY_QUEUE]


def connect(retries: int = 30) -> pika.BlockingConnection:
    params = pika.URLParameters(config.RABBITMQ_URL)
    params.heartbeat = 30
    params.blocked_connection_timeout = 30
    for attempt in range(1, retries + 1):
        try:
            return pika.BlockingConnection(params)
        except pika.exceptions.AMQPConnectionError:
            if attempt == retries:
                raise
            log.warning("RabbitMQ chưa sẵn sàng (lần %d/%d)", attempt, retries)
            time.sleep(2)


def declare_topology(ch):
    ch.exchange_declare(EXCHANGE, "topic", durable=True)
    ch.exchange_declare(RETRY_EXCHANGE, "topic", durable=True)
    ch.exchange_declare(DLX, "topic", durable=True)
    ch.queue_declare(RETRY_QUEUE, durable=True,
                     arguments={"x-message-ttl": RETRY_DELAY_MS, "x-dead-letter-exchange": EXCHANGE})
    ch.queue_bind(RETRY_QUEUE, RETRY_EXCHANGE, "#")
    for rk, queue in ROUTES.items():
        ch.queue_declare(queue, durable=True, arguments={"x-dead-letter-exchange": DLX})
        ch.queue_bind(queue, EXCHANGE, rk)
        ch.queue_declare(queue + ".dlq", durable=True)
        ch.queue_bind(queue + ".dlq", DLX, rk)


def _props(message_id=None, headers=None) -> pika.BasicProperties:
    return pika.BasicProperties(
        delivery_mode=2,  # persistent
        content_type="application/json",
        message_id=message_id,
        headers=headers or {},
        app_id=f"integration/{config.APP_VERSION}",
    )


class Publisher:
    def __init__(self):
        self.conn = connect()
        self.ch = self.conn.channel()
        declare_topology(self.ch)
        self.ch.confirm_delivery()  # basic_publish ném lỗi nếu broker không xác nhận

    def publish(self, routing_key: str, payload: dict, message_id: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.ch.basic_publish(EXCHANGE, routing_key, body, _props(message_id), mandatory=True)
        metrics.inc("messages_published_total", route=routing_key)

    def sleep(self, seconds: float):
        """Sleep nhưng vẫn xử lý heartbeat để connection không bị broker đóng."""
        self.conn.sleep(seconds)

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


def consume(handlers: dict[str, Callable[[dict], None]]):
    conn = connect()
    try:
        ch = conn.channel()
        declare_topology(ch)
        ch.basic_qos(prefetch_count=10)
        # Bản copy gửi sang retry/DLQ phải được broker xác nhận TRƯỚC khi ack message gốc;
        # nếu không, broker sập đúng lúc đó sẽ làm mất message (phá vỡ at-least-once).
        ch.confirm_delivery()

        def dead_letter(method, props, body, reason: str):
            headers = {**(props.headers or {}), "x-error": reason[:500], "x-failed-by": config.APP_VERSION}
            ch.basic_publish(DLX, method.routing_key, body, _props(props.message_id, headers), mandatory=True)
            ch.basic_ack(method.delivery_tag)
            metrics.inc("messages_dead_lettered_total", route=method.routing_key)
            # Token cố định để CloudWatch metric filter / grep đếm được số message vào DLQ
            log.error("[%s] DEAD_LETTER route=%s: %s", props.message_id, method.routing_key, reason)

        def on_message(ch_, method, props, body):
            rk = method.routing_key
            retries = int((props.headers or {}).get("x-retry", 0))
            try:
                handlers[rk](json.loads(body))
                ch.basic_ack(method.delivery_tag)
                metrics.inc("messages_processed_total", route=rk)
            except RetryableError as e:
                if retries < MAX_RETRIES:
                    log.warning("[%s] %s → retry %d/%d sau %ds", props.message_id, e, retries + 1, MAX_RETRIES,
                                RETRY_DELAY_MS // 1000)
                    headers = {**(props.headers or {}), "x-retry": retries + 1, "x-last-error": str(e)[:500]}
                    ch.basic_publish(RETRY_EXCHANGE, rk, body, _props(props.message_id, headers), mandatory=True)
                    ch.basic_ack(method.delivery_tag)
                    metrics.inc("messages_retried_total", route=rk)
                else:
                    dead_letter(method, props, body, f"retries exhausted: {e}")
            except Exception as e:  # MappingError hoặc lỗi không lường trước → không retry vô hạn
                dead_letter(method, props, body, f"{type(e).__name__}: {e}")

        for queue in ROUTES.values():
            ch.basic_consume(queue, on_message)
        log.info("Consumer đang lắng nghe %s", list(ROUTES.values()))
        ch.start_consuming()
    finally:
        try:
            conn.close()  # tránh rò rỉ connection mỗi lần consumer_loop kết nối lại
        except Exception:
            pass


def queue_depths() -> dict[str, int]:
    conn = connect(retries=1)
    try:
        ch = conn.channel()
        return {q: ch.queue_declare(q, passive=True).method.message_count for q in all_queues()}
    finally:
        conn.close()


def replay_dlq(dlq: str, limit: int = 100) -> int:
    """Đẩy message từ DLQ trở lại luồng chính (sau khi đã sửa nguyên nhân gốc)."""
    if dlq not in [q + ".dlq" for q in ROUTES.values()]:
        raise ValueError(f"'{dlq}' không phải DLQ hợp lệ")
    conn = connect(retries=1)
    try:
        ch = conn.channel()
        ch.confirm_delivery()
        moved = 0
        while moved < limit:
            method, props, body = ch.basic_get(dlq)
            if method is None:
                break
            # Bỏ các header retry/lỗi cũ để message được xử lý như mới
            headers = {k: v for k, v in (props.headers or {}).items() if not k.startswith("x-")}
            ch.basic_publish(EXCHANGE, method.routing_key, body, _props(props.message_id, headers))
            ch.basic_ack(method.delivery_tag)
            moved += 1
        metrics.inc("messages_replayed_total", value=moved, queue=dlq)
        return moved
    finally:
        conn.close()
