"""Xử lý message từ queue: map → ghi DB → (nếu cần) ghi ngược về ERP."""
import functools
import logging

import psycopg

from . import config, db, mapping, metrics
from .connectors import ErpClient
from .errors import RetryableError

log = logging.getLogger(__name__)
_erp = ErpClient()


def db_errors_are_retryable(fn):
    @functools.wraps(fn)
    def wrapper(payload):
        try:
            return fn(payload)
        except psycopg.OperationalError as e:
            db.reset()
            raise RetryableError(f"Lỗi kết nối DB: {e}") from e
    return wrapper


@db_errors_are_retryable
def handle_sales_order(raw: dict):
    order = mapping.map_erp_order(raw, config.UNIT_ALIASES)
    if db.upsert_order(order):
        log.info("Đơn %s (%s) → %s, %.0f kg", order["order_id"], order["customer_name"],
                 order["status"], order["total_kg"])
    else:
        metrics.inc("messages_skipped_stale_total", route="erp.sales_order.changed")


@db_errors_are_retryable
def handle_weighing_ticket(raw: dict):
    ticket = mapping.map_ticket(raw)
    ordered_kg = db.get_order_total_kg(ticket["order_id"])
    if ordered_kg is None:
        # Phiếu cân tới trước đơn hàng (2 luồng độc lập) → chờ rồi thử lại
        raise RetryableError(f"Đơn {ticket['order_id']} chưa được đồng bộ từ ERP")

    status, deviation = mapping.reconcile(ordered_kg, ticket["net_kg"], config.RECONCILE_TOLERANCE_PCT)
    if db.insert_ticket({**ticket, "reconcile_status": status, "deviation_pct": deviation}):
        metrics.inc("tickets_reconciled_total", status=status)  # message retry/replay không đếm trùng

    if status == "OK":
        # Write-back 2 chiều. Chỉ gọi 1 lần: lỗi → RetryableError → retry qua TTL queue,
        # không retry tại chỗ (sẽ chặn consumer và heartbeat của RabbitMQ). ERP idempotent nên gọi lại an toàn.
        _erp.update_status(ticket["order_id"], "DELIVERED", attempts=1)
        log.info("Phiếu %s khớp đơn %s (lệch %.2f%%) → ERP: DELIVERED",
                 ticket["ticket_no"], ticket["order_id"], deviation)
    else:
        log.warning("Phiếu %s LỆCH %.2f%% so với đơn %s (đặt %.0f kg, cân %.0f kg) – cần kiểm tra",
                    ticket["ticket_no"], deviation, ticket["order_id"], ordered_kg, ticket["net_kg"])


HANDLERS = {
    "erp.sales_order.changed": handle_sales_order,
    "weighbridge.ticket.created": handle_weighing_ticket,
}
