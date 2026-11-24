"""The profiler finds the right tables, header rows and skipped rows in every messy-pack workbook."""

import importlib.util
from pathlib import Path

import pytest

from src.parsers.sheet_profiler import profile_workbook

_spec = importlib.util.spec_from_file_location(
    "make_messy_pack", Path(__file__).resolve().parents[2] / "scripts" / "make_messy_pack.py"
)
assert _spec and _spec.loader
pack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pack)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return pack.build(tmp_path_factory.mktemp("messy"))


@pytest.mark.parametrize("name", sorted(pack.EXPECTED))
def test_profile_matches_expected(built: dict[str, Path], name: str) -> None:
    tables = profile_workbook(str(built[name]))
    expected = pack.EXPECTED[name]
    got = [(t.sheet, t.header_rows, t.first_col, t.last_col, t.kind, t.estimated_rows) for t in tables]
    assert len(tables) == len(expected), got
    for t, exp in zip(tables, expected, strict=True):
        assert t.sheet == exp["sheet"]
        for key in ("header_rows", "first_col", "last_col", "kind", "selected", "hidden"):
            if key in exp:
                assert getattr(t, key) == exp[key], (key, got)
        assert t.estimated_rows == exp["rows"], got
        if "headers_start" in exp:
            assert t.headers[: len(exp["headers_start"])] == exp["headers_start"]
        if "skipped" in exp:
            assert {s["row"]: s["reason"] for s in t.skipped if s["reason"] == "totals row"} == exp["skipped"]
        assert all(r for r in t.reasons)  # every decision is explained


def test_title_rows_are_explained(built: dict[str, Path]) -> None:
    (t,) = profile_workbook(str(built["title_rows.xlsx"]))
    assert t.data_start == 5
    assert t.end_row is not None and t.end_row >= 25
    assert any("totals" in r for r in t.reasons)
