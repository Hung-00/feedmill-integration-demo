import httpx
import pytest

from integration import connectors
from integration.errors import RetryableError, SoapFaultError


def fault_xml(code: str, text: str) -> bytes:
    return f"""<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
<soap:Fault><faultcode>soap:{code}</faultcode><faultstring>{text}</faultstring></soap:Fault>
</soap:Body></soap:Envelope>""".encode()


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(connectors.time, "sleep", lambda s: None)


def weighbridge_returning(response: httpx.Response):
    calls = []

    def handler(request):
        calls.append(request)
        return response

    client = connectors.WeighbridgeClient()
    client.http = httpx.Client(base_url="http://wb", transport=httpx.MockTransport(handler))
    return client, calls


def test_soap_client_fault_fails_fast_with_fault_message():
    # SOAP 1.1 trả Fault kèm HTTP 500; lỗi phía client thì retry cũng vô ích
    client, calls = weighbridge_returning(httpx.Response(500, content=fault_xml("Client", "SinceTicketNo sai")))
    with pytest.raises(SoapFaultError, match="SinceTicketNo sai") as exc:
        client.get_tickets(0)
    assert exc.value.is_client_fault
    assert len(calls) == 1


def test_soap_server_fault_is_retried_and_detail_kept():
    client, calls = weighbridge_returning(httpx.Response(500, content=fault_xml("Server", "DB trạm cân bận")))
    with pytest.raises(RetryableError, match="DB trạm cân bận"):
        client.get_tickets(0)
    assert len(calls) == 3


def test_plain_500_without_soap_body_is_retried():
    client, calls = weighbridge_returning(httpx.Response(500, text="<html>IIS error</html>"))
    with pytest.raises(RetryableError, match="HTTP 500"):
        client.get_tickets(0)
    assert len(calls) == 3


def test_erp_write_back_from_consumer_does_not_retry_in_place():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    erp = connectors.ErpClient()
    erp.http = httpx.Client(base_url="http://erp", transport=httpx.MockTransport(handler))
    with pytest.raises(RetryableError):
        erp.update_status("4500000001", "DELIVERED", attempts=1)
    assert len(calls) == 1  # phần retry giao cho TTL queue, không chặn consumer
