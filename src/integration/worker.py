"""Entrypoint của integration service.

Chạy 3 thread nền + Ops API:
  - erp-poller          : kéo đơn thay đổi từ ERP (incremental theo watermark) → publish
  - weighbridge-poller  : gọi SOAP trạm cân lấy phiếu mới → publish
  - consumer            : xử lý message từ queue → DB / ghi ngược ERP
"""
import logging
import threading
import time
from typing import Callable

import uvicorn

from . import broker, config, db, metrics, selfcheck
from .api import STARTUP_PROBLEMS, WORKERS, app
from .connectors import ErpClient, WeighbridgeClient
from .handlers import HANDLERS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
)
logging.getLogger("pika").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("integration")


def sync_erp_orders(erp: ErpClient, pub: broker.Publisher) -> int:
    source = "erp.sales_order"
    since = db.get_watermark(source, "1970-01-01T00:00:00+00:00")
    orders = erp.get_changed_orders(since)
    for o in orders:
        # message_id = khoá + phiên bản → phía nhận có thể nhận diện bản trùng
        pub.publish("erp.sales_order.changed", o, message_id=f"SO-{o['VBELN']}@{o['CHANGED_AT']}")
        db.set_watermark(source, o["CHANGED_AT"])  # chỉ tiến watermark sau khi broker đã confirm
    return len(orders)


def sync_weighbridge_tickets(wb: WeighbridgeClient, pub: broker.Publisher) -> int:
    source = "weighbridge.ticket"
    since = int(db.get_watermark(source, "0"))
    tickets = wb.get_tickets(since)
    for t in tickets:
        pub.publish("weighbridge.ticket.created", t, message_id=f"WB-{t['TicketNo']}")
        db.set_watermark(source, t["TicketNo"])
    return len(tickets)


def poll_loop(name: str, sync: Callable[[broker.Publisher], int]):
    pub = None
    while True:
        try:
            pub = pub or broker.Publisher()
            started = time.monotonic()
            n = sync(pub)
            metrics.inc("poll_runs_total", source=name)
            metrics.set_gauge("poll_last_duration_seconds", round(time.monotonic() - started, 3), source=name)
            metrics.set_gauge("poll_last_success_timestamp", time.time(), source=name)
            if n:
                log.info("%s: đã publish %d bản ghi", name, n)
            pub.sleep(config.POLL_INTERVAL)
        except Exception as e:
            metrics.inc("poll_failures_total", source=name)
            log.error("%s: chu kỳ đồng bộ lỗi: %s", name, e)
            if pub:
                pub.close()
            pub = None
            db.reset()
            time.sleep(config.POLL_INTERVAL)


def consumer_loop():
    while True:
        try:
            broker.consume(HANDLERS)
        except Exception as e:
            log.error("Consumer mất kết nối: %s – kết nối lại sau 5s", e)
            time.sleep(5)


def start_thread(name: str, target, *args):
    t = threading.Thread(target=target, args=args, name=name, daemon=True)
    t.start()
    WORKERS[name] = t


def main():
    log.info("Integration service v%s khởi động (unit aliases: %s)", config.APP_VERSION, config.UNIT_ALIASES or "-")
    problems = selfcheck.startup_problems(config.UNIT_ALIASES, config.RECONCILE_TOLERANCE_PCT,
                                          config.POLL_INTERVAL, config.FAIL_HEALTHCHECK)
    if problems:
        # Bản lỗi KHÔNG chạy poller/consumer → không chạm vào dữ liệu; health trả 503 để bị rollback
        STARTUP_PROBLEMS.extend(problems)
        log.error("Self-check không đạt, không khởi động poller/consumer: %s", "; ".join(problems))
    else:
        db.init_schema()
        erp, wb = ErpClient(), WeighbridgeClient()
        start_thread("consumer", consumer_loop)
        start_thread("erp-poller", poll_loop, "erp", lambda pub: sync_erp_orders(erp, pub))
        start_thread("weighbridge-poller", poll_loop, "weighbridge", lambda pub: sync_weighbridge_tickets(wb, pub))
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning")


if __name__ == "__main__":
    main()
