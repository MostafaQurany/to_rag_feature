"""Deterministic field-name and data-type inference for columns that have no schema field yet.

Used when a spreadsheet brings columns the schema does not know: the system proposes a safe field name
and a type from the sample values, instead of making the user define each field by hand. Nothing here
guesses a business meaning; it only picks the narrowest storage type the sample values prove.
"""

import re
import unicodedata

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


TYPE_SHARE_MIN = 0.95  # a type is proposed when the validator accepts this share of the sampled values
_ISO_DATE_SHAPE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}$")
_DAY_FIRST_DATE_SHAPE = re.compile(r"^\d{1,2}([/.\-])\d{1,2}\1\d{4}$")


def infer_type_report(values: list[str]) -> tuple[str, int | None, int | None, str | None]:
    """(data_type, precision, scale, note) decided by the same validator that will check the rows.

    The sample should be spread over the file (start, middle, end), not its first rows. A type is chosen
    when the validator accepts at least 95% of the non-empty sampled values, except date-shaped invalid
    values count toward the date candidate when valid dates reach 60%; only those rows are flagged. A
    column with leading-zero codes ("007") stays text so the zeros are never lost.
    """
    from src.schemas.registry import SchemaFieldDTO  # local: registry imports the storage layer
    from src.validation.deterministic import deterministic_validator

    vals = [str(v).strip() for v in values if v is not None and str(v).strip() != ""]
    if not vals:
        return "STRING", None, None, None
    leading_zero = sum(1 for v in vals if len(v.lstrip("+-")) > 1 and v.lstrip("+-")[0] == "0" and v.isdigit())
    if leading_zero:
        return "STRING", None, None, f"{leading_zero} value(s) start with 0 (codes): kept as text"

    def accepted(data_type: str, precision: int | None = None, scale: int | None = None) -> int:
        field = SchemaFieldDTO(field_name="x", data_type=data_type, precision=precision, scale=scale)
        ok = 0
        for v in vals:
            _, errors = deterministic_validator.validate_field(0, field, v)
            ok += not any(e.severity == "CRITICAL" for e in errors)
        return ok

    n = len(vals)
    bool_words = {v.lower() for v in vals} - {"0", "1"}
    candidates: list[tuple[str, int | None, int | None]] = []
    if bool_words and all(v.lower() in _BOOL for v in vals):
        candidates.append(("BOOLEAN", None, None))
    candidates += [("DATE", None, None), ("INTEGER", None, None), ("NUMERIC", 18, 4)]
    counts = [(c, accepted(*c)) for c in candidates]
    date_field = SchemaFieldDTO(field_name="x", data_type="DATE")
    valid_dates = 0
    impossible_dates = 0
    for value in vals:
        _, errors = deterministic_validator.validate_field(0, date_field, value)
        if not any(e.severity == "CRITICAL" for e in errors):
            valid_dates += 1
        elif _ISO_DATE_SHAPE.fullmatch(value) or _DAY_FIRST_DATE_SHAPE.fullmatch(value):
            impossible_dates += 1
    if valid_dates / n >= 0.6 and (valid_dates + impossible_dates) / n >= TYPE_SHARE_MIN:
        note = None if impossible_dates == 0 else (
            f"{impossible_dates} of {n} sampled values are not valid date: those rows will be flagged"
        )
        return "DATE", None, None, note
    top = max(ok for _, ok in counts)
    # the narrowest type that accepts as many values as any other (1, 2, 300.5 -> numeric, not integer)
    (data_type, precision, scale), ok = next((c, ok) for c, ok in counts if ok == top)
    if ok / n >= TYPE_SHARE_MIN:
        note = None if ok == n else f"{n - ok} of {n} sampled values are not valid {data_type.lower()}: those rows will be flagged"
        return data_type, precision, scale, note
    if ok / n >= 0.6:
        return "STRING", None, None, f"mixed values ({ok} of {n} look like {data_type.lower()}): kept as text"
    return "STRING", None, None, None


def infer_type(values: list[str]) -> tuple[str, int | None, int | None]:
    """(data_type, precision, scale) proven by the sample; STRING when nothing narrower is certain."""
    data_type, precision, scale, _ = infer_type_report(values)
    return data_type, precision, scale
