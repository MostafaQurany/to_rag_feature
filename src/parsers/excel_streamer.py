"""High-performance streaming Excel parser using openpyxl read_only mode."""

import datetime
import math
import os
import re
import zipfile
from collections.abc import Generator, Iterator
from decimal import Decimal
from typing import Any

import openpyxl

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedTable

# <f>, <f t=...> and namespace-prefixed forms such as <x:f>
_FORMULA_TAG = re.compile(rb"<(?:[A-Za-z0-9_]+:)?f[\s>/]")


def _is_empty_cell(val: Any) -> bool:
    """Only None and blank strings are empty. 0 and False are real values."""
    return val is None or (isinstance(val, str) and val.strip() == "")


def _is_empty_row(row: tuple[Any, ...]) -> bool:
    return all(_is_empty_cell(c) for c in row)


EXACT_COUNT_LIMIT_BYTES = 20 * 1024 * 1024  # above this, analysis estimates the row count


class ExcelStreamParser(BaseDocumentParser):
    def __init__(self, batch_size: int = 500):
        self.batch_size = batch_size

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

    def _iter_sheet(
        self, sheet: Any
    ) -> Iterator[tuple[int, list[str], tuple[Any, ...], bool]]:
        """Yield (row_idx, headers, row, is_header). Header = first non-empty row."""
        headers: list[str] | None = None
        for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if _is_empty_row(row):
                continue
            if headers is None:
                headers = self._make_headers(row)
                yield row_idx, headers, row, True
                continue
            yield row_idx, headers, row, False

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

    def read_headers(self, file_path: str, sheet_name: str | None = None) -> list[str]:
        """Return the header names of a sheet (first non-empty row)."""
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
            for _, headers, _, is_header in self._iter_sheet(sheet):
                if is_header:
                    return headers
            return []
        finally:
            wb.close()

    def stream_rows(
        self, file_path: str, sheet_name: str | None = None, with_formulas: bool = False
    ) -> Generator[list[dict[str, Any]], None, None]:
        """Yield batches of rows to prevent memory ballooning under 100k+ rows.

        With ``with_formulas`` each row that has formula cells carries ``_formulas``
        ({header: expression}); values are always the cached results, never evaluated.
        """
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        wb_f = openpyxl.load_workbook(file_path, read_only=True, data_only=False) if with_formulas else None
        try:
            sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
            formula_rows: Iterator[Any] = iter(())
            if wb_f is not None:
                formula_rows = self._iter_sheet(wb_f[sheet.title])
            pending_formula = next(formula_rows, None)
            batch: list[dict[str, Any]] = []
            for row_idx, headers, row, is_header in self._iter_sheet(sheet):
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
                headers: list[str] = []
                preview_rows: list[dict[str, Any]] = []
                total_rows = 0

                for row_idx, hdrs, row, is_header in self._iter_sheet(sheet):
                    if is_header:
                        headers = hdrs
                        continue
                    total_rows += 1
                    if total_rows <= 100:  # Save top 100 preview rows in AST
                        preview_rows.append(self._row_to_dict(row_idx, sheet.title, hdrs, row))
                    elif estimate:
                        declared = (sheet.max_row or 0) - 1  # minus the header row
                        total_rows = max(total_rows, declared)
                        break

                tables.append(
                    ParsedTable(
                        sheet_name=sheet.title,
                        headers=headers,
                        rows=preview_rows,
                        total_rows=total_rows,
                        total_cols=len(headers),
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
