"""One entry point for tabular files: .xlsx through ExcelStreamParser, .csv / .tsv through CsvStreamParser.

Callers (analysis, split, process, dry run, import pipeline) use the same methods whatever the format;
a CSV has one table, no formulas and no layout regions, and its rows name the uploaded file as their sheet.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from src.parsers.base import ParsedDocument
from src.parsers.csv_streamer import CsvStreamParser
from src.parsers.excel_streamer import ExcelStreamParser
from src.parsers.sheet_profiler import TableRegion, make_headers

TEXT_TABLE_SUFFIXES = (".csv", ".tsv")


def is_text_table(file_name: str) -> bool:
    return file_name.lower().endswith(TEXT_TABLE_SUFFIXES)


def is_table_file(file_name: str) -> bool:
    return file_name.lower().endswith((".xlsx", *TEXT_TABLE_SUFFIXES))


class CsvTableParser:
    """ExcelStreamParser's interface over a delimited text file."""

    def __init__(self, display_name: str, batch_size: int = 500) -> None:
        self.display_name = display_name
        self._csv = CsvStreamParser(batch_size=batch_size)
        self.last_region: TableRegion | None = None
        self.encoding: str | None = None
        self.delimiter: str | None = None

    @staticmethod
    def has_formulas(file_path: str) -> bool:
        return False

    @staticmethod
    def read_formulas(file_path: str, sheet_name: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return []

    def read_headers(self, file_path: str, sheet_name: str | None = None, region: Any = None) -> list[str]:
        enc = self._csv.detect_encoding(file_path)
        delim = self._csv.detect_delimiter(file_path, enc)
        for _, headers, _, is_header in self._csv._iter_records(file_path, enc, delim):
            if is_header:
                return headers
        return make_headers([])

    def stream_rows(
        self,
        file_path: str,
        sheet_name: str | None = None,
        with_formulas: bool = False,
        region: Any = None,
        skipped: list[dict[str, Any]] | None = None,
    ) -> Generator[list[dict[str, Any]], None, None]:
        self.encoding = self._csv.detect_encoding(file_path)
        self.delimiter = self._csv.detect_delimiter(file_path, self.encoding)
        for batch in self._csv.stream_rows(file_path, self.encoding, self.delimiter):
            for row in batch:
                row["_sheet"] = self.display_name
            yield batch

    def parse_sync(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        doc = self._csv.parse_sync(file_path, file_id, file_name)
        for table in doc.tables:
            table.sheet_name = self.display_name
            for row in table.rows:
                row["_sheet"] = self.display_name
        return doc


def table_parser(file_name: str, batch_size: int = 500) -> ExcelStreamParser | CsvTableParser:
    if is_text_table(file_name):
        return CsvTableParser(file_name, batch_size=batch_size)
    return ExcelStreamParser(batch_size=batch_size)
