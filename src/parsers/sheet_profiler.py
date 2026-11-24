"""Find the tables inside a workbook, whatever its layout.

Real spreadsheets are rarely a header in row 1 and data below it. They carry title, logo and date
lines, two-row headers under merged group cells, totals and subtotal rows, notes at the bottom, hidden
sheets, notes/data-dictionary sheets, and sometimes two tables in one sheet. This module reads the top
of every sheet (streamed, bounded) and describes each table it finds; nothing is imported or dropped
here, and every decision carries a human-readable reason that the wizard shows.

The output (:class:`TableRegion`) is what the streaming parser follows when it imports a table.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from itertools import islice
from typing import Any

import openpyxl

SCAN_ROWS = 400  # rows read per sheet to understand its layout
MAX_HEADER_SEARCH = 8  # rows at the top of a block that may hold titles before the header

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NUMBER_RE = re.compile(r"^[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?%?$")
_DATE_RE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}|^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$")
_TOTAL_RE = re.compile(
    r"^\s*(grand\s+total|sub\s*-?\s*total|totals?|sum|الإجمالي|إجمالي|اجمالي|الاجمالي|المجموع|مجموع|الإجمالى)\b",
    re.IGNORECASE,
)


def cell_kind(value: Any) -> str:
    """empty | number | date | bool | text for one cell (numbers stored as text count as numbers)."""
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int | float | Decimal):
        return "number"
    if isinstance(value, datetime.date | datetime.datetime | datetime.time):
        return "date"
    text = str(value).strip()
    if not text:
        return "empty"
    plain = text.translate(_ARABIC_DIGITS)
    if _NUMBER_RE.match(plain):
        return "number"
    if _DATE_RE.match(plain):
        return "date"
    return "text"


def _kinds(row: tuple[Any, ...]) -> list[str]:
    return [cell_kind(v) for v in row]


def _filled(row: tuple[Any, ...]) -> int:
    return sum(1 for v in row if cell_kind(v) != "empty")


@dataclass
class TableRegion:
    sheet: str
    header_rows: list[int]  # 1-based; [] = no header row (columns named by position)
    first_col: int  # 0-based, inclusive
    last_col: int  # 0-based, inclusive
    data_start: int  # first data row (1-based)
    end_row: int | None  # last row of the table (1-based); None = runs to the end of the sheet
    headers: list[str]
    kind: str  # records | document | ignored
    selected: bool  # imported by default
    estimated_rows: int
    confidence: float
    hidden: bool = False
    reasons: list[str] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)  # [{"row": n, "reason": "..."}] seen while scanning

    @property
    def table_id(self) -> str:
        return f"{self.sheet}!R{self.data_start}C{self.first_col + 1}"

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["table_id"] = self.table_id
        return out

    @staticmethod
    def from_dict(data: dict[str, Any]) -> TableRegion:
        keys = set(TableRegion.__dataclass_fields__)
        return TableRegion(**{k: v for k, v in data.items() if k in keys})


def make_headers(names: list[Any], first_col: int = 0) -> list[str]:
    """Header names: blank -> col_N (0-based sheet column, as earlier imports named it), duplicates -> name_2."""
    out: list[str] = []
    seen: dict[str, int] = {}
    for i, cell in enumerate(names):
        text = "" if cell is None else " ".join(str(cell).split())
        name = text or f"col_{first_col + i}"
        count = seen.get(name, 0) + 1
        seen[name] = count
        out.append(name if count == 1 else f"{name}_{count}")
    return out


def is_total_row(values: list[Any] | tuple[Any, ...]) -> bool:
    """A totals/subtotal line: its first non-empty cell says so (Total, الإجمالي, ...)."""
    for v in values:
        if cell_kind(v) == "empty":
            continue
        return isinstance(v, str) and bool(_TOTAL_RE.match(v))
    return False


def is_note_row(values: list[Any] | tuple[Any, ...], width: int) -> bool:
    """A free-text line inside a table area (a note, a source line, a signature)."""
    filled = [v for v in values if cell_kind(v) != "empty"]
    return width >= 3 and len(filled) == 1 and cell_kind(filled[0]) == "text" and len(str(filled[0])) >= 12


def skip_reason(values: list[Any] | tuple[Any, ...], width: int) -> str | None:
    """Why a row inside a table is not a record (None = it is one)."""
    if is_total_row(values):
        return "totals row"
    if is_note_row(values, width):
        return "note row"
    return None


def _header_like(row: tuple[Any, ...], width: int) -> bool:
    kinds = _kinds(row)
    filled = [k for k in kinds if k != "empty"]
    if len(filled) < 2 or len(filled) < 0.4 * width:
        return False
    texts = [str(v).strip() for v, k in zip(row, kinds, strict=False) if k == "text"]
    if len(texts) < 0.7 * len(filled):
        return False
    return len({t.casefold() for t in texts}) >= 0.8 * len(texts)


def _blocks(rows: list[tuple[Any, ...]]) -> list[tuple[int, int]]:
    """(start, end) indexes of runs of non-empty rows."""
    out: list[tuple[int, int]] = []
    start = None
    for i, row in enumerate(rows):
        empty = _filled(row) == 0
        if not empty and start is None:
            start = i
        elif empty and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(rows) - 1))
    return out


def _column_spans(rows: list[tuple[Any, ...]], start: int, end: int) -> list[tuple[int, int]]:
    """Side-by-side tables: split a block at runs of 2+ columns that are empty in every row of it."""
    width = max((len(rows[i]) for i in range(start, end + 1)), default=0)
    used = [
        any(i < len(rows[r]) and cell_kind(rows[r][i]) != "empty" for r in range(start, end + 1)) for i in range(width)
    ]
    spans: list[tuple[int, int]] = []
    s = None
    gap = 0
    for i, u in enumerate(used):
        if u:
            if s is None:
                s = i
            gap = 0
        elif s is not None:
            gap += 1
            if gap >= 2:  # one blank spacer column stays inside the table
                spans.append((s, i - gap))
                s = None
                gap = 0
    if s is not None:
        last = max(i for i, u in enumerate(used) if u)
        spans.append((s, last))
    return spans


def _is_title_block(sub: list[tuple[Any, ...]]) -> bool:
    return len(sub) <= 4 and all(_filled(r) <= 1 for r in sub)


def _find_header(sub: list[tuple[Any, ...]], width: int) -> tuple[int | None, bool]:
    """(index of the header row, whether the row above it is a merged group row)."""
    for i in range(min(MAX_HEADER_SEARCH, len(sub))):
        if not _header_like(sub[i], width):
            continue
        nxt = sub[i + 1] if i + 1 < len(sub) else None
        if nxt is not None and i + 2 < len(sub) and _header_like(nxt, width) and _filled(sub[i]) < _filled(nxt):
            # a group row with blanks under merged cells, then the full header
            return i + 1, True
        return i, False
    return None, False


def _profile_block(
    sheet: str,
    rows: list[tuple[Any, ...]],
    start: int,
    end: int,
    c0: int,
    c1: int,
    runs_past_scan: bool,
    declared_rows: int,
    hidden: bool,
    force_no_header: bool = False,
) -> TableRegion | None:
    width = c1 - c0 + 1
    sub = [tuple(r[c0 : c1 + 1]) + (None,) * max(0, c1 + 1 - len(r)) for r in rows[start : end + 1]]
    reasons: list[str] = []
    header_idx, grouped = (None, False) if force_no_header else _find_header(sub, width)
    header_rows: list[int] = []
    if header_idx is None:
        if len(sub) < 2 and not force_no_header:
            return None
        names = make_headers([None] * width, c0)
        data_from = 0
        if not force_no_header:
            reasons.append("no header row found: columns named by position")
        confidence = 0.4
    else:
        names_row: list[Any] = list(sub[header_idx])
        header_rows = [start + header_idx + 1]
        if grouped:
            group: str | None = None
            combined: list[Any] = []
            for top, name in zip(sub[header_idx - 1], names_row, strict=False):
                if cell_kind(top) != "empty":
                    group = " ".join(str(top).split())
                label = "" if name is None else " ".join(str(name).split())
                combined.append(f"{group} - {label}" if group and label and group != label else (label or group))
            names_row = combined
            header_rows = [start + header_idx, start + header_idx + 1]
            reasons.append(f"two-row header (rows {header_rows[0]}-{header_rows[1]}) combined into one name per column")
        titles = header_idx - (1 if grouped else 0)
        if titles >= 1:
            reasons.append(f"title row(s) {start + 1}-{start + titles} above the table skipped")
        names = make_headers(names_row, c0)
        data_from = header_idx + 1
        confidence = 0.9

    # a narrower table next to a longer one: its rows below the last filled one are not part of it
    while len(sub) > data_from and _filled(sub[-1]) == 0:
        sub.pop()
    skipped: list[dict[str, Any]] = []
    data_rows = texty = filled_cells = text_chars = 0
    for i in range(data_from, len(sub)):
        if _filled(sub[i]) == 0:
            continue
        reason = skip_reason(sub[i], width)
        if reason:
            skipped.append({"row": start + i + 1, "reason": reason})
            continue
        data_rows += 1
        kinds = _kinds(sub[i])
        texty += sum(1 for k in kinds if k == "text")
        filled_cells += sum(1 for k in kinds if k != "empty")
        text_chars += sum(len(str(v)) for v, k in zip(sub[i], kinds, strict=False) if k == "text")
    totals = sum(1 for s in skipped if s["reason"] == "totals row")
    if totals:
        reasons.append(f"{totals} totals row(s) left out")
    if len(skipped) - totals:
        reasons.append(f"{len(skipped) - totals} note row(s) left out")

    data_start = start + data_from + 1
    end_row = None if runs_past_scan else start + len(sub)
    estimated = data_rows
    if runs_past_scan:
        estimated = max(data_rows, declared_rows - data_start + 1)

    if data_rows == 0:
        kind = "ignored"
        reasons.append("no data rows under the header")
    elif (
        width <= 2
        and filled_cells
        and texty / filled_cells >= 0.8
        and (not header_rows or text_chars / max(texty, 1) >= 40)
    ):
        # sentences, not a short code/label lookup list
        kind = "document"
        reasons.append("text in one or two columns: read as notes for search, not as records")
    else:
        kind = "records"
    if hidden:
        reasons.append("hidden sheet: not imported unless you tick it")
    return TableRegion(
        sheet=sheet,
        header_rows=header_rows,
        first_col=c0,
        last_col=c1,
        data_start=data_start,
        end_row=end_row,
        headers=names,
        kind=kind,
        selected=kind == "records" and not hidden,
        estimated_rows=estimated,
        confidence=confidence,
        hidden=hidden,
        reasons=reasons,
        skipped=skipped,
    )


def profile_sheet(sheet: Any) -> list[TableRegion]:
    """Tables found in one worksheet (top to bottom, left to right)."""
    hidden = getattr(sheet, "sheet_state", "visible") != "visible"
    rows = [tuple(r) for r in islice(sheet.iter_rows(values_only=True), SCAN_ROWS + 1)]
    runs_past = len(rows) > SCAN_ROWS
    rows = rows[:SCAN_ROWS]
    declared = int(getattr(sheet, "max_row", 0) or 0)
    blocks = _blocks(rows)
    tables: list[TableRegion] = []
    pending_titles: list[str] = []  # title / date lines seen above the next table
    for bi, (start, end) in enumerate(blocks):
        last_block = bi == len(blocks) - 1
        reaches_end = last_block and runs_past
        for c0, c1 in _column_spans(rows, start, end):
            sub = [tuple(r[c0 : c1 + 1]) for r in rows[start : end + 1]]
            # a short block of one-cell lines above another block is a title / date line, not a table
            if not last_block and _is_title_block(sub):
                pending_titles.append(f"title row(s) {start + 1}-{end + 1} above the table skipped")
                continue
            prev = tables[-1] if tables else None
            same_cols = (
                prev is not None
                and prev.kind == "records"
                and prev.sheet == sheet.title
                and prev.first_col == c0
                and prev.last_col == c1
            )
            if same_cols and prev is not None:
                # no header, or a first line shaped like the rows above (text-heavy data such as names
                # and cities can look like a header): a blank line inside the data, the table continues
                first_data = rows[prev.data_start - 1][c0 : c1 + 1]
                shaped_like_data = _kinds(sub[0]) == _kinds(tuple(first_data) + (None,) * (len(sub[0]) - len(first_data)))
                same_cols = shaped_like_data or _find_header(sub, c1 - c0 + 1)[0] is None
            if same_cols and prev is not None:
                # same columns and no header: a blank line inside the data, the table continues
                extra = _profile_block(sheet.title, rows, start, end, c0, c1, reaches_end, declared, hidden, True)
                if extra is not None:
                    prev.end_row = extra.end_row
                    prev.estimated_rows += extra.estimated_rows
                    prev.skipped.extend(extra.skipped)
                continue
            region = _profile_block(sheet.title, rows, start, end, c0, c1, reaches_end, declared, hidden)
            if region is not None:
                region.reasons[:0] = pending_titles
                pending_titles = []
                tables.append(region)
    return tables


def profile_workbook(file_path: str) -> list[TableRegion]:
    """Every table in every sheet of a workbook."""
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        out: list[TableRegion] = []
        for sheet in wb.worksheets:
            out.extend(profile_sheet(sheet))
        return out
    finally:
        wb.close()
