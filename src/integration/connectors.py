"""Client gọi hệ thống nguồn: ERP (REST/JSON) và trạm cân (SOAP/XML)."""
import logging
import time

import httpx

from . import config, metrics
from .errors import RetryableError
from .mapping import parse_weighbridge_response

log = logging.getLogger(__name__)


def _request_with_retry(client: httpx.Client, target: str, method: str, url: str,
                        attempts: int = 3, **kwargs) -> httpx.Response:
    """Retry với exponential backoff cho lỗi mạng và 5xx; lỗi 4xx thì báo ngay."""
    for attempt in range(1, attempts + 1):
        try:
            resp = client.request(method, url, **kwargs)
            if resp.status_code < 500:
                resp.raise_for_status()
                return resp
            reason = f"HTTP {resp.status_code}"
        except httpx.TransportError as e:
            reason = f"{type(e).__name__}: {e}"
        metrics.inc("http_errors_total", target=target)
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

    def update_status(self, order_id: str, status: str):
        _request_with_retry(self.http, "erp", "POST", f"/api/v1/sales-orders/{order_id}/status",
                            json={"STATUS": status})


SOAP_GET_TICKETS = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <GetTickets xmlns="http://deheus.local/weighbridge">
      <SinceTicketNo>{since}</SinceTicketNo>
    </GetTickets>
  </soap:Body>
</soap:Envelope>"""


class WeighbridgeClient:
    def __init__(self):
        self.http = httpx.Client(base_url=config.WEIGHBRIDGE_URL, timeout=10)

    def get_tickets(self, since_ticket_no: int) -> list[dict]:
        resp = _request_with_retry(
            self.http, "weighbridge", "POST", "/WeighbridgeService.asmx",
            content=SOAP_GET_TICKETS.format(since=int(since_ticket_no)),
            headers={"Content-Type": "text/xml; charset=utf-8",
                     "SOAPAction": "http://deheus.local/weighbridge/GetTickets"},
        )
        return parse_weighbridge_response(resp.content)
