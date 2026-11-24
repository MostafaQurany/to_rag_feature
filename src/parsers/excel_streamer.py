"""High-performance streaming Excel parser using openpyxl read_only mode."""

import datetime
import math
import os
import random
import re
import zipfile
from collections.abc import Generator, Iterator
from decimal import Decimal
from typing import Any

import openpyxl

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedTable
from src.parsers.fast_xlsx import FastXlsxReader, UnsupportedWorkbook
from src.parsers.sheet_profiler import TableRegion, profile_sheet, skip_reason

# <f>, <f t=...> and namespace-prefixed forms such as <x:f>
_FORMULA_TAG = re.compile(rb"<(?:[A-Za-z0-9_]+:)?f[\s>/]")


def _is_empty_cell(val: Any) -> bool:
    """Only None and blank strings are empty. 0 and False are real values."""
    return val is None or (isinstance(val, str) and val.strip() == "")


def _is_empty_row(row: tuple[Any, ...]) -> bool:
    return all(_is_empty_cell(c) for c in row)


EXACT_COUNT_LIMIT_BYTES = 20 * 1024 * 1024  # above this, analysis estimates the row count
LARGE_FILE_SCAN_ROWS = 5_000  # rows a large file's analysis reads (for its type sample) before estimating
SAMPLE_ROWS = 300  # rows kept per table to infer column types


class ExcelStreamParser(BaseDocumentParser):
    def __init__(self, batch_size: int = 500):
        self.batch_size = batch_size
        self.last_region: TableRegion | None = None

    def _normalize_cell_value(self, val: Any) -> Any:
        if val is None:
            return None
        if isinstance(val, bool):  # bool is an int subclass: check first
            return val
        if isinstance(val, int):
            return Decimal(val)
        if isinstance(val, float):
            if not math.isfinite(val):
                return str(val)  # let the validator reject it explicitly
            return Decimal(str(val))
        if isinstance(val, Decimal):
            return val
        if isinstance(val, datetime.datetime) and val.time() == datetime.time(0, 0):
            return val.date().isoformat()  # an Excel date cell is a datetime at midnight: keep it a date
        if isinstance(val, datetime.datetime | datetime.date):
            return val.isoformat()
        text = str(val).strip()
        return text if text else None

    @staticmethod
    def _make_headers(row: tuple[Any, ...]) -> list[str]:
        """Header names: blank -> col_N, duplicates -> name_2, name_3."""
        headers: list[str] = []
        seen: dict[str, int] = {}
        for i, cell in enumerate(row):
            name = str(cell).strip() if not _is_empty_cell(cell) else f"col_{i}"
            count = seen.get(name, 0) + 1
            seen[name] = count
            headers.append(name if count == 1 else f"{name}_{count}")
        return headers

    def resolve_region(self, sheet: Any, region: TableRegion | dict[str, Any] | None = None) -> TableRegion | None:
        """The table to read: the one given, else the first selected records table the profiler finds."""
        if isinstance(region, dict):
            return TableRegion.from_dict(region)
        if region is not None:
            return region
        found = profile_sheet(sheet)
        for t in found:
            if t.kind == "records" and t.selected:
                return t
        return next((t for t in found if t.kind == "records"), None)

    @staticmethod
    def _region_rows(sheet: Any, region: TableRegion, fast_path: str | None) -> Iterator[tuple[int, tuple[Any, ...]]]:
        """(row number, cells) of a region: the fast zip/XML reader, openpyxl when it cannot.

        FastXlsxReader returns exactly what openpyxl returns (parity-tested); on a construct it does not
        support it raises, and reading continues with openpyxl from the next row, so no row is lost or read twice.
        """
        next_row = region.data_start
        max_row, min_col, max_col = region.end_row, region.first_col + 1, region.last_col + 1
        if fast_path is not None:
            try:
                with FastXlsxReader(fast_path) as reader:
                    fast = reader.iter_rows(sheet.title, min_row=next_row, max_row=max_row, min_col=min_col, max_col=max_col)
                    for i, row in enumerate(fast, start=next_row):
                        yield i, tuple(row)
                        next_row = i + 1
                return
            except UnsupportedWorkbook:
                pass  # fall through to openpyxl from next_row
        if region.end_row is not None and next_row > region.end_row:
            return
        rows = sheet.iter_rows(min_row=next_row, max_row=max_row, min_col=min_col, max_col=max_col, values_only=True)
        for i, row in enumerate(rows, start=next_row):
            yield i, tuple(row)

    def _iter_sheet(
        self,
        sheet: Any,
        region: TableRegion | None = None,
        skipped: list[dict[str, Any]] | None = None,
        fast_path: str | None = None,
    ) -> Iterator[tuple[int, list[str], tuple[Any, ...], bool]]:
        """Yield (row_idx, headers, row, is_header).

        With a region only its rows and columns are read: title lines above, totals/note rows inside
        (appended to ``skipped`` with their reason) and other tables beside or below are left out.
        Without one, the header is the first non-empty row (the layout of a plain export).
        """
        if region is None:
            headers: list[str] | None = None
            for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if _is_empty_row(row):
                    continue
                if headers is None:
                    headers = self._make_headers(row)
                    yield row_idx, headers, row, True
                    continue
                yield row_idx, headers, row, False
            return
        width = region.last_col - region.first_col + 1
        start = region.data_start
        yield (region.header_rows[-1] if region.header_rows else start), region.headers, (), True
        for row_idx, row in self._region_rows(sheet, region, fast_path):
            row = row + (None,) * (width - len(row))
            if _is_empty_row(row):
                continue
            reason = skip_reason(row, width)
            if reason:
                if skipped is not None:
                    skipped.append({"row": row_idx, "reason": reason})
                continue
            yield row_idx, region.headers, row, False

    def _row_to_dict(
        self, row_idx: int, sheet_title: str, headers: list[str], row: tuple[Any, ...]
    ) -> dict[str, Any]:
        row_dict: dict[str, Any] = {"_row_index": row_idx, "_sheet": sheet_title}
        for i, cell_val in enumerate(row):
            name = headers[i] if i < len(headers) else f"col_{i}"
            row_dict[name] = self._normalize_cell_value(cell_val)
        return row_dict

    @staticmethod
    def has_formulas(file_path: str) -> bool:
        """True if any worksheet XML contains a formula element (zip scan, nothing is evaluated)."""
        try:
            with zipfile.ZipFile(file_path) as zf:
                for name in zf.namelist():
                    if not name.startswith("xl/worksheets/sheet"):
                        continue
                    with zf.open(name) as fh:
                        tail = b""
                        while chunk := fh.read(1024 * 1024):
                            window = tail + chunk
                            if _FORMULA_TAG.search(window):
                                return True
                            tail = window[-8:]
        except zipfile.BadZipFile:
            return False
        return False

    def read_formulas(
        self, file_path: str, sheet_name: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Formula expressions next to their cached (Excel-calculated) values. Never evaluates."""
        wb_f = openpyxl.load_workbook(file_path, read_only=True, data_only=False)
        wb_v = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        found: list[dict[str, Any]] = []
        try:
            sheet_f = wb_f[sheet_name] if sheet_name and sheet_name in wb_f.sheetnames else wb_f.active
            sheet_v = wb_v[sheet_f.title]
            for row_f, row_v in zip(
                sheet_f.iter_rows(), sheet_v.iter_rows(), strict=False
            ):
                for cell_f, cell_v in zip(row_f, row_v, strict=False):
                    expr = cell_f.value
                    if isinstance(expr, str) and expr.startswith("="):
                        cached = self._normalize_cell_value(cell_v.value)
                        found.append(
                            {
                                "cell": cell_f.coordinate,
                                "expression": expr,
                                "cached_value": None if cached is None else str(cached),
                            }
                        )
                        if len(found) >= limit:
                            return found
            return found
        finally:
            wb_f.close()
            wb_v.close()

    def read_headers(
        self, file_path: str, sheet_name: str | None = None, region: TableRegion | dict[str, Any] | None = None
    ) -> list[str]:
        """Return the header names of a table (the given region, else the sheet's main table)."""
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
            if isinstance(region, dict) and region.get("sheet") in wb.sheetnames:
                sheet = wb[region["sheet"]]
            for _, headers, _, is_header in self._iter_sheet(sheet, self.resolve_region(sheet, region)):
                if is_header:
                    return headers
            return []
        finally:
            wb.close()

    def stream_rows(
        self,
        file_path: str,
        sheet_name: str | None = None,
        with_formulas: bool = False,
        region: TableRegion | dict[str, Any] | None = None,
        skipped: list[dict[str, Any]] | None = None,
    ) -> Generator[list[dict[str, Any]], None, None]:
        """Yield batches of rows to prevent memory ballooning under 100k+ rows.

        Only the table's region is read (given, or the sheet's main table found by the profiler);
        ``self.last_region`` tells the caller which one, and rows left out (totals, notes) are appended
        to ``skipped`` with their reason. With ``with_formulas`` each row that has formula cells carries
        ``_formulas`` ({header: expression}); values are always the cached results, never evaluated.
        """
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        wb_f = openpyxl.load_workbook(file_path, read_only=True, data_only=False) if with_formulas else None
        try:
            sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
            if isinstance(region, dict) and region.get("sheet") in wb.sheetnames:
                sheet = wb[region["sheet"]]
            resolved = self.resolve_region(sheet, region)
            self.last_region = resolved
            formula_rows: Iterator[Any] = iter(())
            if wb_f is not None:
                formula_rows = self._iter_sheet(wb_f[sheet.title], resolved)
            pending_formula = next(formula_rows, None)
            batch: list[dict[str, Any]] = []
            for row_idx, headers, row, is_header in self._iter_sheet(sheet, resolved, skipped, fast_path=file_path):
                formula_item = None
                if wb_f is not None:
                    # Align by row number: a never-calculated formula row can look empty in the
                    # value pass but not in the formula pass.
                    while pending_formula is not None and pending_formula[0] < row_idx:
                        pending_formula = next(formula_rows, None)
                    if pending_formula is not None and pending_formula[0] == row_idx:
                        formula_item = pending_formula
                if is_header:
                    continue
                row_dict = self._row_to_dict(row_idx, sheet.title, headers, row)
                if formula_item is not None:
                    formulas = {
                        (headers[i] if i < len(headers) else f"col_{i}"): v
                        for i, v in enumerate(formula_item[2])
                        if isinstance(v, str) and v.startswith("=")
                    }
                    if formulas:
                        row_dict["_formulas"] = formulas
                batch.append(row_dict)
                if len(batch) >= self.batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            wb.close()
            if wb_f is not None:
                wb_f.close()

    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Async facade over :meth:`parse_sync` (use ``asyncio.to_thread`` for big files)."""
        return self.parse_sync(file_path, file_id, file_name)

    def parse_sync(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Parse Excel file into standard ParsedDocument with preview rows.

        Small files are counted exactly. For a large file the analysis step must not read every row of
        every sheet (minutes at 1M rows): it reads the preview and takes the row total from the sheet's
        declared dimension instead.
        """
        estimate = os.path.getsize(file_path) > EXACT_COUNT_LIMIT_BYTES
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        tables: list[ParsedTable] = []
        try:
            for sheet in wb.worksheets:
                regions = [r for r in profile_sheet(sheet) if r.kind != "ignored"]
                if not regions:
                    tables.append(ParsedTable(sheet_name=sheet.title))
                    continue
                for region in regions:
                    headers: list[str] = region.headers
                    preview_rows: list[dict[str, Any]] = []
                    total_rows = 0
                    skipped: list[dict[str, Any]] = []
                    # rows sampled evenly over everything read (reservoir), so a type is judged on the
                    # whole table and not on its first rows; fixed seed keeps the analysis repeatable
                    sample: list[tuple[Any, ...]] = []
                    rng = random.Random(0)
                    for row_idx, hdrs, row, is_header in self._iter_sheet(sheet, region, skipped, fast_path=file_path):
                        if is_header:
                            continue
                        total_rows += 1
                        if len(sample) < SAMPLE_ROWS:
                            sample.append(row)
                        else:
                            j = rng.randrange(total_rows)
                            if j < SAMPLE_ROWS:
                                sample[j] = row
                        if total_rows <= 100:  # Save top 100 preview rows in AST
                            preview_rows.append(self._row_to_dict(row_idx, sheet.title, hdrs, row))
                        elif estimate and region.end_row is None and total_rows >= LARGE_FILE_SCAN_ROWS:
                            total_rows = max(total_rows, region.estimated_rows)
                            break
                    column_samples: dict[str, list[str]] = {h: [] for h in headers}
                    for row in sample:
                        for i, h in enumerate(headers):
                            v = self._normalize_cell_value(row[i]) if i < len(row) else None
                            if v is not None:
                                column_samples[h].append(str(v))
                    info = region.to_dict()
                    info["skipped"] = skipped[:200]
                    tables.append(
                        ParsedTable(
                            sheet_name=sheet.title,
                            headers=headers,
                            rows=preview_rows,
                            total_rows=total_rows,
                            total_cols=len(headers),
                            region=info,
                            column_samples=column_samples,
                        )
                    )
        finally:
            wb.close()

        return ParsedDocument(
            file_id=file_id,
            file_name=file_name,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            total_pages=len(tables),
            tables=tables,
            metadata={"sheet_names": [t.sheet_name for t in tables]},
        )
