import pytest
from fastapi.testclient import TestClient

from integration import api, config

REPLAY = "/admin/dlq/q.sales_order.dlq/replay"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "STARTUP_PROBLEMS", [])
    monkeypatch.setattr(api, "WORKERS", {})
    return TestClient(api.app)


def test_liveness_does_not_depend_on_db_or_broker(client):
    # Không có DB/RabbitMQ trong môi trường test, liveness vẫn phải OK
    r = client.get("/health/live")
    assert r.status_code == 200
    assert r.json()["checks"] == {"startup": "ok"}


def test_liveness_fails_when_startup_self_check_failed(client, monkeypatch):
    monkeypatch.setattr(api, "STARTUP_PROBLEMS", ["giả lập bản phát hành lỗi"])
    r = client.get("/health/live")
    assert r.status_code == 503
    assert r.json()["status"] == "fail"


def test_admin_api_requires_valid_token(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "s3cret")
    assert client.post(REPLAY).status_code == 401
    assert client.post(REPLAY, headers={"X-Admin-Token": "sai"}).status_code == 401


def test_admin_api_disabled_when_no_token_configured(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "")
    assert client.post(REPLAY, headers={"X-Admin-Token": "bat-ky"}).status_code == 403


def test_admin_api_with_valid_token(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "s3cret")
    monkeypatch.setattr(api.broker, "replay_dlq", lambda queue, limit: 3)
    r = client.post(REPLAY, headers={"X-Admin-Token": "s3cret"})
    assert r.json() == {"queue": "q.sales_order.dlq", "replayed": 3}
