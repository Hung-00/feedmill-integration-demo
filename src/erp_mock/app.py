"""Mock ERP – API đơn bán hàng (Sales Order) theo kiểu SAP: VBELN, KUNNR, MATNR, KWMENG, VRKME...

- Tự sinh đơn mới định kỳ để có dữ liệu chảy qua hệ thống.
- ERP_BAD_DATA_RATE: tỉ lệ đơn do nhân viên nhập đơn vị tính "BAO" (thay vì "BAG")
  → mapping v1 không hiểu → message vào dead-letter queue (demo xử lý sự cố).
- ERP_FAIL_RATE > 0: trả 503 ngẫu nhiên → demo retry/backoff phía integration.
"""
import os
import random
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

ORDER_INTERVAL = float(os.getenv("ERP_ORDER_INTERVAL", "8"))
FAIL_RATE = float(os.getenv("ERP_FAIL_RATE", "0"))
BAD_DATA_RATE = float(os.getenv("ERP_BAD_DATA_RATE", "0.1"))

CUSTOMERS = [
    ("C1001", "Trại heo Minh Phát - Đồng Nai"),
    ("C1002", "HTX chăn nuôi Tân Thành - Bình Dương"),
    ("C1003", "Trại gà Phú An - Long An"),
    ("C1004", "Đại lý cám Hòa Bình - Tây Ninh"),
    ("C1005", "Trang trại tôm Năm Căn - Cà Mau"),
]
# (mã vật tư, tên, đơn vị bán)
MATERIALS = [
    ("FD-PIG-STARTER", "Cám heo con tập ăn", "BAG"),
    ("FD-PIG-GROWER", "Cám heo thịt", "BAG"),
    ("FD-SOW", "Cám heo nái", "BAG"),
    ("FD-LAYER", "Cám gà đẻ", "TON"),
    ("FD-BROILER", "Cám gà thịt", "TON"),
    ("FD-SHRIMP", "Thức ăn tôm", "BAG"),
]
ALLOWED_STATUS = {"OPEN", "DELIVERED", "CANCELLED"}

_orders: dict[str, dict] = {}
_lock = threading.Lock()
_seq = 4500000000


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def create_random_order() -> dict:
    global _seq
    now = datetime.now(timezone.utc)
    items = []
    for i, (matnr, maktx, unit) in enumerate(random.sample(MATERIALS, k=random.randint(1, 2)), start=1):
        qty = random.randint(40, 300) if unit == "BAG" else round(random.uniform(2, 10), 1)
        items.append({"POSNR": f"{i * 10:06d}", "MATNR": matnr, "MAKTX": maktx, "KWMENG": qty, "VRKME": unit})
    bag_items = [it for it in items if it["VRKME"] == "BAG"]
    if bag_items and random.random() < BAD_DATA_RATE:
        bag_items[0]["VRKME"] = "BAO"  # lỗi nhập liệu thực tế: đơn vị tiếng Việt
    kunnr, name1 = random.choice(CUSTOMERS)
    with _lock:
        _seq += 1
        order = {
            "VBELN": str(_seq),
            "KUNNR": kunnr,
            "NAME1": name1,
            "ERDAT": now.strftime("%Y%m%d"),
            "VDATU": (now + timedelta(days=random.randint(1, 5))).strftime("%Y%m%d"),
            "STATUS": "OPEN",
            "ITEMS": items,
            "CHANGED_AT": _now_iso(),
        }
        _orders[order["VBELN"]] = order
    return order


def _generator(stop: threading.Event):
    while not stop.wait(ORDER_INTERVAL):
        create_random_order()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    for _ in range(3):
        create_random_order()
    threading.Thread(target=_generator, args=(stop,), daemon=True, name="order-generator").start()
    yield
    stop.set()


app = FastAPI(title="Mock ERP – Sales Orders", lifespan=lifespan)


def _maybe_fail():
    if FAIL_RATE and random.random() < FAIL_RATE:
        raise HTTPException(503, "ERP đang bảo trì / quá tải")


@app.get("/health")
def health():
    return {"status": "ok", "orders": len(_orders)}


@app.get("/api/v1/sales-orders")
def list_orders(
    changed_since: str | None = Query(None, description="ISO-8601, trả các đơn có CHANGED_AT > giá trị này"),
    status: str | None = None,
    limit: int = Query(100, ge=1, le=500),
):
    _maybe_fail()
    with _lock:
        rows = sorted(_orders.values(), key=lambda o: o["CHANGED_AT"])
    if changed_since:
        try:
            since = datetime.fromisoformat(changed_since)
        except ValueError:
            raise HTTPException(400, "changed_since không đúng định dạng ISO-8601")
        rows = [o for o in rows if datetime.fromisoformat(o["CHANGED_AT"]) > since]
    if status:
        rows = [o for o in rows if o["STATUS"] == status]
    rows = rows[:limit]
    return {"value": rows, "count": len(rows)}


@app.get("/api/v1/sales-orders/{vbeln}")
def get_order(vbeln: str):
    _maybe_fail()
    order = _orders.get(vbeln)
    if not order:
        raise HTTPException(404, f"Không tìm thấy đơn {vbeln}")
    return order


class StatusUpdate(BaseModel):
    STATUS: str


@app.post("/api/v1/sales-orders/{vbeln}/status")
def update_status(vbeln: str, body: StatusUpdate):
    _maybe_fail()
    if body.STATUS not in ALLOWED_STATUS:
        raise HTTPException(422, f"STATUS phải thuộc {sorted(ALLOWED_STATUS)}")
    with _lock:
        order = _orders.get(vbeln)
        if not order:
            raise HTTPException(404, f"Không tìm thấy đơn {vbeln}")
        if order["STATUS"] != body.STATUS:
            order["STATUS"] = body.STATUS
            order["CHANGED_AT"] = _now_iso()
        return order


@app.post("/api/v1/sales-orders", status_code=201)
def create_order():
    """Tạo nhanh 1 đơn ngẫu nhiên (tiện khi demo)."""
    return create_random_order()
