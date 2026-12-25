"""Mock trạm cân xe tải – hệ thống legacy chỉ hỗ trợ SOAP/XML.

Định kỳ "cân" một xe chở đơn hàng OPEN của ERP và sinh phiếu cân (ticket).
~15% phiếu có khối lượng lệch > 0.5% so với đơn → integration phải gắn cờ DEVIATION.

SOAP operation: GetTickets(SinceTicketNo) tại POST /WeighbridgeService.asmx
"""
import os
import random
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Request, Response

ERP_URL = os.getenv("ERP_URL", "http://localhost:8001")
TICKET_INTERVAL = float(os.getenv("TICKET_INTERVAL", "10"))
DEVIATION_RATE = float(os.getenv("DEVIATION_RATE", "0.15"))
# Giới hạn số phiếu giữ trong RAM (lớn hơn ERP_MAX_ORDERS để không cân lại đơn ERP vẫn còn giữ)
MAX_TICKETS = int(os.getenv("WB_MAX_TICKETS", "5000"))

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
WB_NS = "http://feedmill.local/weighbridge"
# Trạm cân chỉ quan tâm khối lượng thực, nên hiểu cả "BAO"
UNIT_KG = {"BAG": 25, "BAO": 25, "TON": 1000, "KG": 1}

_tickets: list[dict] = []
_ticketed: dict[str, None] = {}  # tập có thứ tự (dict) → bỏ được phần tử cũ nhất
_lock = threading.Lock()
# Số phiếu khởi điểm tăng theo thời gian (1 số/giây): nếu đánh số lại từ đầu sau khi restart,
# phiếu mới sẽ có số <= watermark của integration → bị bỏ qua, hoặc trùng số phiếu cũ → bị ON CONFLICT bỏ qua.
_seq = int(time.time()) - 1_700_000_000


def _random_plate() -> str:
    return f"{random.choice(['51C', '60C', '61C', '62C', '70C'])}-{random.randint(100, 999)}.{random.randint(10, 99)}"


def generate_ticket() -> dict | None:
    global _seq
    r = httpx.get(f"{ERP_URL}/api/v1/sales-orders", params={"status": "OPEN", "limit": 500}, timeout=5)
    r.raise_for_status()
    candidates = [o for o in r.json()["value"] if o["VBELN"] not in _ticketed]
    if not candidates:
        return None
    order = candidates[0]
    expected = sum(it["KWMENG"] * UNIT_KG.get(it["VRKME"], 0) for it in order["ITEMS"])
    if random.random() < DEVIATION_RATE:
        factor = random.uniform(0.97, 0.985)  # thiếu hàng / cân sai
    else:
        factor = random.uniform(0.998, 1.002)
    net = round(expected * factor)
    tare = random.randint(9000, 14000)
    with _lock:
        _seq += 1
        ticket = {
            "TicketNo": _seq,
            "TruckPlate": _random_plate(),
            "OrderRef": order["VBELN"],
            "GrossKg": tare + net,
            "TareKg": tare,
            "WeighedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        _tickets.append(ticket)
        _ticketed[order["VBELN"]] = None
        if len(_tickets) > MAX_TICKETS:
            del _tickets[: len(_tickets) - MAX_TICKETS]
        while len(_ticketed) > MAX_TICKETS:
            del _ticketed[next(iter(_ticketed))]
    return ticket


def _generator(stop: threading.Event):
    while not stop.wait(TICKET_INTERVAL):
        try:
            generate_ticket()
        except httpx.HTTPError as e:
            print(f"[weighbridge] không đọc được ERP: {e}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    threading.Thread(target=_generator, args=(stop,), daemon=True, name="ticket-generator").start()
    yield
    stop.set()


app = FastAPI(title="Mock Weighbridge (SOAP legacy)", lifespan=lifespan)


def _envelope(body_el: ET.Element) -> Response:
    env = ET.Element(f"{{{SOAP_NS}}}Envelope")
    ET.SubElement(env, f"{{{SOAP_NS}}}Body").append(body_el)
    ET.register_namespace("soap", SOAP_NS)
    ET.register_namespace("", WB_NS)
    xml = ET.tostring(env, encoding="utf-8", xml_declaration=True)
    return Response(xml, media_type="text/xml; charset=utf-8")


def _fault(code: str, message: str) -> Response:
    fault = ET.Element(f"{{{SOAP_NS}}}Fault")
    ET.SubElement(fault, "faultcode").text = f"soap:{code}"
    ET.SubElement(fault, "faultstring").text = message
    resp = _envelope(fault)
    resp.status_code = 500
    return resp


@app.get("/health")
def health():
    return {"status": "ok", "tickets": len(_tickets)}


@app.post("/WeighbridgeService.asmx")
async def soap_endpoint(request: Request):
    try:
        root = ET.fromstring(await request.body())
    except ET.ParseError:
        return _fault("Client", "Request XML không hợp lệ")
    if root.find(f".//{{{WB_NS}}}GetTickets") is None:
        return _fault("Client", "Operation không được hỗ trợ (chỉ có GetTickets)")
    since_el = root.find(f".//{{{WB_NS}}}SinceTicketNo")
    try:
        since = int(since_el.text) if since_el is not None and since_el.text else 0
    except ValueError:
        return _fault("Client", "SinceTicketNo phải là số nguyên")

    with _lock:
        rows = [t for t in _tickets if t["TicketNo"] > since][:100]

    resp = ET.Element(f"{{{WB_NS}}}GetTicketsResponse")
    tickets_el = ET.SubElement(resp, f"{{{WB_NS}}}Tickets")
    for t in rows:
        t_el = ET.SubElement(tickets_el, f"{{{WB_NS}}}Ticket")
        for key, value in t.items():
            ET.SubElement(t_el, f"{{{WB_NS}}}{key}").text = str(value)
    return _envelope(resp)
