import pytest
from fastapi.testclient import TestClient

from erp_mock import app as erp

TOKEN = {"X-Admin-Token": "s3cret"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(erp, "ADMIN_TOKEN", "s3cret")
    monkeypatch.setitem(erp._chaos, "fail_rate", 0.0)
    return TestClient(erp.app)  # không dùng `with` → không chạy lifespan (thread sinh đơn)


def test_chaos_requires_token(client):
    assert client.post("/admin/chaos", json={"fail_rate": 1}).status_code == 401


def test_chaos_is_toggled_at_runtime_without_restart(client):
    erp.create_random_order()
    assert client.get("/api/v1/sales-orders").status_code == 200
    assert client.post("/admin/chaos", json={"fail_rate": 1}, headers=TOKEN).json() == {"fail_rate": 1.0}
    assert client.get("/api/v1/sales-orders").status_code == 503
    client.post("/admin/chaos", json={"fail_rate": 0}, headers=TOKEN)
    assert client.get("/api/v1/sales-orders").status_code == 200


def test_chaos_rejects_invalid_rate(client):
    assert client.post("/admin/chaos", json={"fail_rate": 2}, headers=TOKEN).status_code == 422


def test_order_store_keeps_only_latest_orders(monkeypatch):
    monkeypatch.setattr(erp, "MAX_ORDERS", 3)
    monkeypatch.setattr(erp, "_orders", {})
    created = [erp.create_random_order()["VBELN"] for _ in range(5)]
    assert list(erp._orders) == created[-3:]


def test_restarted_mock_does_not_reuse_order_numbers(monkeypatch):
    monkeypatch.setattr(erp.time, "time", lambda: 1_800_000_000.0)
    last_before_restart = erp._initial_seq() + 9  # 9 đơn/giây, gấp ~70 lần tốc độ sinh đơn thật (1 đơn/8 giây)
    monkeypatch.setattr(erp.time, "time", lambda: 1_800_000_001.0)
    assert erp._initial_seq() > last_before_restart
