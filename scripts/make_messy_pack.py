"""Generate a pack of messy, real-world-shaped workbooks with the result each one must give.

    python scripts/make_messy_pack.py out_dir

Every file imitates a layout seen in company spreadsheets: title and date lines above the header,
two-row headers under merged group cells, totals and subtotal rows, notes under the table, two tables
in one sheet (stacked or side by side), hidden sheets, a notes sheet, Arabic headers and Arabic digits,
numbers stored as text, date serials, empty columns, formulas, a 100-column sheet, and a sheet with no
header at all. ``EXPECTED`` lists, per file, the tables the profiler must find; the integration tests
build the pack and compare.
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path
from typing import Any

import openpyxl

AR = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def _day(i: int) -> datetime.date:
    return datetime.date(2026, 1, 1) + datetime.timedelta(days=i)


def title_rows(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Report"
    ws["A1"] = "Moom Finance - Monthly Collections"
    ws["A2"] = "Generated 2026-02-01"
    ws.append([])
    ws.append(["Receipt No", "Customer ID", "Amount", "Date", "Method"])  # row 4
    for i in range(20):
        ws.append([f"R-{i + 1:04d}", f"CUST-{i % 7 + 1:03d}", 100 + i * 5, _day(i), "cash" if i % 2 else "cheque"])
    ws.append(["Total", None, "=SUM(C5:C24)", None, None])  # row 25
    ws.append([])
    ws.append(["Prepared by the collections department, figures in EGP"])  # row 27: footer note
    wb.save(path)


def two_row_header(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Loans"
    ws.append(["Customer", None, "Loan", None, None])
    ws.merge_cells("A1:B1")
    ws.merge_cells("C1:E1")
    ws.append(["ID", "Name", "Principal", "Rate", "Start"])
    for i in range(15):
        ws.append([f"CUST-{i + 1:03d}", f"Customer {i + 1}", 10000 + i * 1000, 0.12, _day(i * 3)])
    ws.append(["Subtotal", None, "=SUM(C3:C17)", None, None])
    wb.save(path)


def two_tables_stacked(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Customer ID", "Name", "City"])
    for i in range(10):
        ws.append([f"CUST-{i + 1:03d}", f"Name {i + 1}", "Cairo" if i % 2 else "Giza"])
    ws.append([])  # row 12
    ws.append([])  # row 13
    ws.append(["Contract No", "Customer ID", "Principal", "Tenor"])  # row 14
    for i in range(8):
        ws.append([f"CN-{i + 1:04d}", f"CUST-{i % 5 + 1:03d}", 5000 * (i + 1), 12])
    wb.save(path)


def side_by_side(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Two"
    ws.append(["Branch", "Officer", "Target", None, None, "Product", "Rate"])
    for i in range(6):
        row: list[Any] = [f"B{i + 1}", f"Officer {i + 1}", 1000 * (i + 1), None, None]
        row += [f"P{i + 1}", 0.1 + i / 100] if i < 4 else [None, None]
        ws.append(row)
    wb.save(path)


def hidden_and_notes(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Payments"
    ws.append(["Payment ID", "Contract", "Amount", "Paid On"])
    for i in range(12):
        ws.append([f"P-{i + 1}", f"CN-{i % 4 + 1:04d}", 250.5 * (i + 1), _day(i)])
    hid = wb.create_sheet("Lookup")
    hid.sheet_state = "hidden"
    hid.append(["Code", "Label"])
    for c, label in [("C", "cash"), ("Q", "cheque"), ("T", "transfer")]:
        hid.append([c, label])
    notes = wb.create_sheet("Notes")
    for line in [
        "This workbook lists the payments received in January.",
        "Amounts are in Egyptian pounds and include fees.",
        "Cheques are counted on the day they clear, not the day they are received.",
        "Questions: contact the finance team.",
    ]:
        notes.append([line])
    wb.create_sheet("Empty")
    wb.save(path)


def arabic(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "العملاء"
    ws["A1"] = "تقرير الأقساط"
    ws.append(["رقم العميل", "الاسم", "رقم القسط", "قيمة القسط", "تاريخ الاستحقاق", None])  # col F empty
    for i in range(10):
        ws.append(
            [
                str(1000 + i).translate(AR),  # Arabic digits stored as text
                f"عميل {i + 1}",
                str(i + 1).translate(AR),
                f"{1500 + i * 10:,}",  # number stored as text with a thousands separator
                45658 + i * 30,  # an Excel date serial kept as a number
                None,
            ]
        )
    ws.append(["الإجمالي", None, None, "=SUM(D3:D12)", None, None])
    wb.save(path)


def wide(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Wide"
    ws.append(["Account"] + [f"M{m:03d}" for m in range(1, 100)])
    for i in range(5):
        ws.append([f"ACC-{i}"] + [i * m for m in range(1, 100)])
    wb.save(path)


def no_header(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Raw"
    for i in range(10):
        ws.append([1000 + i, 2.5 * i, _day(i)])
    wb.save(path)


def blank_line_inside(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Gaps"
    ws.append(["Cheque No", "Bank", "Amount", "Due"])
    for i in range(5):
        ws.append([f"Q{i}", "NBE", 1000 + i, _day(i)])
    ws.append([])  # a blank line inside the data: still one table
    for i in range(5, 9):
        ws.append([f"Q{i}", "CIB", 1000 + i, _day(i)])
    wb.save(path)


def text_rows_gap(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Customers"
    ws.append(["Customer ID", "Name", "City"])
    for i in range(4):
        ws.append([f"CUST-{i}", f"Name {i}", "Cairo"])
    ws.append([])  # an all-text row after the gap looks like a header but is data
    for i in range(4, 7):
        ws.append([f"CUST-{i}", f"Name {i}", "Alex"])
    wb.save(path)


BUILDERS = {
    "text_rows_gap.xlsx": text_rows_gap,
    "title_rows.xlsx": title_rows,
    "two_row_header.xlsx": two_row_header,
    "two_tables_stacked.xlsx": two_tables_stacked,
    "side_by_side.xlsx": side_by_side,
    "hidden_and_notes.xlsx": hidden_and_notes,
    "arabic.xlsx": arabic,
    "wide.xlsx": wide,
    "no_header.xlsx": no_header,
    "blank_line_inside.xlsx": blank_line_inside,
}

# What the profiler must report for each file: tables in order, with the fields that matter.
EXPECTED: dict[str, list[dict[str, Any]]] = {
    "title_rows.xlsx": [
        {
            "sheet": "Report",
            "header_rows": [4],
            "first_col": 0,
            "last_col": 4,
            "kind": "records",
            "selected": True,
            "rows": 20,
            "skipped": {25: "totals row"},
            "headers_start": ["Receipt No", "Customer ID", "Amount"],
        }
    ],
    "two_row_header.xlsx": [
        {
            "sheet": "Loans",
            "header_rows": [1, 2],
            "kind": "records",
            "rows": 15,
            "skipped": {18: "totals row"},
            "headers_start": ["Customer - ID", "Customer - Name", "Loan - Principal", "Loan - Rate", "Loan - Start"],
        }
    ],
    "two_tables_stacked.xlsx": [
        {"sheet": "Data", "header_rows": [1], "last_col": 2, "rows": 10, "headers_start": ["Customer ID"]},
        {"sheet": "Data", "header_rows": [14], "last_col": 3, "rows": 8, "headers_start": ["Contract No"]},
    ],
    "side_by_side.xlsx": [
        {"sheet": "Two", "header_rows": [1], "first_col": 0, "last_col": 2, "rows": 6, "headers_start": ["Branch"]},
        {"sheet": "Two", "header_rows": [1], "first_col": 5, "last_col": 6, "rows": 4, "headers_start": ["Product"]},
    ],
    "hidden_and_notes.xlsx": [
        {"sheet": "Payments", "kind": "records", "selected": True, "rows": 12},
        {"sheet": "Lookup", "kind": "records", "selected": False, "hidden": True, "rows": 3},
        {"sheet": "Notes", "kind": "document", "selected": False, "rows": 4},
    ],
    "arabic.xlsx": [
        {
            "sheet": "العملاء",
            "header_rows": [2],
            "first_col": 0,
            "last_col": 4,
            "rows": 10,
            "skipped": {13: "totals row"},
            "headers_start": ["رقم العميل", "الاسم", "رقم القسط", "قيمة القسط"],
        }
    ],
    "wide.xlsx": [{"sheet": "Wide", "header_rows": [1], "last_col": 99, "rows": 5}],
    "no_header.xlsx": [{"sheet": "Raw", "header_rows": [], "rows": 10, "headers_start": ["col_0", "col_1", "col_2"]}],
    "blank_line_inside.xlsx": [{"sheet": "Gaps", "header_rows": [1], "rows": 9}],
    "text_rows_gap.xlsx": [{"sheet": "Customers", "header_rows": [1], "rows": 7}],
}


def build(out_dir: str | Path) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, fn in BUILDERS.items():
        p = out / name
        fn(p)
        paths[name] = p
    (out / "expected.json").write_text(json.dumps(EXPECTED, ensure_ascii=False, indent=2), encoding="utf-8")
    return paths


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "messy_pack"
    for p in build(target).values():
        print(p)
