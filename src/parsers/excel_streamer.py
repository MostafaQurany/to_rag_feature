"""High-performance streaming Excel parser using openpyxl read_only mode."""

import datetime
import math
from collections.abc import Generator, Iterator
from decimal import Decimal
from typing import Any

import openpyxl

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedTable


def _is_empty_cell(val: Any) -> bool:
    """Only None and blank strings are empty. 0 and False are real values."""
    return val is None or (isinstance(val, str) and val.strip() == "")


def _is_empty_row(row: tuple[Any, ...]) -> bool:
    return all(_is_empty_cell(c) for c in row)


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
        self, file_path: str, sheet_name: str | None = None
    ) -> Generator[list[dict[str, Any]], None, None]:
        """Yield batches of rows to prevent memory ballooning under 100k+ rows."""
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
            batch: list[dict[str, Any]] = []
            for row_idx, headers, row, is_header in self._iter_sheet(sheet):
                if is_header:
                    continue
                batch.append(self._row_to_dict(row_idx, sheet.title, headers, row))
                if len(batch) >= self.batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            wb.close()

    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Async facade over :meth:`parse_sync` (use ``asyncio.to_thread`` for big files)."""
        return self.parse_sync(file_path, file_id, file_name)

    def parse_sync(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Parse Excel file into standard ParsedDocument with preview rows."""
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
