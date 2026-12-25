"""Client gọi hệ thống nguồn: ERP (REST/JSON) và trạm cân (SOAP/XML)."""
import logging
import time
from typing import Callable

import httpx

from . import config, metrics
from .errors import RetryableError
from .mapping import parse_soap_fault, parse_weighbridge_response

log = logging.getLogger(__name__)


def _request_with_retry(client: httpx.Client, target: str, method: str, url: str, attempts: int = 3,
                        inspect_5xx: Callable[[httpx.Response], str | None] | None = None,
                        **kwargs) -> httpx.Response:
    """Retry với exponential backoff cho lỗi mạng và 5xx; lỗi 4xx thì báo ngay.

    inspect_5xx(resp): tuỳ chọn, đọc body của phản hồi 5xx. Ném lỗi để dừng retry ngay
    (lỗi vĩnh viễn), hoặc trả về chuỗi mô tả để ghi log rồi retry như các lỗi 5xx khác.
    """
    for attempt in range(1, attempts + 1):
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.TransportError as e:
            metrics.inc("http_errors_total", target=target)
            reason = f"{type(e).__name__}: {e}"
        else:
            if resp.status_code < 500:
                resp.raise_for_status()
                return resp
            metrics.inc("http_errors_total", target=target)
            detail = inspect_5xx(resp) if inspect_5xx else None
            reason = f"HTTP {resp.status_code}" + (f" – {detail}" if detail else "")
        if attempt < attempts:
            delay = 0.5 * 2 ** attempt
            log.warning("%s %s %s lỗi (%s) – thử lại sau %.1fs", target, method, url, reason, delay)
            time.sleep(delay)
    raise RetryableError(f"{target} không phản hồi sau {attempts} lần thử ({reason})")


class ErpClient:
    def __init__(self):
        self.http = httpx.Client(base_url=config.ERP_URL, timeout=10)

    def get_changed_orders(self, changed_since: str, limit: int = 200) -> list[dict]:
        resp = _request_with_retry(self.http, "erp", "GET", "/api/v1/sales-orders",
                                   params={"changed_since": changed_since, "limit": limit})
        return resp.json()["value"]

    def update_status(self, order_id: str, status: str, attempts: int = 3):
        _request_with_retry(self.http, "erp", "POST", f"/api/v1/sales-orders/{order_id}/status",
                            attempts=attempts, json={"STATUS": status})


SOAP_GET_TICKETS = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <GetTickets xmlns="http://feedmill.local/weighbridge">
      <SinceTicketNo>{since}</SinceTicketNo>
    </GetTickets>
  </soap:Body>
</soap:Envelope>"""


def _soap_fault_on_5xx(resp: httpx.Response) -> str | None:
    """SOAP 1.1 trả Fault kèm HTTP 500. soap:Client = request sai → retry vô ích → báo lỗi ngay;
    soap:Server = lỗi phía trạm cân, có thể tạm thời → trả về mô tả để retry như lỗi 5xx khác."""
    fault = parse_soap_fault(resp.content)
    if fault is None:
        return None
    if fault.is_client_fault:
        raise fault
    return str(fault)


class WeighbridgeClient:
    def __init__(self):
        self.http = httpx.Client(base_url=config.WEIGHBRIDGE_URL, timeout=10)

    def get_tickets(self, since_ticket_no: int) -> list[dict]:
        resp = _request_with_retry(
            self.http, "weighbridge", "POST", "/WeighbridgeService.asmx",
            inspect_5xx=_soap_fault_on_5xx,
            content=SOAP_GET_TICKETS.format(since=int(since_ticket_no)),
            headers={"Content-Type": "text/xml; charset=utf-8",
                     "SOAPAction": "http://feedmill.local/weighbridge/GetTickets"},
        )
        return parse_weighbridge_response(resp.content)
