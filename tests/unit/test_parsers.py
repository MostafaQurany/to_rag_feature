"""Unit tests for Phase 2: Document Parsers and Streaming."""

from decimal import Decimal

import openpyxl
import pytest

from src.parsers import ExcelStreamParser, get_parser_for_file
from src.parsers.docling_parser import DoclingParser


@pytest.fixture
def sample_excel_file(tmp_path):
    """Generate a temporary Excel file with mixed data types and headers."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Customers"
    ws.append(["Cust ID", "Client Name", "Finance Value", "Date"])
    ws.append([101, "أحمد محمد", 100000.50, "2026-01-10"])
    ws.append([102, "محمود علي", 250000.00, "2026-03-15"])
    ws.append([103, "سارة أحمد", 80000.75, "2026-06-20"])

    file_path = tmp_path / "test_customers.xlsx"
    wb.save(file_path)
    return str(file_path)


@pytest.mark.asyncio
async def test_excel_stream_parser(sample_excel_file):
    parser = ExcelStreamParser(batch_size=2)
    doc = await parser.parse(
        file_path=sample_excel_file,
        file_id="doc_123",
        file_name="test_customers.xlsx",
    )

    assert doc.file_id == "doc_123"
    assert len(doc.tables) == 1
    table = doc.tables[0]
    assert table.sheet_name == "Customers"
    assert table.headers == ["Cust ID", "Client Name", "Finance Value", "Date"]
    assert table.total_rows == 3

    # Check Decimal preservation (zero binary float drift)
    first_row = table.rows[0]
    assert isinstance(first_row["Finance Value"], Decimal)
    assert first_row["Finance Value"] == Decimal("100000.5")
    assert first_row["Client Name"] == "أحمد محمد"


def test_excel_batch_streaming(sample_excel_file):
    parser = ExcelStreamParser(batch_size=2)
    batches = list(parser.stream_rows(sample_excel_file))
    
    # 3 rows with batch_size=2 yields 2 batches (batch 1: 2 rows, batch 2: 1 row)
    assert len(batches) == 2
    assert len(batches[0]) == 2
    assert len(batches[1]) == 1
    assert batches[0][0]["Cust ID"] == Decimal("101")


def test_parser_factory_selection():
    xlsx_parser = get_parser_for_file("financial_ledger.xlsx")
    assert isinstance(xlsx_parser, ExcelStreamParser)

    pdf_parser = get_parser_for_file("loan_contract.pdf")
    assert isinstance(pdf_parser, DoclingParser)

    docx_parser = get_parser_for_file("company_policy.docx")
    assert isinstance(docx_parser, DoclingParser)


def test_zero_only_and_boolean_rows_are_not_dropped(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([0, None])  # zero-only row must survive
    ws.append([None, None])  # genuinely empty row is skipped
    ws.append([True, False])  # bool must not crash Decimal()
    path = tmp_path / "edge.xlsx"
    wb.save(path)

    rows = [r for batch in ExcelStreamParser().stream_rows(str(path)) for r in batch]
    assert len(rows) == 2
    assert rows[0]["a"] == Decimal("0")
    assert rows[1]["a"] is True and rows[1]["b"] is False
    assert rows[0]["_row_index"] == 2 and rows[1]["_row_index"] == 4


def test_blank_first_row_duplicate_and_blank_headers(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, None, None])
    ws.append(["name", "name", None])
    ws.append(["x", "y", "z"])
    path = tmp_path / "hdr.xlsx"
    wb.save(path)

    parser = ExcelStreamParser()
    assert parser.read_headers(str(path)) == ["name", "name_2", "col_2"]
    rows = next(parser.stream_rows(str(path)))
    assert rows[0]["name"] == "x" and rows[0]["name_2"] == "y" and rows[0]["col_2"] == "z"
    assert rows[0]["_row_index"] == 3


def test_formulas_are_detected_and_reported_without_evaluation(tmp_path):
    import zipfile

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Units", "Price", "Total"])
    ws.append([2, 5, "=A2*B2"])
    path = tmp_path / "f.xlsx"
    wb.save(path)

    parser = ExcelStreamParser()
    assert parser.has_formulas(str(path))
    found = parser.read_formulas(str(path))
    assert found[0]["expression"] == "=A2*B2" and found[0]["cached_value"] is None  # never calculated

    # namespace-prefixed XML (<x:f>) written by other tools is detected too
    src = tmp_path / "ns.xlsx"
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(src, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet"):
                data = data.replace(b"<f>", b"<x:f>").replace(b"</f>", b"</x:f>")
            zout.writestr(item, data)
    assert parser.has_formulas(str(src))

    rows = next(parser.stream_rows(str(path), with_formulas=True))
    assert rows[0]["_formulas"] == {"Total": "=A2*B2"}
    plain = tmp_path / "p.xlsx"
    wb2 = openpyxl.Workbook()
    wb2.active.append(["a"])
    wb2.save(plain)
    assert not parser.has_formulas(str(plain))
