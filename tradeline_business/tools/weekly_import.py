"""Convert the two source layouts to a private allocation snapshot (outside Git)."""
import json
import sys
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import openpyxl
from openpyxl.utils.datetime import from_excel


def day(value):
    if isinstance(value, datetime):
        return value.date()
    s = str(value).strip()
    if s == "2909/2025":
        return date(2025, 9, 29)
    if s.isdecimal() and len(s) < 7:
        return from_excel(int(s)).date()
    if len(s) == 8 and s.isdecimal():
        return datetime.strptime(s, "%Y%m%d").date()
    return date.fromisoformat(s[:10])


def extract(path, newer):
    book = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheet = book["Data" if newer else "Data1"]
    columns = (10,18,12,8,1,22,23,29,21,25) if newer else (5,9,6,4,1,12,13,18,15,16)
    rows = sheet.values
    header = next(rows)
    titles = [str(header[i]).replace("\xa0", " ").upper() for i in columns]
    if titles[-2:] != ["SALES-REFUND", "TOTAL SALES PRICE EGP" if newer else "EGYPTION PRICE"] or titles[1] != "CODE":
        raise ValueError(titles)
    counts = Counter()
    for number, row in enumerate(rows, 2):
        dt, code, name, invoice, sku, product, family, branch, units, total = [row[i] for i in columns]
        if not dt:
            if invoice:
                raise ValueError(f"Missing date on line {number}")
            continue
        d = day(dt)
        if d < date(2026, 1, 1):
            continue
        if newer != (d >= date(2026, 9, 27)):
            raise ValueError(f"Unexpected file boundary on line {number}: {d}")
        code = str(code).strip().upper()
        counts[code] += 1
        if code in ("EN", "E4"):
            continue
        if code not in ("21", "SMB", "2L", "QW", "VO", "1R", "M8") or not name or int(units) != units:
            raise ValueError((path, number, code, units))
        cents = int((Decimal(str(total))*100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        week = int(str(row[20 if newer else 10]).strip().upper().removeprefix("WK"))
        if not 1 <= week <= 53:
            raise ValueError(f"Invalid week on line {number}")
        yield [d.isoformat(), code, *[str(v or "") for v in (name, invoice, sku, product, family, branch)], int(units), cents, number, Path(path).name, week]
    book.close()
    print(counts)


if __name__ == "__main__":
    old, new, output = sys.argv[1:4]
    records = [*extract(old, False), *extract(new, True)]
    # Optional locally reviewed lookups, never shipped with the module.
    industries, families = [
        json.loads(Path(arg).read_text(encoding="utf8")) if arg else {}
        for arg in (sys.argv[4:] + [None, None])[:2]
    ]
    aliases = {"Apple Watch": "Watch", "Airpods": "AirPods", "Accessories": "Accessories / services"}
    for row in records:
        row.extend(industries.get(row[2], ["", ""]))
        row.append(families.get(row[4], aliases.get(row[6], row[6])))
    print(len(records), min(r[0] for r in records), max(r[0] for r in records),
          sum(r[8] for r in records), sum(r[9] for r in records), Counter(r[6] for r in records))
    Path(output).write_text(json.dumps(records, ensure_ascii=False), encoding="utf8")
