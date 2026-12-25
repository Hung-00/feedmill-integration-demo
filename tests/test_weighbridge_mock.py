from weighbridge_mock import app as wb


class FakeErpResponse:
    def __init__(self, orders):
        self._orders = orders

    def raise_for_status(self):
        pass

    def json(self):
        return {"value": self._orders, "count": len(self._orders)}


def _order(vbeln):
    return {"VBELN": vbeln, "ITEMS": [{"KWMENG": 100, "VRKME": "BAG"}]}


def test_ticket_store_is_capped_and_never_reweighs_tracked_orders(monkeypatch):
    open_orders = [_order(v) for v in ("1", "2", "3")]
    monkeypatch.setattr(wb.httpx, "get", lambda *a, **k: FakeErpResponse(open_orders))
    monkeypatch.setattr(wb, "MAX_TICKETS", 2)
    monkeypatch.setattr(wb, "_tickets", [])
    monkeypatch.setattr(wb, "_ticketed", {})

    refs = [wb.generate_ticket()["OrderRef"] for _ in range(3)]

    assert refs == ["1", "2", "3"]  # mỗi đơn chỉ cân 1 lần
    assert [t["OrderRef"] for t in wb._tickets] == ["2", "3"]
    assert list(wb._ticketed) == ["2", "3"]
