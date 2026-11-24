"""Parity, edge-case, unsupported-feature, and speed tests for FastXlsxReader."""

from __future__ import annotations

import datetime
import importlib.util
import time
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import xlsxwriter
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

from src.parsers import fast_xlsx
from src.parsers.fast_xlsx import FastXlsxReader, UnsupportedWorkbook

_spec = importlib.util.spec_from_file_location(
    "make_messy_pack",
    Path(__file__).resolve().parents[2] / "scripts" / "make_messy_pack.py",
)
assert _spec and _spec.loader
_pack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_pack)


def _assert_parity(
    path: Path,
    min_row: int = 1,
    max_row: int | None = None,
    min_col: int = 1,
    max_col: int | None = None,
) -> None:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        with FastXlsxReader(path) as reader:
            assert reader.sheet_names() == wb.sheetnames
            for name in wb.sheetnames:
                ws = wb[name]
                assert reader.sheet_state(name) == ws.sheet_state
                opx_rows = list(
                    ws.iter_rows(
                        min_row=min_row,
                        max_row=max_row,
                        min_col=min_col,
                        max_col=max_col,
                        values_only=True,
                    )
                )
                fast_rows = list(
                    reader.iter_rows(
                        name,
                        min_row=min_row,
                        max_row=max_row,
                        min_col=min_col,
                        max_col=max_col,
                    )
                )
                assert len(fast_rows) == len(opx_rows), f"{path.name}!{name} row count mismatch"
                for r_idx, (f_row, o_row) in enumerate(zip(fast_rows, opx_rows, strict=True)):
                    assert isinstance(f_row, tuple)
                    assert len(f_row) == len(o_row), (
                        f"{path.name}!{name} row {r_idx} width mismatch: {len(f_row)} != {len(o_row)}"
                    )
                    for c_idx, (f_val, o_val) in enumerate(zip(f_row, o_row, strict=True)):
                        assert type(f_val) is type(o_val), (
                            f"{path.name}!{name} R{r_idx}C{c_idx} type mismatch: "
                            f"{type(f_val).__name__} ({f_val!r}) != {type(o_val).__name__} ({o_val!r})"
                        )
                        assert f_val == o_val, (
                            f"{path.name}!{name} R{r_idx}C{c_idx} value mismatch: {f_val!r} != {o_val!r}"
                        )
    finally:
        wb.close()


def _write_raw_xlsx(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in parts.items():
            zf.writestr(name, content)
    return path


def test_messy_pack_full_parity(tmp_path: Path) -> None:
    built = _pack.build(tmp_path / "messy_pack")
    for name, path in built.items():
        if name.endswith(".xlsx"):
            _assert_parity(path)


def test_dates_times_custom_formats_and_date1904(tmp_path: Path) -> None:
    # Windows 1900 workbook with built-in and custom date/time/timedelta formats
    p1 = tmp_path / "dates_1900.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Dates"

    cases: list[tuple[Any, str]] = [
        (datetime.date(2026, 2, 15), "yyyy-mm-dd"),
        (datetime.datetime(2026, 2, 15, 13, 45, 30), "dd/mm/yyyy hh:mm:ss"),
        (datetime.time(8, 30, 15), "h:mm:ss"),
        (datetime.datetime(1900, 1, 15), "mm-dd-yy"),  # pre-leap-bug 1900 serial
        (datetime.timedelta(hours=30, minutes=15), "[h]:mm:ss"),
        (1234.5, '[$-409]yyyy-mm-dd "at" hh:mm;@'),
        (42, '"USD" #,##0'),  # quoted 'd' must NOT be treated as date
        (100, "[Red]#,##0.00"),  # bracketed color must NOT be treated as date
    ]
    for idx, (val, fmt) in enumerate(cases, start=1):
        cell = ws.cell(row=idx, column=1, value=val)
        cell.number_format = fmt
    # Pure date serials (int vs float)
    ws.cell(row=9, column=1, value=45658).number_format = "m/d/yy"
    ws.cell(row=10, column=1, value=0.5).number_format = "h:mm AM/PM"
    wb.save(p1)
    _assert_parity(p1)

    # Mac 1904 workbook
    p2 = tmp_path / "dates_1904.xlsx"
    wb1904 = openpyxl.Workbook()
    wb1904.epoch = openpyxl.utils.datetime.MAC_EPOCH
    ws2 = wb1904.active
    assert ws2 is not None
    ws2.title = "Mac1904"
    c1 = ws2.cell(row=1, column=1, value=datetime.date(2026, 7, 4))
    c1.number_format = "yyyy-mm-dd"
    c2 = ws2.cell(row=2, column=1, value=datetime.datetime(2000, 1, 1, 6, 30, 0))
    c2.number_format = "yyyy-mm-dd h:mm"
    c3 = ws2.cell(row=3, column=1, value=datetime.time(21, 5, 9))
    c3.number_format = "h:mm:ss"
    wb1904.save(p2)
    _assert_parity(p2)


def test_types_booleans_errors_numbers_and_arabic(tmp_path: Path) -> None:
    path = tmp_path / "types.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "البيانات"

    ws.append([True, False, 0, 1, 1.0, 2**31 + 1, 2**53, -(10**15)])
    ws.append([1e100, 1e-100, 0.123456789012345, -0.0, "#DIV/0!", "#N/A", "#VALUE!", "#REF!"])
    ws.append(["تقرير المبيعات", "١٢٣٤٥", "", "   ", None, "plain"])

    hid = wb.create_sheet("HiddenSheet")
    hid.sheet_state = "hidden"
    hid.append(["k", "v"])
    hid.append(["a", 1])

    vhid = wb.create_sheet("VeryHiddenSheet")
    vhid.sheet_state = "veryHidden"
    vhid.append(["secret", 99])

    # Rich text shared strings
    rt = wb.create_sheet("RichText")
    rt["A1"] = CellRichText(
        "Hello ",
        TextBlock(InlineFont(b=True), "World"),
        "!",
    )
    rt["B1"] = "escaped_x005F_text"
    wb.save(path)

    _assert_parity(path)


def test_inline_strings_formulas_errors_iso_dates_and_gaps(tmp_path: Path) -> None:
    path = tmp_path / "custom_xml.xlsx"
    _write_raw_xlsx(
        path,
        {
            "[Content_Types].xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
                '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                "</Types>"
            ),
            "_rels/.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>"
            ),
            "xl/_rels/workbook.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="/xl/worksheets/sheet2.xml"/>'
                '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
                '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                "</Relationships>"
            ),
            "xl/workbook.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                '<sheet name="Main" sheetId="1" r:id="rId1"/>'
                '<sheet name="Ragged" sheetId="2" state="hidden" r:id="rId2"/>'
                "</sheets>"
                "</workbook>"
            ),
            "xl/styles.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>'
                '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs>'
                "</styleSheet>"
            ),
            "xl/sharedStrings.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="3">'
                "<si><t/></si>"
                '<si><r><t xml:space="preserve">alpha </t></r><r><rPr><b/></rPr><t>beta</t></r><rPh sb="0" eb="5"><t>IGNORED</t></rPh></si>'
                "<si><t>a_x005F_b</t></si>"
                "</sst>"
            ),
            "xl/worksheets/sheet1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<dimension ref="A1:F7"/>'
                "<sheetData>"
                '<row r="1">'
                '<c r="A1" t="inlineStr"><is><t>inline plain</t></is></c>'
                '<c r="B1" t="inlineStr"><is><r><t>rich </t></r><r><rPr><b/></rPr><t>inline</t></r></is></c>'
                '<c r="C1" t="s"><v>0</v></c>'
                '<c r="D1" t="s"><v>1</v></c>'
                '<c r="E1" t="s"><v>2</v></c>'
                '<c r="F1" t="str"><f>CONCAT("a","b")</f><v>cached_str</v></c>'
                "</row>"
                '<row r="3">'
                '<c r="A3"><f>1+2</f><v>3</v></c>'
                '<c r="B3" t="e"><f>1/0</f><v>#DIV/0!</v></c>'
                '<c r="C3" t="b"><v>1</v></c>'
                '<c r="D3" t="b"><v>0</v></c>'
                '<c r="E3" t="d"><v>2026-05-06T07:08:09</v></c>'
                '<c r="F3" s="1"><v>9999999999</v></c>'
                "</row>"
                '<row r="5">'
                '<c r="B5" s="1"><v>46023</v></c>'
                '<c r="D5"><v/></c>'
                '<c r="F5" t="str"><v/></c>'
                "</row>"
                "</sheetData>"
                "</worksheet>"
            ),
            "xl/worksheets/sheet2.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1"><v>10</v></c><c r="D1"><v>40</v></c></row>'
                '<row r="2"><c r="B2"><v>20</v></c></row>'
                '<row r="3"><c r="A3"><v>1</v></c><c r="B3"><v>2</v></c><c r="C3"><v>3</v></c><c r="D3"><v>4</v></c><c r="E3"><v>5</v></c></row>'
                "</sheetData>"
                "</worksheet>"
            ),
        },
    )

    _assert_parity(path)
    _assert_parity(path, min_row=2, max_row=5, min_col=2, max_col=5)
    _assert_parity(path, min_row=3, max_row=3, min_col=1, max_col=3)
    _assert_parity(path, min_row=1, max_row=10, min_col=2, max_col=4)


def test_stdlib_et_fallback_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _pack.build(tmp_path / "fallback_pack")
    monkeypatch.setattr(fast_xlsx, "_HAS_LXML", False)
    _assert_parity(built["title_rows.xlsx"])
    _assert_parity(built["arabic.xlsx"])
    _assert_parity(built["hidden_and_notes.xlsx"])


def test_unsupported_workbook_cases(tmp_path: Path) -> None:
    bad_zip = tmp_path / "not_a_zip.xlsx"
    bad_zip.write_bytes(b"not a zip file")
    with pytest.raises(UnsupportedWorkbook):
        FastXlsxReader(bad_zip)

    encrypted = _write_raw_xlsx(
        tmp_path / "encrypted.xlsx",
        {"EncryptionInfo": "dummy", "EncryptedPackage": "dummy"},
    )
    with pytest.raises(UnsupportedWorkbook):
        FastXlsxReader(encrypted)

    strict = _write_raw_xlsx(
        tmp_path / "strict.xlsx",
        {
            "xl/_rels/workbook.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
            "xl/workbook.xml": (
                '<workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main" '
                'xmlns:r="http://purl.oclc.org/ooxml/officeDocument/2006/relationships">'
                '<sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ),
        },
    )
    with pytest.raises(UnsupportedWorkbook):
        FastXlsxReader(strict)

    bad_cell_type = _write_raw_xlsx(
        tmp_path / "bad_type.xlsx",
        {
            "xl/_rels/workbook.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
            "xl/workbook.xml": (
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ),
            "xl/worksheets/sheet1.xml": (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1" t="weird"><v>x</v></c></row></sheetData>'
                "</worksheet>"
            ),
        },
    )
    with FastXlsxReader(bad_cell_type) as reader:
        with pytest.raises(UnsupportedWorkbook):
            list(reader.iter_rows("S1"))
        with pytest.raises(KeyError):
            list(reader.iter_rows("MissingSheet"))


def test_speed_vs_openpyxl_200k_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "bench_200k.xlsx"
    n_rows = 200_000
    n_cols = 10

    wb_w = xlsxwriter.Workbook(str(path), {"constant_memory": True})
    ws_w = wb_w.add_worksheet("Data")
    date_fmt = wb_w.add_format({"num_format": "yyyy-mm-dd"})
    headers = [f"col_{c}" for c in range(n_cols)]
    ws_w.write_row(0, 0, headers)
    base_dt = datetime.datetime(2026, 1, 1)
    for r in range(1, n_rows):
        ws_w.write_row(
            r,
            0,
            [
                r,
                f"Customer {r % 500}",
                r * 1.25,
                r % 2 == 0,
                f"CAT-{r % 12}",
                r + 100,
                0.05 * (r % 10),
                f"City {r % 20}",
                r * 2,
            ],
        )
        ws_w.write_datetime(r, 9, base_dt, date_fmt)
    wb_w.close()

    t0 = time.perf_counter()
    opx_count = 0
    wb_o = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for _ in wb_o["Data"].iter_rows(values_only=True):
            opx_count += 1
    finally:
        wb_o.close()
    opx_elapsed = time.perf_counter() - t0

    t1 = time.perf_counter()
    fast_count = 0
    with FastXlsxReader(path) as reader:
        for _ in reader.iter_rows("Data"):
            fast_count += 1
    fast_elapsed = time.perf_counter() - t1

    assert fast_count == opx_count == n_rows
    opx_rps = opx_count / opx_elapsed
    fast_rps = fast_count / fast_elapsed
    with capsys.disabled():
        print(f"\n[bench 200k x 10] fast={fast_rps:,.0f} rows/s ({fast_elapsed:.2f}s) | openpyxl={opx_rps:,.0f} rows/s ({opx_elapsed:.2f}s) | speedup={fast_rps / opx_rps:.2f}x")
    assert fast_rps >= 2.0 * opx_rps
