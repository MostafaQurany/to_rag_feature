"""Generated finance-pack IDs must be visibly fictional and importer-valid."""

import importlib.util
from pathlib import Path

from src.finance.normalize import check

_spec = importlib.util.spec_from_file_location(
    "make_finance_pack", Path(__file__).resolve().parents[2] / "scripts" / "make_finance_pack.py"
)
assert _spec and _spec.loader
pack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pack)


def test_generated_national_ids_are_not_plausible_real_ids() -> None:
    ids = [
        str(row[headers.index("الرقم القومي")])
        for _, headers, rows in pack.FILES.values()
        if "الرقم القومي" in headers
        for row in rows
    ]
    assert ids
    assert all(check("eg_national_id", value).value == value for value in ids)
    # Century 2 and year 00 make these IDs visibly impossible; serial digits are all zero.
    assert all(value[0] == "2" and value[1:3] == "00" for value in ids)
    assert all(value[9:14] == "00000" for value in ids)
