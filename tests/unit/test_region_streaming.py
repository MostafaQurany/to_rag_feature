"""Streaming follows the detected table: titles, totals and neighbouring tables are not imported."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from src.parsers.excel_streamer import ExcelStreamParser
from src.parsers.sheet_profiler import profile_workbook

_spec = importlib.util.spec_from_file_location(
    "make_messy_pack", Path(__file__).resolve().parents[2] / "scripts" / "make_messy_pack.py"
)
assert _spec and _spec.loader
pack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pack)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return pack.build(tmp_path_factory.mktemp("messy_stream"))


def _rows(path: Path, region: Any = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], ExcelStreamParser]:
    parser = ExcelStreamParser(batch_size=7)
    skipped: list[dict[str, Any]] = []
    rows = [r for batch in parser.stream_rows(str(path), region=region, skipped=skipped) for r in batch]
    return rows, skipped, parser


def test_title_rows_and_totals(built: dict[str, Path]) -> None:
    rows, skipped, parser = _rows(built["title_rows.xlsx"])
    assert len(rows) == 20
    assert rows[0]["_row_index"] == 5 and rows[0]["Receipt No"] == "R-0001"
    assert skipped == [{"row": 25, "reason": "totals row"}]
    assert parser.last_region is not None and parser.last_region.header_rows == [4]


def test_two_row_header_names(built: dict[str, Path]) -> None:
    rows, skipped, _ = _rows(built["two_row_header.xlsx"])
    assert len(rows) == 15 and "Loan - Principal" in rows[0]
    assert [s["reason"] for s in skipped] == ["totals row"]


def test_each_stacked_table_streams_alone(built: dict[str, Path]) -> None:
    first, second = profile_workbook(str(built["two_tables_stacked.xlsx"]))
    a, _, _ = _rows(built["two_tables_stacked.xlsx"], first.to_dict())
    b, _, _ = _rows(built["two_tables_stacked.xlsx"], second.to_dict())
    assert len(a) == 10 and set(a[0]) - {"_row_index", "_sheet"} == {"Customer ID", "Name", "City"}
    assert len(b) == 8 and b[0]["Contract No"] == "CN-0001" and b[0]["_row_index"] == 15


def test_side_by_side_table_keeps_its_columns(built: dict[str, Path]) -> None:
    _, right = profile_workbook(str(built["side_by_side.xlsx"]))
    rows, _, parser = _rows(built["side_by_side.xlsx"], right.to_dict())
    assert len(rows) == 4 and set(rows[0]) - {"_row_index", "_sheet"} == {"Product", "Rate"}
    assert parser.last_region is not None and parser.last_region.first_col == 5  # cells are F and G


def test_parse_sync_lists_every_table(built: dict[str, Path]) -> None:
    doc = ExcelStreamParser().parse_sync(str(built["hidden_and_notes.xlsx"]), "f", "hidden_and_notes.xlsx")
    by_sheet = {t.sheet_name: t for t in doc.tables}
    assert by_sheet["Payments"].total_rows == 12
    assert by_sheet["Lookup"].region and by_sheet["Lookup"].region["hidden"] is True
    assert by_sheet["Notes"].region and by_sheet["Notes"].region["kind"] == "document"
    assert by_sheet["Empty"].headers == []
