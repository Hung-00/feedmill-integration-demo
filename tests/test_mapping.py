import pytest

from integration.errors import MappingError, SoapFaultError
from integration.mapping import map_erp_order, map_ticket, parse_weighbridge_response, reconcile


def erp_order(**overrides):
    order = {
        "VBELN": "4500000001", "KUNNR": "C1001", "NAME1": " Trại heo Minh Phát ",
        "ERDAT": "20261119", "VDATU": "20261121", "STATUS": "OPEN",
        "CHANGED_AT": "2026-11-19T06:00:00.000000+00:00",
        "ITEMS": [
            {"POSNR": "000010", "MATNR": "FD-PIG-GROWER", "MAKTX": "Cám heo thịt", "KWMENG": 200, "VRKME": "BAG"},
            {"POSNR": "000020", "MATNR": "FD-LAYER", "MAKTX": "Cám gà đẻ", "KWMENG": 2.5, "VRKME": "TON"},
        ],
    }
    order.update(overrides)
    return order


def test_map_erp_order_converts_units_to_kg():
    o = map_erp_order(erp_order())
    assert o["order_id"] == "4500000001"
    assert o["customer_name"] == "Trại heo Minh Phát"
    assert o["order_date"] == "2026-11-19"
    assert [l["qty_kg"] for l in o["lines"]] == [5000.0, 2500.0]
    assert o["total_kg"] == 7500.0


def test_unknown_unit_is_mapping_error():
    raw = erp_order()
    raw["ITEMS"][0]["VRKME"] = "BAO"
    with pytest.raises(MappingError, match="BAO"):
        map_erp_order(raw)


def test_unit_alias_fixes_local_unit():
    raw = erp_order()
    raw["ITEMS"][0]["VRKME"] = "bao"
    assert map_erp_order(raw, {"BAO": "BAG"})["total_kg"] == 7500.0


def test_missing_field_and_bad_date():
    raw = erp_order()
    del raw["KUNNR"]
    with pytest.raises(MappingError, match="KUNNR"):
        map_erp_order(raw)
    with pytest.raises(MappingError, match="ERDAT"):
        map_erp_order(erp_order(ERDAT="19/11/2026"))


def test_non_numeric_quantity_is_mapping_error():
    # Trước đây lọt ra ValueError chung chung; giờ được phân loại đúng là lỗi dữ liệu
    raw = erp_order()
    raw["ITEMS"][0]["KWMENG"] = "abc"
    with pytest.raises(MappingError, match="không hợp lệ"):
        map_erp_order(raw)


def test_unknown_status_is_mapping_error():
    with pytest.raises(MappingError, match="trạng thái"):
        map_erp_order(erp_order(STATUS="SHIPPED"))


SOAP_OK = b"""<?xml version='1.0' encoding='utf-8'?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
<GetTicketsResponse xmlns="http://feedmill.local/weighbridge"><Tickets>
<Ticket><TicketNo>70001</TicketNo><TruckPlate>51C-123.45</TruckPlate><OrderRef>4500000001</OrderRef>
<GrossKg>19510</GrossKg><TareKg>12000</TareKg><WeighedAt>2026-11-19T08:00:00+00:00</WeighedAt></Ticket>
</Tickets></GetTicketsResponse></soap:Body></soap:Envelope>"""


def test_parse_soap_and_map_ticket():
    [raw] = parse_weighbridge_response(SOAP_OK)
    assert raw["TicketNo"] == "70001"
    t = map_ticket(raw)
    assert t["net_kg"] == 7510.0
    assert t["order_id"] == "4500000001"


def test_soap_fault_raises():
    fault = b"""<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
    <soap:Fault><faultcode>soap:Client</faultcode><faultstring>boom</faultstring></soap:Fault>
    </soap:Body></soap:Envelope>"""
    with pytest.raises(SoapFaultError, match="boom") as exc:
        parse_weighbridge_response(fault)
    assert exc.value.is_client_fault


def test_xml_entity_expansion_is_blocked():
    # XML từ hệ thống ngoài: entity expansion ("billion laughs") phải bị chặn
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>&b;</soap:Body></soap:Envelope>"""
    with pytest.raises(ValueError):  # defusedxml.EntitiesForbidden
        parse_weighbridge_response(bomb)


def test_ticket_with_negative_net_is_rejected():
    with pytest.raises(MappingError):
        map_ticket({"TicketNo": "1", "GrossKg": "100", "TareKg": "200", "OrderRef": "x",
                    "WeighedAt": "2026-11-19T08:00:00+00:00"})


@pytest.mark.parametrize("net,expected", [(7510, "OK"), (7462.5, "OK"), (7400, "DEVIATION"), (7600, "DEVIATION")])
def test_reconcile_tolerance(net, expected):
    status, _ = reconcile(7500, net, tolerance_pct=0.5)
    assert status == expected
