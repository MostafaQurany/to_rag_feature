"""Deterministic field-name and data-type inference for columns that have no schema field yet.

Used when a spreadsheet brings columns the schema does not know: the system proposes a safe field name
and a type from the sample values, instead of making the user define each field by hand. Nothing here
guesses a business meaning; it only picks the narrowest storage type the sample values prove.
"""

import re
import unicodedata

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")
_INT = re.compile(r"^[+-]?\d{1,15}$")
_DEC = re.compile(r"^[+-]?\d{1,14}\.\d{1,4}$")
_BOOL = {"true", "false", "yes", "no", "نعم", "لا"}


def slug_field_name(header: str, taken: set[str], position: int) -> str:
    """ASCII identifier for a header (^[A-Za-z_][A-Za-z0-9_]*$), unique within `taken`.

    Headers with no ASCII letters (e.g. Arabic only) become `column_<position>`.
    """
    ascii_text = unicodedata.normalize("NFKD", header).encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_").lower()
    if not base or not re.search(r"[a-z]", base):
        base = f"column_{position}"
    if base[0].isdigit():
        base = f"f_{base}"
    base = base[:80]
    name, i = base, 2
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    return name


def infer_type(values: list[str]) -> tuple[str, int | None, int | None]:
    """(data_type, precision, scale) proven by the sample; STRING when nothing narrower is certain."""
    vals = [v.strip() for v in values if v is not None and str(v).strip() != ""]
    if not vals:
        return "STRING", None, None
    if all(v.lower() in _BOOL for v in vals):
        return "BOOLEAN", None, None
    if all(_ISO_DATE.match(v) for v in vals):
        return "DATE", None, None
    leading_zero = any(len(v.lstrip("+-")) > 1 and v.lstrip("+-").startswith("0") and v.isdigit() for v in vals)
    if not leading_zero and all(_INT.match(v) for v in vals):
        return "INTEGER", None, None
    if not leading_zero and all(_INT.match(v) or _DEC.match(v) for v in vals):
        return "NUMERIC", 18, 4
    return "STRING", None, None
