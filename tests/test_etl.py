from pathlib import Path

import pytest

from etl.production_etl import RowError, extract_transform, parse_decimal, run, transform_row, write_rejects

SAMPLE = Path(__file__).parent.parent / "data" / "inbox" / "MIXER_EXPORT_20261119.csv"


@pytest.mark.parametrize("raw,expected", [("3.987,5", 3987.5), ("4.000", 4000.0), ("12,1", 12.1), ("250", 250.0)])
def test_parse_decimal_eu_format(raw, expected):
    assert parse_decimal(raw) == expected


def row(**overrides):
    r = {"BatchID": "B1", "Line": "MIX-01", "Recipe": "FD-SOW", "StartTime": "19/11/2026 06:00",
         "EndTime": "19/11/2026 06:12", "TargetKg": "4.000", "ActualKg": "3.987,5", "MoisturePct": "12,1",
         "Operator": "An"}
    r.update(overrides)
    return r


def test_transform_row_ok():
    rec = transform_row(row())
    assert rec["duration_min"] == 12.0
    assert rec["yield_deviation_pct"] == -0.31
    assert rec["quality_flag"] == "OK"


def test_quality_flags():
    assert transform_row(row(MoisturePct="14,2"))["quality_flag"] == "HIGH_MOISTURE"
    assert transform_row(row(ActualKg="3.800"))["quality_flag"] == "YIELD_DEVIATION"


@pytest.mark.parametrize("overrides,msg", [
    ({"ActualKg": ""}, "thiếu ActualKg"),
    ({"EndTime": "19/11/2026 05:00"}, "EndTime phải sau"),
    ({"StartTime": "19/11/2026 2:00 PM"}, "định dạng"),
    ({"TargetKg": "abc"}, "số không hợp lệ"),
])
def test_invalid_rows(overrides, msg):
    with pytest.raises(RowError, match=msg):
        transform_row(row(**overrides))


def test_sample_file():
    records, rejects, rows_in = extract_transform(SAMPLE)
    assert rows_in == 11
    assert len(records) == 7
    assert {r["line"] for r in rejects} == {7, 8, 10, 11}  # thiếu số, giờ ngược, trùng BatchID, sai định dạng giờ


HEADER = "BatchID;Line;Recipe;StartTime;EndTime;TargetKg;ActualKg;MoisturePct;Operator"


def test_row_with_extra_columns_is_rejected_and_written(tmp_path):
    f = tmp_path / "inbox" / "X.csv"
    f.parent.mkdir()
    ok = "B1;MIX-01;FD-SOW;19/11/2026 06:00;19/11/2026 06:12;4.000;3.987,5;12,1;An"
    extra = "B2;MIX-01;FD-SOW;19/11/2026 07:00;19/11/2026 07:12;4.000;3.990,0;12,0;Nguyễn; Văn An"  # ';' lạc
    f.write_text("\n".join([HEADER, ok, extra]), encoding="utf-8")
    records, rejects, _ = extract_transform(f)
    assert [r["batch_id"] for r in records] == ["B1"]
    assert rejects[0]["line"] == 3 and "thừa 1 cột" in rejects[0]["reason"]
    header = write_rejects(f, rejects).read_text(encoding="utf-8-sig").splitlines()[0]
    assert header.endswith("_extra_columns")


def test_dry_run_writes_no_files(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / SAMPLE.name).write_bytes(SAMPLE.read_bytes())
    assert run(inbox, dry_run=True) == 4
    assert not (tmp_path / "rejects").exists()
