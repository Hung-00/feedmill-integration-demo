"""Mock ERP – API đơn bán hàng (Sales Order) theo kiểu SAP: VBELN, KUNNR, MATNR, KWMENG, VRKME...

- Tự sinh đơn mới định kỳ để có dữ liệu chảy qua hệ thống.
- ERP_BAD_DATA_RATE: tỉ lệ đơn do nhân viên nhập đơn vị tính "BAO" (thay vì "BAG")
  → mapping v1 không hiểu → message vào dead-letter queue (demo xử lý sự cố).
- Tỉ lệ lỗi 503 (chaos) chỉnh được LÚC ĐANG CHẠY qua POST /admin/chaos → demo retry/backoff phía
  integration mà không cần restart (restart mock sẽ làm mất toàn bộ đơn trong bộ nhớ).
"""
import os
import random
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

ORDER_INTERVAL = float(os.getenv("ERP_ORDER_INTERVAL", "8"))
BAD_DATA_RATE = float(os.getenv("ERP_BAD_DATA_RATE", "0.1"))
# Mock giữ đơn trong RAM: chỉ giữ N đơn mới nhất, nếu không thì chạy dài ngày (vd. trên AWS)
# sẽ tốn RAM mãi và mỗi lần poll phải sort toàn bộ lịch sử đơn
MAX_ORDERS = int(os.getenv("ERP_MAX_ORDERS", "2000"))
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

_chaos = {"fail_rate": float(os.getenv("ERP_FAIL_RATE", "0"))}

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

def _initial_seq() -> int:
    """Số đơn khởi điểm tăng theo thời gian (10 số/giây). Mock lưu đơn trong RAM nên khi khởi động lại
    mà đánh số lại từ đầu sẽ cấp trùng số đơn cũ → ghi đè đơn đã đồng bộ ở hệ thống đích.
    (ERP thật lưu bộ đếm này bền vững trong DB.)"""
    return 4_000_000_000 + int((time.time() - 1_700_000_000) * 10)


_orders: dict[str, dict] = {}
_lock = threading.Lock()
_seq = _initial_seq()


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
        while len(_orders) > MAX_ORDERS:
            del _orders[next(iter(_orders))]  # dict giữ thứ tự chèn → phần tử đầu là đơn cũ nhất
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
    fail_rate = _chaos["fail_rate"]
    if fail_rate and random.random() < fail_rate:
        raise HTTPException(503, "ERP đang bảo trì / quá tải")


@app.get("/health")
def health():
    return {"status": "ok", "orders": len(_orders), "chaos": _chaos}


class ChaosSettings(BaseModel):
    fail_rate: float = Field(ge=0, le=1, description="Tỉ lệ request bị trả 503 (0 = tắt)")


@app.get("/admin/chaos")
def get_chaos():
    return _chaos


@app.post("/admin/chaos")
def set_chaos(body: ChaosSettings, x_admin_token: str | None = Header(None)):
    """Bật/tắt lỗi giả lập lúc đang chạy (cần header X-Admin-Token)."""
    if not ADMIN_TOKEN:
        raise HTTPException(403, "Admin API đang tắt (chưa cấu hình ADMIN_TOKEN)")
    if not secrets.compare_digest((x_admin_token or "").encode(), ADMIN_TOKEN.encode()):
        raise HTTPException(401, "Sai hoặc thiếu header X-Admin-Token")
    _chaos["fail_rate"] = body.fail_rate
    return _chaos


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
