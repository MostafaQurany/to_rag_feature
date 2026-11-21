"""High-performance streaming Excel parser using openpyxl read_only mode."""

import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncGenerator, Generator

import openpyxl

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedTable


class ExcelStreamParser(BaseDocumentParser):
    def __init__(self, batch_size: int = 500):
        self.batch_size = batch_size

    def _normalize_cell_value(self, val: Any) -> Any:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return Decimal(str(val))
        if isinstance(val, (datetime.date, datetime.datetime)):
            return val.isoformat()
        return str(val).strip()

    def stream_rows(
        self, file_path: str, sheet_name: str | None = None
    ) -> Generator[list[dict[str, Any]], None, None]:
        """Yield batches of rows to prevent memory ballooning under 100k+ rows."""
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        sheet = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active

        headers: list[str] = []
        batch: list[dict[str, Any]] = []

        for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if row_idx == 1:
                # Header row
                headers = [str(c).strip() if c is not None else f"col_{i}" for i, c in enumerate(row)]
                continue

            if not any(row):  # Skip completely empty rows
                continue

            row_dict: dict[str, Any] = {
                "_row_index": row_idx,
                "_sheet": sheet.title,
            }
            for col_idx, (col_name, cell_val) in enumerate(zip(headers, row, strict=False)):
                normalized_val = self._normalize_cell_value(cell_val)
                row_dict[col_name] = normalized_val

            batch.append(row_dict)
            if len(batch) >= self.batch_size:
                yield batch
                batch = []

        if batch:
            yield batch
        wb.close()

    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Parse Excel file into standard ParsedDocument with preview rows."""
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        tables: list[ParsedTable] = []

        for sheet in wb.worksheets:
            headers: list[str] = []
            preview_rows: list[dict[str, Any]] = []
            total_rows = 0

            for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if not any(row):
                    continue
                if row_idx == 1:
                    headers = [str(c).strip() if c is not None else f"col_{i}" for i, c in enumerate(row)]
                    continue

                total_rows += 1
                if total_rows <= 100:  # Save top 100 preview rows in AST
                    row_dict = {
                        headers[i]: self._normalize_cell_value(val)
                        for i, val in enumerate(row)
                        if i < len(headers)
                    }
                    row_dict["_row_index"] = row_idx
                    row_dict["_sheet"] = sheet.title
                    preview_rows.append(row_dict)

            tables.append(
                ParsedTable(
                    sheet_name=sheet.title,
                    headers=headers,
                    rows=preview_rows,
                    total_rows=total_rows,
                    total_cols=len(headers),
                )
            )

        wb.close()

        return ParsedDocument(
            file_id=file_id,
            file_name=file_name,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            total_pages=len(tables),
            tables=tables,
            metadata={"sheet_names": [t.sheet_name for t in tables]},
        )
