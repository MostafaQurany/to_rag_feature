"""Fast streaming .xlsx reader with cell-by-cell openpyxl parity."""

from __future__ import annotations

import datetime
import os
import posixpath
import re
import zipfile
from collections.abc import Iterator
from types import TracebackType
from typing import IO, Any
from xml.etree import ElementTree as stdlib_et

try:
    from lxml import etree as lxml_et

    _HAS_LXML = True
except ImportError:  # pragma: no cover - fallback when lxml is absent
    lxml_et = None
    _HAS_LXML = False

SHEET_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
STRICT_MAIN_NS = "http://purl.oclc.org/ooxml/spreadsheetml/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_TAG_WORKBOOK_PR = f"{{{SHEET_MAIN_NS}}}workbookPr"
_TAG_SHEET = f"{{{SHEET_MAIN_NS}}}sheet"
_TAG_REL_ID = f"{{{REL_NS}}}id"
_TAG_SI = f"{{{SHEET_MAIN_NS}}}si"
_TAG_T = f"{{{SHEET_MAIN_NS}}}t"
_TAG_R = f"{{{SHEET_MAIN_NS}}}r"
_TAG_NUM_FMT = f"{{{SHEET_MAIN_NS}}}numFmt"
_TAG_CELL_XFS = f"{{{SHEET_MAIN_NS}}}cellXfs"
_TAG_XF = f"{{{SHEET_MAIN_NS}}}xf"

_TAG_DIMENSION = f"{{{SHEET_MAIN_NS}}}dimension"
_TAG_SHEET_DATA = f"{{{SHEET_MAIN_NS}}}sheetData"
_TAG_ROW = f"{{{SHEET_MAIN_NS}}}row"
_TAG_C = f"{{{SHEET_MAIN_NS}}}c"
_TAG_V = f"{{{SHEET_MAIN_NS}}}v"
_TAG_IS = f"{{{SHEET_MAIN_NS}}}is"

_TAG_RELATIONSHIP = f"{{{PKG_REL_NS}}}Relationship"

WINDOWS_EPOCH = datetime.datetime(1899, 12, 30)
MAC_EPOCH = datetime.datetime(1904, 1, 1)
SECS_PER_DAY = 86400

BUILTIN_FORMATS: dict[int, str] = {
    0: "General",
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    5: '"$"#,##0_);("$"#,##0)',
    6: '"$"#,##0_);[Red]("$"#,##0)',
    7: '"$"#,##0.00_);("$"#,##0.00)',
    8: '"$"#,##0.00_);[Red]("$"#,##0.00)',
    9: "0%",
    10: "0.00%",
    11: "0.00E+00",
    12: "# ?/?",
    13: "# ??/??",
    14: "mm-dd-yy",
    15: "d-mmm-yy",
    16: "d-mmm",
    17: "mmm-yy",
    18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM",
    20: "h:mm",
    21: "h:mm:ss",
    22: "m/d/yy h:mm",
    37: "#,##0_);(#,##0)",
    38: "#,##0_);[Red](#,##0)",
    39: "#,##0.00_);(#,##0.00)",
    40: "#,##0.00_);[Red](#,##0.00)",
    41: r'_(* #,##0_);_(* \(#,##0\);_(* "-"_);_(@_)',
    42: r'_("$"* #,##0_);_("$"* \(#,##0\);_("$"* "-"_);_(@_)',
    43: r'_(* #,##0.00_);_(* \(#,##0.00\);_(* "-"??_);_(@_)',
    44: r'_("$"* #,##0.00_)_("$"* \(#,##0.00\)_("$"* "-"??_)_(@_)',
    45: "mm:ss",
    46: "[h]:mm:ss",
    47: "mmss.0",
    48: "##0.0E+0",
    49: "@",
}

_STRIP_RE = re.compile(r'".*?"|\[(?!hh?\]|mm?\]|ss?\])[^\]]*\]')
_DATE_TOKEN_RE = re.compile(r"(?<![_\\])[dmhysDMHYS]")
_TIMEDELTA_RE = re.compile(
    r"\[hh?\](:mm(:ss(\.0*)?)?)?|\[mm?\](:ss(\.0*)?)?|\[ss?\](\.0*)?",
    re.IGNORECASE,
)
_ISO_REGEX = re.compile(
    r"(?P<date>(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2}))?T?"
    r"(?P<time>(?P<hour>\d{2}):(?P<minute>\d{2})"
    r"(:(?P<second>\d{2})(?P<microsecond>\.\d{1,3})?)?)?Z?"
)
_ISO_DURATION = re.compile(
    r"PT((?P<hours>\d+)H)?((?P<minutes>\d+)M)?((?P<seconds>\d+(\.\d{1,3})?)S)?"
)
_SUPPORTED_CELL_TYPES = frozenset({"n", "s", "b", "str", "inlineStr", "d", "e"})


class UnsupportedWorkbook(Exception):
    """Raised when a workbook uses an OOXML feature not supported by FastXlsxReader."""


def _is_date_format(fmt: str | None) -> bool:
    if fmt is None:
        return False
    first = fmt.split(";")[0]
    stripped = _STRIP_RE.sub("", first)
    return _DATE_TOKEN_RE.search(stripped) is not None


def _is_timedelta_format(fmt: str | None) -> bool:
    if fmt is None:
        return False
    first = fmt.split(";")[0]
    return _TIMEDELTA_RE.search(first) is not None


def _from_excel(
    value: int | float, epoch: datetime.datetime, timedelta: bool = False
) -> datetime.datetime | datetime.time | datetime.timedelta:
    """Convert an Excel serial number identically to openpyxl.utils.datetime.from_excel."""
    if timedelta:
        td = datetime.timedelta(days=value)
        if td.microseconds:
            td = datetime.timedelta(
                seconds=td.total_seconds() // 1,
                microseconds=round(td.microseconds, -3),
            )
        return td

    day, fraction = divmod(value, 1)
    diff = datetime.timedelta(milliseconds=round(fraction * SECS_PER_DAY * 1000))
    if 0 <= value < 1 and diff.days == 0:
        mins, seconds = divmod(diff.seconds, 60)
        hours, mins = divmod(mins, 60)
        return datetime.time(hours, mins, seconds, diff.microseconds)
    if 0 < value < 60 and epoch == WINDOWS_EPOCH:
        day += 1
    return epoch + datetime.timedelta(days=day) + diff


def _from_iso8601(
    formatted_string: str,
) -> datetime.datetime | datetime.date | datetime.time | datetime.timedelta | None:
    """Parse an OOXML ISO-8601 date/time/duration string identically to openpyxl."""
    if not formatted_string:
        return None
    match = _ISO_REGEX.match(formatted_string)
    if match and any(match.groups()):
        date_part = match.group("date")
        time_part = match.group("time")
        year = int(match.group("year") or 0)
        month = int(match.group("month") or 0)
        day = int(match.group("day") or 0)
        hour = int(match.group("hour") or 0)
        minute = int(match.group("minute") or 0)
        second = int(match.group("second") or 0)
        ms_str = match.group("microsecond")
        microsecond = int(float(ms_str) * 1_000_000) if ms_str else 0
        if not date_part:
            return datetime.time(hour, minute, second, microsecond)
        if not time_part:
            return datetime.date(year, month, day)
        return datetime.datetime(year, month, day, hour, minute, second, microsecond)

    dur = _ISO_DURATION.match(formatted_string)
    if dur and any(dur.groups()):
        hours = float(dur.group("hours") or 0)
        minutes = float(dur.group("minutes") or 0)
        seconds = float(dur.group("seconds") or 0)
        return datetime.timedelta(hours=hours, minutes=minutes, seconds=seconds)

    raise UnsupportedWorkbook(f"Unsupported ISO-8601 datetime value: {formatted_string!r}")


def _cast_number(value: str) -> int | float:
    if "." in value or "E" in value or "e" in value:
        return float(value)
    return int(value)


def _col_index(coord: str) -> int:
    """Parse 1-based column index from an A1 coordinate without regex overhead."""
    col = 0
    for ch in coord:
        o = ord(ch)
        if o < 65:
            break
        if o >= 97:
            o -= 32
        col = col * 26 + (o - 64)
    return col


def _row_col_from_coord(coord: str) -> tuple[int, int]:
    col = 0
    row = 0
    for ch in coord:
        o = ord(ch)
        if o >= 65:
            if o >= 97:
                o -= 32
            col = col * 26 + (o - 64)
        elif 48 <= o <= 57:
            row = row * 10 + (o - 48)
    return col, row


def _parse_dimension_ref(ref: str) -> tuple[int, int, int, int] | None:
    if not ref:
        return None
    cleaned = ref.replace("$", "").strip()
    if ":" in cleaned:
        left, right = cleaned.split(":", 1)
        min_col, min_row = _row_col_from_coord(left)
        max_col, max_row = _row_col_from_coord(right)
    else:
        min_col, min_row = _row_col_from_coord(cleaned)
        max_col, max_row = min_col, min_row
    if min_col <= 0 or min_row <= 0 or max_col <= 0 or max_row <= 0:
        return None
    return min_col, min_row, max_col, max_row


def _resolve_target(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def _extract_rich_or_plain_text(elem: Any) -> str:
    """Extract text from <si> or <is> matching openpyxl Text.content (ignoring <rPh>)."""
    parts: list[str] = []
    for child in elem:
        tag = child.tag
        if tag == _TAG_T:
            if child.text is not None:
                parts.append(child.text)
        elif tag == _TAG_R:
            for sub in child:
                if sub.tag == _TAG_T and sub.text is not None:
                    parts.append(sub.text)
                    break
    return "".join(parts)


def _xml_fromstring(data: bytes) -> Any:
    if _HAS_LXML and lxml_et is not None:
        return lxml_et.fromstring(data)
    return stdlib_et.fromstring(data)


def _iterparse_tags(src: IO[bytes], tags: tuple[str, ...]) -> Iterator[Any]:
    """Stream matching end elements with bounded memory."""
    if _HAS_LXML and lxml_et is not None:
        context = lxml_et.iterparse(src, events=("end",), tag=tags)
        for _, elem in context:
            yield elem
            elem.clear()
            parent = elem.getparent()
            if parent is not None:
                parent.remove(elem)
        return

    tag_set = set(tags)
    root: Any = None
    sheet_data: Any = None
    for event, elem in stdlib_et.iterparse(src, events=("start", "end")):
        if event == "start":
            if root is None:
                root = elem
            elif elem.tag == _TAG_SHEET_DATA:
                sheet_data = elem
            continue
        if elem.tag in tag_set:
            yield elem
            elem.clear()
            if sheet_data is not None and elem.tag == _TAG_ROW:
                sheet_data.clear()
        elif elem.tag == _TAG_DIMENSION:
            elem.clear()
    if root is not None:
        root.clear()


class FastXlsxReader:
    """Streaming .xlsx reader operating directly on the zip archive."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = os.fspath(path)
        try:
            self._zf = zipfile.ZipFile(self._path, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise UnsupportedWorkbook(f"Cannot open zip archive: {exc}") from exc

        try:
            self._namelist = set(self._zf.namelist())
            if "EncryptionInfo" in self._namelist or "EncryptedPackage" in self._namelist:
                raise UnsupportedWorkbook("Encrypted workbooks are not supported")

            self._epoch = WINDOWS_EPOCH
            self._sheets: list[tuple[str, str, str, str]] = []  # (name, state, target, rel_type)
            self._sheet_map: dict[str, tuple[str, str, str]] = {}
            self._shared_strings: list[str] | None = None
            self._styles_target: str | None = None
            self._strings_target: str | None = None
            self._date_formats: set[int] = set()
            self._timedelta_formats: set[int] = set()

            self._load_workbook_metadata()
            self._load_styles()
            self._load_shared_strings()
        except Exception:
            self._zf.close()
            raise

    def __enter__(self) -> FastXlsxReader:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying zip archive."""
        if getattr(self, "_zf", None) is not None:
            self._zf.close()

    def _find_workbook_path(self) -> str:
        if "xl/workbook.xml" in self._namelist:
            return "xl/workbook.xml"
        if "_rels/.rels" in self._namelist:
            root = _xml_fromstring(self._zf.read("_rels/.rels"))
            for rel in root:
                rtype = rel.get("Type", "")
                if rtype.endswith("/officeDocument"):
                    target = str(rel.get("Target") or "").lstrip("/")
                    if target in self._namelist:
                        return target
        raise UnsupportedWorkbook("Workbook does not contain xl/workbook.xml")

    def _load_workbook_metadata(self) -> None:
        wb_path = self._find_workbook_path()
        wb_dir, wb_file = posixpath.split(wb_path)
        rels_path = posixpath.join(wb_dir, "_rels", f"{wb_file}.rels")
        if rels_path not in self._namelist:
            raise UnsupportedWorkbook(f"Missing workbook relationships: {rels_path}")

        rels_root = _xml_fromstring(self._zf.read(rels_path))
        rels: dict[str, tuple[str, str]] = {}
        for rel in rels_root:
            if rel.tag != _TAG_RELATIONSHIP:
                continue
            rid = rel.get("Id")
            target = rel.get("Target")
            rtype = rel.get("Type", "")
            if not rid or not target:
                continue
            if rel.get("TargetMode") == "External":
                rels[rid] = (target, rtype)
            else:
                resolved = _resolve_target(wb_dir, target)
                rels[rid] = (resolved, rtype)
                if rtype.endswith("/styles"):
                    self._styles_target = resolved
                elif rtype.endswith("/sharedStrings"):
                    self._strings_target = resolved

        wb_root = _xml_fromstring(self._zf.read(wb_path))
        if STRICT_MAIN_NS in wb_root.tag:
            raise UnsupportedWorkbook("Strict OOXML workbooks are not supported")
        if wb_root.tag != f"{{{SHEET_MAIN_NS}}}workbook":
            raise UnsupportedWorkbook(f"Unexpected workbook root tag: {wb_root.tag}")
        if wb_root.get("conformance") == "strict":
            raise UnsupportedWorkbook("Strict OOXML workbooks are not supported")

        for elem in wb_root:
            if elem.tag == _TAG_WORKBOOK_PR:
                d1904 = (elem.get("date1904") or "").strip().lower()
                if d1904 in {"1", "true"}:
                    self._epoch = MAC_EPOCH
            elif elem.tag == f"{{{SHEET_MAIN_NS}}}sheets":
                for sheet_el in elem:
                    if sheet_el.tag != _TAG_SHEET:
                        continue
                    name = sheet_el.get("name")
                    rid = sheet_el.get(_TAG_REL_ID)
                    state = sheet_el.get("state") or "visible"
                    if not name or not rid or rid not in rels:
                        raise UnsupportedWorkbook(f"Invalid sheet entry in workbook.xml: {name!r}")
                    target, rtype = rels[rid]
                    self._sheets.append((name, state, target, rtype))
                    self._sheet_map[name] = (state, target, rtype)

    def _load_styles(self) -> None:
        styles_path = self._styles_target or (
            "xl/styles.xml" if "xl/styles.xml" in self._namelist else None
        )
        if not styles_path or styles_path not in self._namelist:
            return

        custom: dict[int, str] = {}
        xf_num_fmt_ids: list[int] = []

        root = _xml_fromstring(self._zf.read(styles_path))
        for elem in root:
            if elem.tag == f"{{{SHEET_MAIN_NS}}}numFmts":
                for nf in elem:
                    if nf.tag != _TAG_NUM_FMT:
                        continue
                    nf_id = nf.get("numFmtId")
                    fmt_code = nf.get("formatCode")
                    if nf_id is not None and fmt_code is not None:
                        custom[int(nf_id)] = fmt_code
            elif elem.tag == _TAG_CELL_XFS:
                for xf in elem:
                    if xf.tag != _TAG_XF:
                        continue
                    nf_id = xf.get("numFmtId")
                    xf_num_fmt_ids.append(int(nf_id) if nf_id is not None else 0)

        for idx, num_fmt_id in enumerate(xf_num_fmt_ids):
            fmt = custom[num_fmt_id] if num_fmt_id in custom else BUILTIN_FORMATS.get(num_fmt_id)
            if _is_date_format(fmt):
                self._date_formats.add(idx)
            if _is_timedelta_format(fmt):
                self._timedelta_formats.add(idx)

    def _load_shared_strings(self) -> None:
        ss_path = self._strings_target or (
            "xl/sharedStrings.xml" if "xl/sharedStrings.xml" in self._namelist else None
        )
        if not ss_path or ss_path not in self._namelist:
            return

        strings: list[str] = []
        with self._zf.open(ss_path, "r") as fh:
            for si in _iterparse_tags(fh, (_TAG_SI,)):
                text = _extract_rich_or_plain_text(si)
                if "x005F_" in text:
                    text = text.replace("x005F_", "")
                strings.append(text)
        self._shared_strings = strings

    def sheet_names(self) -> list[str]:
        """Return sheet names in workbook order."""
        return [name for name, _, _, _ in self._sheets]

    def sheet_state(self, name: str) -> str:
        """Return 'visible', 'hidden', or 'veryHidden' for the given sheet."""
        if name not in self._sheet_map:
            raise KeyError(f"Worksheet {name!r} does not exist.")
        return self._sheet_map[name][0]

    def _parse_cell_value(self, cell_el: Any) -> Any:
        data_type = cell_el.get("t", "n")
        if data_type not in _SUPPORTED_CELL_TYPES:
            raise UnsupportedWorkbook(f"Unsupported cell type: {data_type!r}")

        if data_type == "inlineStr":
            for child in cell_el:
                if child.tag == _TAG_IS:
                    return _extract_rich_or_plain_text(child)
            return None

        val_text: str | None = None
        for child in cell_el:
            if child.tag == _TAG_V:
                val_text = child.text or None
                break

        if val_text is None:
            return None

        if data_type == "n":
            try:
                num = _cast_number(val_text)
            except ValueError as exc:
                raise UnsupportedWorkbook(f"Invalid numeric cell value: {val_text!r}") from exc
            if self._date_formats:
                style_str = cell_el.get("s")
                style_id = int(style_str) if style_str else 0
                if style_id in self._date_formats:
                    try:
                        return _from_excel(
                            num, self._epoch, timedelta=style_id in self._timedelta_formats
                        )
                    except (OverflowError, ValueError):
                        return "#VALUE!"
            return num

        if data_type == "s":
            if self._shared_strings is None:
                raise UnsupportedWorkbook("Shared string cell found but sharedStrings.xml missing")
            idx = int(val_text)
            if idx < 0 or idx >= len(self._shared_strings):
                raise UnsupportedWorkbook(f"Shared string index out of range: {idx}")
            return self._shared_strings[idx]

        if data_type == "b":
            return bool(int(val_text))

        if data_type in {"str", "e"}:
            return val_text

        # data_type == "d"
        return _from_iso8601(val_text)

    def iter_rows(
        self,
        sheet_name: str,
        min_row: int = 1,
        max_row: int | None = None,
        min_col: int = 1,
        max_col: int | None = None,
    ) -> Iterator[tuple[Any, ...]]:
        """Stream rows as tuples matching openpyxl read_only=True, data_only=True, values_only=True."""
        if sheet_name not in self._sheet_map:
            raise KeyError(f"Worksheet {sheet_name!r} does not exist.")
        _, target, rtype = self._sheet_map[sheet_name]
        if not rtype.endswith("/worksheet"):
            raise UnsupportedWorkbook(f"Non-worksheet sheet {sheet_name!r} ({rtype})")
        if target not in self._namelist:
            raise UnsupportedWorkbook(f"Missing worksheet XML: {target}")

        start_row = 1 if min_row is None else min_row
        start_col = 1 if min_col is None else min_col
        eff_max_col: int | None = max_col
        eff_max_row: int | None = max_row
        empty_row: tuple[Any, ...] = (
            (None,) * max(0, eff_max_col + 1 - start_col) if eff_max_col is not None else ()
        )
        template_row: list[Any] | None = (
            [None] * (eff_max_col + 1 - start_col)
            if eff_max_col is not None and eff_max_col >= start_col
            else None
        )

        counter = start_row
        row_counter = 0

        shared_strings = self._shared_strings
        n_shared = len(shared_strings) if shared_strings is not None else -1
        date_formats = self._date_formats
        timedelta_formats = self._timedelta_formats
        has_dates = bool(date_formats)
        epoch = self._epoch
        date_cache: dict[tuple[int | float, bool], Any] = {}

        tag_dim = _TAG_DIMENSION
        tag_row = _TAG_ROW
        tag_c = _TAG_C
        tag_v = _TAG_V
        tag_is = _TAG_IS
        supported_types = _SUPPORTED_CELL_TYPES

        with self._zf.open(target, "r") as fh:
            if _HAS_LXML and lxml_et is not None:
                def _stream() -> Iterator[Any]:
                    for _, el in lxml_et.iterparse(fh, events=("end",), tag=(tag_dim, tag_row)):
                        yield el
                        el.clear()
                        parent = el.getparent()
                        if parent is not None:
                            parent.remove(el)
                elem_iter = _stream()
            else:
                elem_iter = _iterparse_tags(fh, (tag_dim, tag_row))

            for elem in elem_iter:
                if elem.tag == tag_dim:
                    bounds = _parse_dimension_ref(elem.get("ref", ""))
                    if bounds is not None:
                        _, _, dim_max_col, dim_max_row = bounds
                        if eff_max_col is None:
                            eff_max_col = dim_max_col
                            width = max(0, eff_max_col + 1 - start_col)
                            empty_row = (None,) * width
                            template_row = [None] * width if width > 0 else None
                        if eff_max_row is None:
                            eff_max_row = dim_max_row
                    continue

                # elem.tag == _TAG_ROW
                r_attr = elem.get("r")
                if r_attr is not None:
                    try:
                        row_counter = int(r_attr)
                    except ValueError:
                        val_f = float(r_attr)
                        if val_f.is_integer():
                            row_counter = int(val_f)
                        else:
                            raise UnsupportedWorkbook(f"Invalid row number: {r_attr!r}") from None
                else:
                    row_counter += 1

                if eff_max_row is not None and row_counter > eff_max_row:
                    break
                if row_counter < start_row:
                    continue

                while counter < row_counter:
                    counter += 1
                    yield empty_row

                col_counter = 0
                if eff_max_col is not None:
                    if template_row is None:
                        yield ()
                        counter += 1
                        continue
                    row_buf = template_row.copy()
                    for cell_el in elem:
                        if cell_el.tag != tag_c:
                            continue
                        coord = cell_el.get("r")
                        if coord:
                            if len(coord) >= 2 and "A" <= coord[0] <= "Z" and coord[1] < "A":
                                col_idx = ord(coord[0]) - 64
                            else:
                                col_idx = _col_index(coord)
                            col_counter = col_idx
                        else:
                            col_counter += 1
                            col_idx = col_counter
                        if not (start_col <= col_idx <= eff_max_col):
                            continue

                        data_type = cell_el.get("t")
                        if data_type is None or data_type == "n":
                            n_ch = len(cell_el)
                            if n_ch == 1 and cell_el[0].tag == tag_v:
                                val_text = cell_el[0].text or None
                            elif n_ch:
                                val_text = None
                                for child in cell_el:
                                    if child.tag == tag_v:
                                        val_text = child.text or None
                                        break
                            else:
                                val_text = None
                            if val_text is None:
                                val: Any = None
                            else:
                                try:
                                    num = (
                                        float(val_text)
                                        if ("." in val_text or "E" in val_text or "e" in val_text)
                                        else int(val_text)
                                    )
                                except ValueError as exc:
                                    raise UnsupportedWorkbook(
                                        f"Invalid numeric cell value: {val_text!r}"
                                    ) from exc
                                if has_dates:
                                    style_str = cell_el.get("s")
                                    style_id = int(style_str) if style_str else 0
                                    if style_id in date_formats:
                                        is_td = style_id in timedelta_formats
                                        ckey = (num, is_td)
                                        cached = date_cache.get(ckey)
                                        if cached is not None:
                                            val = cached
                                        else:
                                            try:
                                                val = _from_excel(num, epoch, timedelta=is_td)
                                            except (OverflowError, ValueError):
                                                val = "#VALUE!"
                                            if len(date_cache) < 4096:
                                                date_cache[ckey] = val
                                    else:
                                        val = num
                                else:
                                    val = num
                        elif data_type == "s":
                            n_ch = len(cell_el)
                            if n_ch == 1 and cell_el[0].tag == tag_v:
                                val_text = cell_el[0].text or None
                            elif n_ch:
                                val_text = None
                                for child in cell_el:
                                    if child.tag == tag_v:
                                        val_text = child.text or None
                                        break
                            else:
                                val_text = None
                            if val_text is None:
                                val = None
                            else:
                                if shared_strings is None:
                                    raise UnsupportedWorkbook(
                                        "Shared string cell found but sharedStrings.xml missing"
                                    )
                                idx = int(val_text)
                                if idx < 0 or idx >= n_shared:
                                    raise UnsupportedWorkbook(
                                        f"Shared string index out of range: {idx}"
                                    )
                                val = shared_strings[idx]
                        elif data_type == "inlineStr":
                            val = None
                            for child in cell_el:
                                if child.tag == tag_is:
                                    val = _extract_rich_or_plain_text(child)
                                    break
                        elif data_type == "b":
                            n_ch = len(cell_el)
                            if n_ch == 1 and cell_el[0].tag == tag_v:
                                val_text = cell_el[0].text or None
                            elif n_ch:
                                val_text = None
                                for child in cell_el:
                                    if child.tag == tag_v:
                                        val_text = child.text or None
                                        break
                            else:
                                val_text = None
                            val = bool(int(val_text)) if val_text is not None else None
                        elif data_type in {"str", "e"}:
                            n_ch = len(cell_el)
                            if n_ch == 1 and cell_el[0].tag == tag_v:
                                val = cell_el[0].text or None
                            elif n_ch:
                                val = None
                                for child in cell_el:
                                    if child.tag == tag_v:
                                        val = child.text or None
                                        break
                            else:
                                val = None
                        elif data_type == "d":
                            n_ch = len(cell_el)
                            if n_ch == 1 and cell_el[0].tag == tag_v:
                                val_text = cell_el[0].text or None
                            elif n_ch:
                                val_text = None
                                for child in cell_el:
                                    if child.tag == tag_v:
                                        val_text = child.text or None
                                        break
                            else:
                                val_text = None
                            val = _from_iso8601(val_text) if val_text is not None else None
                        else:
                            if data_type not in supported_types:
                                raise UnsupportedWorkbook(f"Unsupported cell type: {data_type!r}")
                            val = None

                        row_buf[col_idx - start_col] = val
                    yield tuple(row_buf)
                else:
                    cells: list[tuple[int, Any]] = []
                    last_col = 0
                    for cell_el in elem:
                        if cell_el.tag != tag_c:
                            continue
                        coord = cell_el.get("r")
                        if coord:
                            col_idx = _col_index(coord)
                            col_counter = col_idx
                        else:
                            col_counter += 1
                            col_idx = col_counter
                        last_col = col_idx
                        if col_idx >= start_col:
                            cells.append((col_idx, self._parse_cell_value(cell_el)))
                        else:
                            _ = self._parse_cell_value(cell_el)
                    if not last_col:
                        yield ()
                    else:
                        width = last_col + 1 - start_col
                        if width <= 0:
                            yield ()
                        else:
                            row_buf = [None] * width
                            for col_idx, val in cells:
                                row_buf[col_idx - start_col] = val
                            yield tuple(row_buf)
                counter += 1
