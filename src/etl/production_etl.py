"""ETL batch: file CSV xuất từ hệ thống điều khiển dây chuyền trộn (mixer) → bảng production_batch.

Extract  : đọc CSV (dấu ';', số thập phân dấu ',', ngày dd/mm/yyyy – đúng kiểu export của thiết bị VN/EU)
Transform: validate, chuẩn hoá kiểu, tính thời lượng mẻ, % hao hụt, gắn cờ chất lượng (độ ẩm > 13%)
Load     : upsert trong 1 transaction; file đã load (theo SHA-256) sẽ bị bỏ qua → chạy lại an toàn
Dòng lỗi : ghi ra data/rejects/<file>.rejects.csv kèm lý do, không chặn cả file

Cách chạy:
  python -m etl.production_etl data/inbox            # load vào PostgreSQL
  python -m etl.production_etl data/inbox --dry-run  # chỉ validate, không cần DB
"""
import argparse
import csv
import hashlib
import sys
from datetime import datetime
from pathlib import Path

MAX_MOISTURE_PCT = 13.0
MAX_YIELD_DEVIATION_PCT = 2.0
REQUIRED = ["BatchID", "Line", "Recipe", "StartTime", "EndTime", "TargetKg", "ActualKg"]
EXTRA_COLUMNS = "_extra_columns"  # tên cột chứa giá trị thừa khi một dòng có nhiều cột hơn header


class RowError(ValueError):
    pass


def parse_decimal(value: str) -> float:
    """Định dạng số kiểu EU của thiết bị: '.' = phân cách nghìn, ',' = thập phân.
    '3.987,5' → 3987.5 ; '4.000' → 4000.0 ; '12,1' → 12.1
    """
    s = value.strip().replace(" ", "").replace(".", "").replace(",", ".")
    return float(s)


def parse_datetime(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%d/%m/%Y %H:%M")


def transform_row(row: dict) -> dict:
    errors = [f"thiếu {f}" for f in REQUIRED if not (row.get(f) or "").strip()]
    if errors:
        raise RowError("; ".join(errors))
    try:
        start, end = parse_datetime(row["StartTime"]), parse_datetime(row["EndTime"])
    except ValueError:
        raise RowError("thời gian không đúng định dạng dd/mm/yyyy HH:MM")
    try:
        target, actual = parse_decimal(row["TargetKg"]), parse_decimal(row["ActualKg"])
        moisture = parse_decimal(row["MoisturePct"]) if (row.get("MoisturePct") or "").strip() else None
    except ValueError:
        raise RowError("giá trị số không hợp lệ")

    if end <= start:
        raise RowError("EndTime phải sau StartTime")
    if target <= 0 or actual <= 0:
        raise RowError("TargetKg/ActualKg phải > 0")

    deviation = round((actual - target) / target * 100, 2)
    flags = []
    if moisture is not None and moisture > MAX_MOISTURE_PCT:
        flags.append("HIGH_MOISTURE")
    if abs(deviation) > MAX_YIELD_DEVIATION_PCT:
        flags.append("YIELD_DEVIATION")
    return {
        "batch_id": row["BatchID"].strip(),
        "line": row["Line"].strip(),
        "recipe": row["Recipe"].strip(),
        "start_time": start,
        "end_time": end,
        "duration_min": round((end - start).total_seconds() / 60, 1),
        "target_kg": target,
        "actual_kg": actual,
        "yield_deviation_pct": deviation,
        "moisture_pct": moisture,
        "quality_flag": ",".join(flags) or "OK",
        "operator": (row.get("Operator") or "").strip() or None,
    }


def extract_transform(path: Path) -> tuple[list[dict], list[dict], int]:
    records, rejects, seen = [], [], set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, delimiter=";", restkey=EXTRA_COLUMNS))
    for line_no, row in enumerate(rows, start=2):  # dòng 1 là header
        extra = row.pop(EXTRA_COLUMNS, None)
        try:
            if extra:
                raise RowError(f"thừa {len(extra)} cột so với header (dấu ';' lạc trong dữ liệu?)")
            rec = transform_row(row)
            if rec["batch_id"] in seen:
                raise RowError(f"BatchID {rec['batch_id']} bị trùng trong file")
            seen.add(rec["batch_id"])
            records.append(rec)
        except RowError as e:
            reject = {"line": line_no, "reason": str(e), **row}
            if extra:
                reject[EXTRA_COLUMNS] = ";".join(extra)
            rejects.append(reject)
    return records, rejects, len(rows)


def write_rejects(path: Path, rejects: list[dict]) -> Path:
    out_dir = path.parent.parent / "rejects"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{path.stem}.rejects.csv"
    # Hợp tất cả các cột (giữ thứ tự): dòng thiếu/thừa cột không làm hỏng file reject
    fieldnames = list(dict.fromkeys(k for r in rejects for k in r))
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, delimiter=";")
        writer.writeheader()
        writer.writerows(rejects)
    return out


def run(target: Path, dry_run: bool = False) -> int:
    files = sorted(target.glob("*.csv")) if target.is_dir() else [target]
    if not files:
        print(f"Không có file CSV nào trong {target}")
        return 0
    if not dry_run:
        from integration import db  # import trễ: chế độ dry-run không cần psycopg/DB
        db.init_schema()

    total_rejected = 0
    for path in files:
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        if not dry_run and db.etl_already_loaded(checksum):
            print(f"[SKIP] {path.name}: đã load trước đó (checksum {checksum[:12]}…)")
            continue

        records, rejects, rows_in = extract_transform(path)
        total_rejected += len(rejects)
        flagged = [r for r in records if r["quality_flag"] != "OK"]

        # Ghi file reject TRƯỚC khi commit DB: nếu ghi file lỗi thì file chưa bị đánh dấu "đã load"
        # → lần chạy sau xử lý lại, không bị mất danh sách dòng lỗi. Dry-run không ghi gì cả.
        out = write_rejects(path, rejects) if rejects and not dry_run else None
        if not dry_run:
            db.load_production_batches(path.name, checksum, records, rows_in, len(rejects))
        mode = "DRY-RUN" if dry_run else "LOADED"
        print(f"[{mode}] {path.name}: đọc {rows_in}, hợp lệ {len(records)}, loại {len(rejects)}, "
              f"cảnh báo chất lượng {len(flagged)}")
        for r in flagged:
            print(f"   ⚠ {r['batch_id']} ({r['line']}/{r['recipe']}): {r['quality_flag']} "
                  f"– ẩm {r['moisture_pct']}%, lệch {r['yield_deviation_pct']}%")
        for rj in rejects:
            print(f"   ✗ dòng {rj['line']} ({rj.get('BatchID') or '?'}): {rj['reason']}")
        if out:
            print(f"   → chi tiết dòng lỗi: {out}")
    return total_rejected


def main():
    parser = argparse.ArgumentParser(description="ETL dữ liệu mẻ trộn từ dây chuyền sản xuất")
    parser.add_argument("path", type=Path, help="File CSV hoặc thư mục chứa CSV")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ validate, không ghi DB")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    run(args.path, args.dry_run)


if __name__ == "__main__":
    main()
