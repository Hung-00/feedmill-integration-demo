"""Lớp truy cập PostgreSQL (hệ thống đích / integration store)."""
import logging
import threading
import time

import psycopg
from psycopg.rows import dict_row

from . import config

log = logging.getLogger(__name__)
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_state (
    source      TEXT PRIMARY KEY,
    watermark   TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sales_order (
    order_id                TEXT PRIMARY KEY,
    customer_code           TEXT NOT NULL,
    customer_name           TEXT NOT NULL,
    order_date              DATE NOT NULL,
    requested_delivery_date DATE NOT NULL,
    status                  TEXT NOT NULL,
    total_kg                NUMERIC(12,2) NOT NULL,
    source_changed_at       TIMESTAMPTZ NOT NULL,
    synced_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sales_order_line (
    order_id     TEXT REFERENCES sales_order(order_id) ON DELETE CASCADE,
    line_no      INT,
    sku          TEXT NOT NULL,
    product_name TEXT NOT NULL,
    qty_kg       NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (order_id, line_no)
);
CREATE TABLE IF NOT EXISTS weighing_ticket (
    ticket_no        INT PRIMARY KEY,
    order_id         TEXT NOT NULL REFERENCES sales_order(order_id),
    truck_plate      TEXT,
    gross_kg         NUMERIC(12,2) NOT NULL,
    tare_kg          NUMERIC(12,2) NOT NULL,
    net_kg           NUMERIC(12,2) NOT NULL,
    weighed_at       TIMESTAMPTZ NOT NULL,
    reconcile_status TEXT NOT NULL,
    deviation_pct    NUMERIC(8,3) NOT NULL,
    synced_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS production_batch (
    batch_id            TEXT PRIMARY KEY,
    line                TEXT NOT NULL,
    recipe              TEXT NOT NULL,
    start_time          TIMESTAMP NOT NULL,
    end_time            TIMESTAMP NOT NULL,
    duration_min        NUMERIC(8,1) NOT NULL,
    target_kg           NUMERIC(12,2) NOT NULL,
    actual_kg           NUMERIC(12,2) NOT NULL,
    yield_deviation_pct NUMERIC(8,2) NOT NULL,
    moisture_pct        NUMERIC(5,2),
    quality_flag        TEXT NOT NULL,
    operator            TEXT,
    source_file         TEXT NOT NULL,
    loaded_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS etl_run (
    id            SERIAL PRIMARY KEY,
    source_file   TEXT NOT NULL,
    checksum      TEXT NOT NULL UNIQUE,
    rows_in       INT NOT NULL,
    rows_loaded   INT NOT NULL,
    rows_rejected INT NOT NULL,
    finished_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def conn() -> psycopg.Connection:
    """Mỗi thread một connection (psycopg connection không nên chia sẻ giữa các thread)."""
    c = getattr(_local, "conn", None)
    if c is None or c.closed:
        c = psycopg.connect(config.DATABASE_URL, autocommit=True, row_factory=dict_row, connect_timeout=5)
        _local.conn = c
    return c


def reset():
    c = getattr(_local, "conn", None)
    if c is not None:
        c.close()
    _local.conn = None


def init_schema(retries: int = 30):
    for attempt in range(1, retries + 1):
        try:
            conn().execute(SCHEMA)
            return
        except psycopg.OperationalError:
            log.warning("PostgreSQL chưa sẵn sàng (lần %d/%d)", attempt, retries)
            reset()
            time.sleep(2)
    raise RuntimeError("Không kết nối được PostgreSQL")


def ping():
    conn().execute("SELECT 1")


# ---------- watermark (incremental sync) ----------
def get_watermark(source: str, default: str) -> str:
    row = conn().execute("SELECT watermark FROM sync_state WHERE source=%s", (source,)).fetchone()
    return row["watermark"] if row else default


def set_watermark(source: str, value: str):
    conn().execute(
        """INSERT INTO sync_state (source, watermark) VALUES (%s, %s)
           ON CONFLICT (source) DO UPDATE SET watermark=EXCLUDED.watermark, updated_at=now()""",
        (source, value),
    )


# ---------- sales order ----------
def upsert_order(order: dict) -> bool:
    """Idempotent + chống ghi đè bởi message cũ đến muộn (so sánh source_changed_at).

    Trả về True nếu bản ghi được ghi, False nếu message là bản trùng/cũ hơn.
    """
    c = conn()
    with c.transaction():
        row = c.execute(
            """INSERT INTO sales_order (order_id, customer_code, customer_name, order_date,
                   requested_delivery_date, status, total_kg, source_changed_at)
               VALUES (%(order_id)s, %(customer_code)s, %(customer_name)s, %(order_date)s,
                   %(requested_delivery_date)s, %(status)s, %(total_kg)s, %(source_changed_at)s)
               ON CONFLICT (order_id) DO UPDATE SET
                   customer_code=EXCLUDED.customer_code, customer_name=EXCLUDED.customer_name,
                   order_date=EXCLUDED.order_date, requested_delivery_date=EXCLUDED.requested_delivery_date,
                   status=EXCLUDED.status, total_kg=EXCLUDED.total_kg,
                   source_changed_at=EXCLUDED.source_changed_at, synced_at=now()
               WHERE sales_order.source_changed_at < EXCLUDED.source_changed_at
               RETURNING order_id""",
            order,
        ).fetchone()
        if row is None:
            return False
        c.execute("DELETE FROM sales_order_line WHERE order_id=%s", (order["order_id"],))
        with c.cursor() as cur:
            cur.executemany(
                """INSERT INTO sales_order_line (order_id, line_no, sku, product_name, qty_kg)
                   VALUES (%(order_id)s, %(line_no)s, %(sku)s, %(product_name)s, %(qty_kg)s)""",
                [{"order_id": order["order_id"], **line} for line in order["lines"]],
            )
    return True


def get_order_total_kg(order_id: str) -> float | None:
    row = conn().execute("SELECT total_kg FROM sales_order WHERE order_id=%s", (order_id,)).fetchone()
    return float(row["total_kg"]) if row else None


# ---------- weighing ticket ----------
def insert_ticket(ticket: dict) -> bool:
    row = conn().execute(
        """INSERT INTO weighing_ticket (ticket_no, order_id, truck_plate, gross_kg, tare_kg, net_kg,
               weighed_at, reconcile_status, deviation_pct)
           VALUES (%(ticket_no)s, %(order_id)s, %(truck_plate)s, %(gross_kg)s, %(tare_kg)s, %(net_kg)s,
               %(weighed_at)s, %(reconcile_status)s, %(deviation_pct)s)
           ON CONFLICT (ticket_no) DO NOTHING
           RETURNING ticket_no""",
        ticket,
    ).fetchone()
    return row is not None


# ---------- ETL ----------
def etl_already_loaded(checksum: str) -> bool:
    return conn().execute("SELECT 1 FROM etl_run WHERE checksum=%s", (checksum,)).fetchone() is not None


def load_production_batches(source_file: str, checksum: str, records: list[dict], rows_in: int, rows_rejected: int):
    """Load cả file trong 1 transaction: hoặc vào hết, hoặc không vào gì."""
    c = conn()
    with c.transaction():
        with c.cursor() as cur:
            cur.executemany(
                """INSERT INTO production_batch (batch_id, line, recipe, start_time, end_time, duration_min,
                       target_kg, actual_kg, yield_deviation_pct, moisture_pct, quality_flag, operator, source_file)
                   VALUES (%(batch_id)s, %(line)s, %(recipe)s, %(start_time)s, %(end_time)s, %(duration_min)s,
                       %(target_kg)s, %(actual_kg)s, %(yield_deviation_pct)s, %(moisture_pct)s, %(quality_flag)s,
                       %(operator)s, %(source_file)s)
                   ON CONFLICT (batch_id) DO UPDATE SET
                       -- file export lại (đã sửa) thay thế TOÀN BỘ bản ghi cũ; cập nhật thiếu cột sẽ làm
                       -- yield_deviation_pct (tính theo target mới) mâu thuẫn với target_kg cũ
                       line=EXCLUDED.line, recipe=EXCLUDED.recipe, start_time=EXCLUDED.start_time,
                       end_time=EXCLUDED.end_time, duration_min=EXCLUDED.duration_min,
                       target_kg=EXCLUDED.target_kg, actual_kg=EXCLUDED.actual_kg,
                       yield_deviation_pct=EXCLUDED.yield_deviation_pct, moisture_pct=EXCLUDED.moisture_pct,
                       quality_flag=EXCLUDED.quality_flag, operator=EXCLUDED.operator,
                       source_file=EXCLUDED.source_file, loaded_at=now()""",
                [{**r, "source_file": source_file} for r in records],
            )
        c.execute(
            """INSERT INTO etl_run (source_file, checksum, rows_in, rows_loaded, rows_rejected)
               VALUES (%s, %s, %s, %s, %s)""",
            (source_file, checksum, rows_in, len(records), rows_rejected),
        )


# ---------- báo cáo ----------
def summary() -> dict:
    c = conn()
    one = lambda sql: c.execute(sql).fetchone()["n"]  # noqa: E731
    return {
        "sales_orders": one("SELECT count(*) AS n FROM sales_order"),
        "sales_orders_delivered": one("SELECT count(*) AS n FROM sales_order WHERE status='DELIVERED'"),
        "tickets_ok": one("SELECT count(*) AS n FROM weighing_ticket WHERE reconcile_status='OK'"),
        "tickets_deviation": one("SELECT count(*) AS n FROM weighing_ticket WHERE reconcile_status='DEVIATION'"),
        "production_batches": one("SELECT count(*) AS n FROM production_batch"),
        "watermarks": {r["source"]: r["watermark"] for r in c.execute("SELECT source, watermark FROM sync_state")},
    }


def recent_deviations(limit: int = 10) -> list[dict]:
    return conn().execute(
        """SELECT t.ticket_no, t.order_id, o.customer_name, t.truck_plate, o.total_kg AS ordered_kg,
                  t.net_kg, t.deviation_pct, t.weighed_at
           FROM weighing_ticket t JOIN sales_order o USING (order_id)
           WHERE t.reconcile_status='DEVIATION' ORDER BY t.weighed_at DESC LIMIT %s""",
        (limit,),
    ).fetchall()
