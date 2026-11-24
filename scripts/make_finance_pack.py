"""A small, realistic lending company as spreadsheets, with the answers it must give.

    python scripts/make_finance_pack.py out_dir [--payments 1000000]

Files (Arabic headers, imported in this order): customers, contracts, guarantors, schedule, payments,
cheques (two snapshots: a cheque bounces, then is re-presented). Situations covered: on-time, partial,
late and early-settled contracts; a bounced then re-presented cheque; a guarantor backing two customers;
the same person under two customer IDs; Arabic statuses and digits.

``EXPECTED`` holds what the system must answer as of ``AS_OF`` (aging buckets, PAR30, customer records,
flags); tests/integration/test_finance_scenarios.py imports the pack through the API and compares.
With ``--payments N`` an extra N-row payments history (CSV) is written for the scale benchmark.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import io
from pathlib import Path
from typing import Any

import openpyxl

AS_OF = "2026-03-20"
AR = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

# (schema, headers, rows) in import order
FILES: dict[str, tuple[str, list[str], list[list[Any]]]] = {
    "customers.xlsx": (
        "FinCustomer",
        ["رقم العميل", "الاسم بالكامل", "الرقم القومي", "الموبايل", "الفرع"],
        [
            ["C-1", "أحمد علي", "29001011234567", "01001234567", "مدينة نصر"],
            ["C-2", "منى حسن", "29505052100022", "+20 111 222 3334", "الجيزة"],
            ["C-3", "سيد محمود", "28512121400019", "1223334445", "المعادي"],
            ["C-4", "منى حسن", "29505052100022", "01112223334", "الدقي"],  # Mona again under another ID
        ],
    ),
    "contracts.xlsx": (
        "FinContract",
        ["رقم العقد", "رقم العميل", "أصل التمويل", "العملة", "تاريخ البداية", "تاريخ النهاية", "الحالة"],
        [
            ["CN-1", "C-1", 3000, "ج.م", "2025-12-15", "2026-03-31", "ساري"],
            ["CN-2", "C-2", 1200, "جنيه", "2025-12-20", "2026-04-30", "متأخر"],
            ["CN-3", "C-3", 2000, "EGP", "2025-12-25", "2026-02-28", "سداد مبكر"],
        ],
    ),
    "guarantors.xlsx": (
        "FinGuarantor",
        ["رقم الضامن", "رقم العقد", "الاسم بالكامل", "الرقم القومي"],
        [
            ["G-1", "CN-1", "خالد عمر", "27803150101234"],
            ["G-2", "CN-3", "خالد عمر", "27803150101234"],  # the same guarantor backs a second customer
        ],
    ),
    "schedule.xlsx": (
        "FinInstallment",
        ["كود القسط", "رقم العقد", "رقم القسط", "تاريخ الاستحقاق", "قيمة القسط"],
        [
            ["CN-1/1", "CN-1", 1, "2026-01-01", 1000],
            ["CN-1/2", "CN-1", 2, "2026-02-01", 1000],
            ["CN-1/3", "CN-1", 3, "2026-03-01", 1000],
            ["CN-2/1", "CN-2", 1, "2026-01-01", 300],
            ["CN-2/2", "CN-2", 2, "2026-02-01", 300],
            ["CN-2/3", "CN-2", 3, "2026-03-01", 300],
            ["CN-2/4", "CN-2", 4, "2026-04-01", 300],
            ["CN-3/1", "CN-3", 1, "2026-01-01", 1000],
            ["CN-3/2", "CN-3", 2, "2026-02-01", 1000],
        ],
    ),
    "payments.xlsx": (
        "FinPayment",
        ["رقم الإيصال", "رقم العقد", "تاريخ السداد", "المبلغ", "طريقة السداد"],
        [
            ["R-1", "CN-1", "2026-01-03", 1000, "نقدي"],
            ["R-2", "CN-1", "2026-02-02", 1000, "فودافون كاش"],
            ["R-3", "CN-2", "2026-01-05", 300, "شيك"],
            ["R-4", "CN-3", "2026-01-10", 2000, "تحويل بنكي"],  # early settlement of the whole schedule
        ],
    ),
    "cheques_feb.xlsx": (
        "FinCheque",
        ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "رقم القسط", "حالة الشيك"],
        [["Q-100", "NBE", 300, "2026-02-01", "CN-2", 2, "مرتد"]],
    ),
    "cheques_mar.xlsx": (
        "FinCheque",
        ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "رقم القسط", "حالة الشيك"],
        [["Q-100", "NBE", 300, "2026-02-01", "CN-2", 2, "إعادة تقديم"]],
    ),
}

EXPECTED: dict[str, Any] = {
    "as_of": AS_OF,
    # warnings raised while importing, per file: (error type, row number)
    # C-4 (row 5) has C-2's national ID; row 3 is the first holder, so only row 5 is flagged
    "import_flags": {"customers.xlsx": [("POSSIBLE_SAME_PERSON", 5)]},
    "normalised": {
        "customers.xlsx": {3: {"mobile": "01112223334"}, 4: {"mobile": "01223334445"}},
        "contracts.xlsx": {2: {"currency": "EGP", "status": "active"}, 4: {"status": "early_settled"}},
        "payments.xlsx": {3: {"method": "wallet"}},
    },
    "aging": {
        "contracts": 3,
        "outstanding_total": "1900.00",
        # CN-1: 1,000 overdue, 19 days (March installment); CN-2: 900 due to date - 300 paid = 600, 47 days
        "buckets": {"0-30": (1, "1000.00"), "31-60": (1, "600.00"), "61-90": (0, "0"), "90+": (0, "0")},
        "par30_percent": "47.37",
    },
    "customers": {
        "C-1": {"paid": "2000.00", "overdue": "1000.00", "days_past_due": 19, "outstanding": "1000.00"},
        "C-2": {
            "paid": "300.00", "overdue": "600.00", "days_past_due": 47, "outstanding": "900.00",
            "cheques": {"ever_bounced": 1, "bounced_now": 0, "re_presented": 1},
        },
        "C-3": {"paid": "2000.00", "overdue": "0.00", "days_past_due": 0, "outstanding": "0.00", "also_guarantees": ["CN-1"]},
    },
}


def xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def write_payments_history(path: Path, n: int) -> None:
    """N payments spread over the three contracts and two years, for the scale benchmark (CSV)."""
    start = datetime.date(2024, 1, 1)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["رقم الإيصال", "رقم العقد", "تاريخ السداد", "المبلغ", "طريقة السداد"])
        for i in range(n):
            w.writerow([f"H-{i:08d}", f"CN-{i % 3 + 1}", (start + datetime.timedelta(days=i % 730)).isoformat(),
                        f"{10 + i % 90}.00", ("نقدي", "تحويل", "شيك", "محفظة")[i % 4]])


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("out_dir")
    p.add_argument("--payments", type=int, default=0)
    args = p.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, (_, headers, rows) in FILES.items():
        (out / name).write_bytes(xlsx_bytes(headers, rows))
    if args.payments:
        write_payments_history(out / f"payments_history_{args.payments}.csv", args.payments)
    print(f"written to {out}")


if __name__ == "__main__":
    main()
