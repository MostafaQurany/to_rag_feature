"""Streaming CSV/TSV parser with encoding detection, delimiter sniffing, and bounded memory."""

from __future__ import annotations

import codecs
import csv
import os
import random
from collections.abc import Generator
from typing import Any

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedTable
from src.parsers.sheet_profiler import make_headers

SAMPLE_BYTES = 65_536
UTF8_SCAN_CHUNK = 1024 * 1024
CANDIDATE_DELIMITERS = (",", ";", "\t", "|")
PREVIEW_ROW_LIMIT = 100
SAMPLE_ROWS = 300


def _is_empty_row(row: list[str]) -> bool:
    return all(cell.strip() == "" for cell in row)


def _normalize_cell(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = val.strip()
    return stripped if stripped else None


class CsvStreamParser(BaseDocumentParser):
    """Streaming parser for CSV, TSV, and delimited text exports."""

    def __init__(self, batch_size: int = 500) -> None:
        self.batch_size = batch_size

    @staticmethod
    def detect_encoding(file_path: str | os.PathLike[str]) -> str:
        """Detect encoding: utf-8-sig (BOM), utf-8, or cp1256 for Arabic Windows exports."""
        path = os.fspath(file_path)
        with open(path, "rb") as fh:
            prefix = fh.read(3)
            if prefix == b"\xef\xbb\xbf":
                return "utf-8-sig"
            fh.seek(0)
            decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
            try:
                while chunk := fh.read(UTF8_SCAN_CHUNK):
                    decoder.decode(chunk, final=False)
                decoder.decode(b"", final=True)
                return "utf-8"
            except UnicodeDecodeError:
                return "cp1256"

    @staticmethod
    def _fallback_delimiter(sample_text: str) -> str:
        lines = [line for line in sample_text.splitlines()[:20] if line.strip()]
        if not lines:
            return ","
        best_delim = ","
        best_score = -1
        for delim in CANDIDATE_DELIMITERS:
            counts = [line.count(delim) for line in lines]
            total = sum(counts)
            if total == 0:
                continue
            # Prefer delimiters that appear consistently across lines with >0 occurrences.
            nonzero = sum(1 for c in counts if c > 0)
            consistent = len(set(counts)) == 1 and counts[0] > 0
            score = (1_000_000 if consistent else 0) + nonzero * 1000 + total
            if score > best_score:
                best_score = score
                best_delim = delim
        return best_delim

    @classmethod
    def detect_delimiter(cls, file_path: str | os.PathLike[str], encoding: str) -> str:
        """Sniff delimiter among ',', ';', '\\t', '|' using csv.Sniffer with deterministic fallback."""
        path = os.fspath(file_path)
        with open(path, encoding=encoding, errors="replace", newline="") as fh:
            sample = fh.read(SAMPLE_BYTES)

        if not sample.strip():
            return ","

        # Trim trailing partial line if sample hit the byte limit mid-line.
        if len(sample) == SAMPLE_BYTES and "\n" in sample:
            sample = sample.rsplit("\n", 1)[0]

        try:
            dialect = csv.Sniffer().sniff(sample, delimiters="".join(CANDIDATE_DELIMITERS))
            if dialect.delimiter in CANDIDATE_DELIMITERS:
                return dialect.delimiter
        except csv.Error:
            pass

        return cls._fallback_delimiter(sample)

    @staticmethod
    def _row_to_dict(
        row_idx: int,
        sheet_name: str,
        headers: list[str],
        row: list[str],
    ) -> dict[str, Any]:
        row_dict: dict[str, Any] = {"_row_index": row_idx, "_sheet": sheet_name}
        width = max(len(headers), len(row))
        for i in range(width):
            name = headers[i] if i < len(headers) else f"col_{i}"
            val = _normalize_cell(row[i]) if i < len(row) else None
            row_dict[name] = val
        return row_dict

    def _iter_records(
        self,
        file_path: str | os.PathLike[str],
        encoding: str,
        delimiter: str,
    ) -> Generator[tuple[int, list[str], list[str], bool], None, None]:
        """Yield (row_idx, headers, raw_row, is_header) while streaming line by line."""
        path = os.fspath(file_path)
        headers: list[str] | None = None
        with open(path, encoding=encoding, newline="") as fh:
            reader = csv.reader(fh, delimiter=delimiter)
            prev_line_num = reader.line_num
            for row in reader:
                row_idx = prev_line_num + 1
                prev_line_num = reader.line_num
                if _is_empty_row(row):
                    continue
                if headers is None:
                    headers = make_headers(list(row), first_col=0)
                    yield row_idx, headers, row, True
                    continue
                yield row_idx, headers, row, False

    def stream_rows(
        self,
        file_path: str | os.PathLike[str],
        encoding: str | None = None,
        delimiter: str | None = None,
    ) -> Generator[list[dict[str, Any]], None, None]:
        """Stream parsed data rows in fixed-size batches with constant memory."""
        path = os.fspath(file_path)
        enc = encoding or self.detect_encoding(path)
        delim = delimiter or self.detect_delimiter(path, enc)
        sheet_name = os.path.basename(path)

        batch: list[dict[str, Any]] = []
        for row_idx, headers, row, is_header in self._iter_records(path, enc, delim):
            if is_header:
                continue
            batch.append(self._row_to_dict(row_idx, sheet_name, headers, row))
            if len(batch) >= self.batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Async facade over :meth:`parse_sync`."""
        return self.parse_sync(file_path, file_id, file_name)

    def parse_sync(
        self, file_path: str | os.PathLike[str], file_id: str, file_name: str
    ) -> ParsedDocument:
        """Stream file once to produce a ParsedDocument with preview rows and reservoir samples."""
        path = os.fspath(file_path)
        encoding = self.detect_encoding(path)
        delimiter = self.detect_delimiter(path, encoding)
        sheet_name = os.path.basename(path)

        headers: list[str] = []
        preview_rows: list[dict[str, Any]] = []
        total_rows = 0
        sample: list[list[str | None]] = []
        rng = random.Random(0)

        for row_idx, hdrs, row, is_header in self._iter_records(path, encoding, delimiter):
            if is_header:
                headers = hdrs
                continue
            total_rows += 1
            normalized = [_normalize_cell(cell) for cell in row]
            if len(sample) < SAMPLE_ROWS:
                sample.append(normalized)
            else:
                j = rng.randrange(total_rows)
                if j < SAMPLE_ROWS:
                    sample[j] = normalized
            if total_rows <= PREVIEW_ROW_LIMIT:
                preview_rows.append(self._row_to_dict(row_idx, sheet_name, headers, row))

        column_samples: dict[str, list[str]] = {h: [] for h in headers}
        for srow in sample:
            for i, h in enumerate(headers):
                v = srow[i] if i < len(srow) else None
                if v is not None:
                    column_samples[h].append(v)

        table = ParsedTable(
            sheet_name=sheet_name,
            headers=headers,
            rows=preview_rows,
            total_rows=total_rows,
            total_cols=len(headers),
            column_samples=column_samples,
        )
        return ParsedDocument(
            file_id=file_id,
            file_name=file_name,
            mime_type="text/csv",
            total_pages=1,
            tables=[table],
            metadata={"encoding": encoding, "delimiter": delimiter},
        )
