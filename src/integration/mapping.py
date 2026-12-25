"""Data mapping & transformation: định dạng hệ thống nguồn → canonical model.

Thuần hàm (không I/O) để unit test dễ dàng.
"""
from datetime import datetime

# XML đến từ hệ thống bên ngoài → parse bằng defusedxml (chặn entity expansion / XXE)
from defusedxml import ElementTree as ET

from .errors import MappingError, SoapFaultError

UNIT_TO_KG = {"KG": 1.0, "BAG": 25.0, "TON": 1000.0}
ORDER_STATUSES = {"OPEN", "DELIVERED", "CANCELLED"}

SOAP_NS = {
    "soap": "http://schemas.xmlsoap.org/soap/envelope/",
    "wb": "http://feedmill.local/weighbridge",
}


def _sap_date(value: str, field: str) -> str:
    try:
        return datetime.strptime(value, "%Y%m%d").date().isoformat()
    except (TypeError, ValueError):
        raise MappingError(f"{field}='{value}' không đúng định dạng YYYYMMDD")


def map_erp_order(raw: dict, unit_aliases: dict[str, str] | None = None) -> dict:
    """ERP Sales Order (field SAP) → canonical SalesOrder, quy đổi mọi số lượng về kg."""
    aliases = unit_aliases or {}
    order_id = raw.get("VBELN", "?")
    try:
        lines = []
        for item in raw["ITEMS"]:
            unit = str(item["VRKME"]).strip().upper()
            unit = aliases.get(unit, unit)
            if unit not in UNIT_TO_KG:
                raise MappingError(f"Đơn {order_id}: đơn vị tính '{item['VRKME']}' không được hỗ trợ")
            qty = float(item["KWMENG"])
            if qty <= 0:
                raise MappingError(f"Đơn {order_id}: số lượng phải > 0 (dòng {item['POSNR']})")
            lines.append({
                "line_no": int(item["POSNR"]),
                "sku": item["MATNR"].strip(),
                "product_name": item["MAKTX"].strip(),
                "qty_kg": round(qty * UNIT_TO_KG[unit], 2),
            })
        if not lines:
            raise MappingError(f"Đơn {order_id}: không có dòng hàng")
        if raw["STATUS"] not in ORDER_STATUSES:
            raise MappingError(f"Đơn {order_id}: trạng thái '{raw['STATUS']}' không hợp lệ")
        return {
            "order_id": raw["VBELN"],
            "customer_code": raw["KUNNR"],
            "customer_name": raw["NAME1"].strip(),
            "order_date": _sap_date(raw["ERDAT"], "ERDAT"),
            "requested_delivery_date": _sap_date(raw["VDATU"], "VDATU"),
            "status": raw["STATUS"],
            "total_kg": round(sum(l["qty_kg"] for l in lines), 2),
            "lines": lines,
            "source_changed_at": raw["CHANGED_AT"],
        }
    except MappingError:
        raise
    except KeyError as e:
        raise MappingError(f"Đơn {order_id}: thiếu trường bắt buộc {e}") from e
    except (TypeError, ValueError, AttributeError) as e:  # vd. KWMENG='abc', MATNR=None
        raise MappingError(f"Đơn {order_id}: dữ liệu không hợp lệ ({e})") from e


def _fault_error(fault) -> SoapFaultError:
    return SoapFaultError((fault.findtext("faultcode") or "").strip(),
                          (fault.findtext("faultstring") or "").strip())


def parse_soap_fault(xml_text: str | bytes) -> SoapFaultError | None:
    """Trả về lỗi nếu body là SOAP Fault; None nếu không phải (kể cả khi body không phải XML)."""
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, ValueError):  # ValueError: defusedxml chặn nội dung nguy hiểm
        return None
    fault = root.find(".//soap:Fault", SOAP_NS)
    return _fault_error(fault) if fault is not None else None


def parse_weighbridge_response(xml_text: str | bytes) -> list[dict]:
    """SOAP GetTicketsResponse → list dict (giá trị vẫn là chuỗi, chưa ép kiểu)."""
    root = ET.fromstring(xml_text)
    fault = root.find(".//soap:Fault", SOAP_NS)
    if fault is not None:
        raise _fault_error(fault)
    return [
        {child.tag.split("}", 1)[-1]: (child.text or "").strip() for child in ticket}
        for ticket in root.iterfind(".//wb:Ticket", SOAP_NS)
    ]


def map_ticket(raw: dict) -> dict:
    try:
        ticket_no = int(raw["TicketNo"])
        gross = float(raw["GrossKg"])
        tare = float(raw["TareKg"])
        order_id = raw["OrderRef"].strip()
        weighed_at = datetime.fromisoformat(raw["WeighedAt"]).isoformat()
    except (KeyError, ValueError, AttributeError) as e:
        raise MappingError(f"Phiếu cân {raw.get('TicketNo', '?')} không hợp lệ: {e}")
    net = gross - tare
    if net <= 0:
        raise MappingError(f"Phiếu cân {ticket_no}: khối lượng tịnh <= 0 (gross={gross}, tare={tare})")
    return {
        "ticket_no": ticket_no,
        "order_id": order_id,
        "truck_plate": raw.get("TruckPlate", "").strip(),
        "gross_kg": gross,
        "tare_kg": tare,
        "net_kg": net,
        "weighed_at": weighed_at,
    }


def reconcile(ordered_kg: float, net_kg: float, tolerance_pct: float = 0.5) -> tuple[str, float]:
    """So khối lượng cân thực tế với khối lượng đặt hàng."""
    if ordered_kg <= 0:
        raise MappingError("Khối lượng đặt hàng phải > 0")
    deviation = round((net_kg - ordered_kg) / ordered_kg * 100, 3)
    return ("OK" if abs(deviation) <= tolerance_pct else "DEVIATION"), deviation
