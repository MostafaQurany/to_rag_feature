"""Tier 1 Deterministic Validation Engine using exact Decimal arithmetic and business rules.

No value is ever guessed or silently altered: anything that cannot be parsed or does not fit
the configured precision/scale is reported as an error and left for a human to correct.
"""

import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field

from src.finance.normalize import check as finance_check
from src.schemas.registry import SchemaFieldDTO

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
_PLAIN_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")
_THOUSANDS_NUMBER = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_CURRENCY_SYMBOLS = "$€£¥"

_TRUE_VALUES = {"true", "yes", "y", "1", "نعم"}
_FALSE_VALUES = {"false", "no", "n", "0", "لا"}

_DAY_FIRST_FORMATS = ["%d/%m/%Y"]
_MONTH_FIRST_FORMATS = ["%m/%d/%Y"]
_ISO_FORMATS = ["%Y-%m-%d", "%Y/%m/%d"]


class ValidationErrorDetail(BaseModel):
    row_index: int
    field_name: str
    rejected_value: Any
    error_type: str  # MISSING_REQUIRED, INVALID_TYPE, OUT_OF_RANGE, INVALID_FORMAT, ARITHMETIC_MISMATCH
    message: str
    severity: str = "CRITICAL"  # CRITICAL (blocks commit) or WARNING (reviewable)


class ValidationResult(BaseModel):
    is_valid: bool
    normalized_row: dict[str, Any]
    errors: list[ValidationErrorDetail] = Field(default_factory=list)


def json_safe(value: Any) -> Any:
    """Convert validator output into JSON/JSONB-safe values (Decimal -> exact string)."""
    kind = type(value)
    if kind is str or kind is int or kind is bool or kind is float or value is None:
        return value  # the common case, answered without the isinstance chain (runs per cell at 1M rows)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [json_safe(v) for v in value]
    return value


def status_from_errors(errors: list[dict[str, Any]]) -> str:
    """Staging record status from serialized validation errors."""
    if any(e.get("severity") == "CRITICAL" for e in errors):
        return "CRITICAL_ERROR"
    if errors:
        return "WARNING"
    return "VALID"


def _plain_decimal(value: Decimal) -> str:
    """Readable number: 0E-10 -> 0, 1.5000000000 -> 1.5."""
    return format(value.normalize(), "f")


def _is_blank(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip() == "")


def parse_decimal(val: Any) -> Decimal:
    """Strictly parse a number. Raises InvalidOperation / ValueError when not a clean number."""
    if isinstance(val, bool):
        raise ValueError("boolean is not a number")
    if isinstance(val, Decimal):
        dec = val
    elif isinstance(val, int):
        dec = Decimal(val)
    elif isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError("non-finite number")
        dec = Decimal(str(val))
    else:
        text = str(val).strip().translate(_ARABIC_DIGITS)
        text = text.strip(_CURRENCY_SYMBOLS + " ")
        if _THOUSANDS_NUMBER.match(text):
            text = text.replace(",", "")
        elif not _PLAIN_NUMBER.match(text):
            raise ValueError(f"'{val}' is not a plain number")
        dec = Decimal(text)
    if not dec.is_finite():
        raise ValueError("non-finite number")
    return dec


class DeterministicValidator:
    def _error(
        self,
        row_idx: int,
        sf: SchemaFieldDTO,
        val: Any,
        error_type: str,
        message: str,
        severity: str = "CRITICAL",
    ) -> ValidationErrorDetail:
        return ValidationErrorDetail(
            row_index=row_idx,
            field_name=sf.field_name,
            rejected_value=json_safe(val),
            error_type=error_type,
            message=message,
            severity=severity,
        )

    def validate_field(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        """Validate and normalize one field. Returns (normalized_value, errors)."""
        errors: list[ValidationErrorDetail] = []

        if _is_blank(val):
            if sf.is_required:
                errors.append(
                    self._error(
                        row_idx, sf, val, "MISSING_REQUIRED",
                        f"Mandatory field '{sf.field_name}' is missing.",
                    )
                )
            return None, errors

        if sf.semantic_type:
            checked = finance_check(sf.semantic_type, val)
            if checked is not None:
                if checked.problem is None:
                    val = checked.value  # the stored form (01XXXXXXXXX, canonical status ...)
                elif checked.severity == "CRITICAL":
                    return None, [self._error(row_idx, sf, val, checked.error_type, checked.problem)]
                else:
                    stored, more = self._validate_string(row_idx, sf, checked.value) if sf.data_type == "STRING" else (checked.value, [])
                    return stored, [
                        self._error(row_idx, sf, val, checked.error_type, checked.problem, severity="WARNING"),
                        *more,
                    ]

        if sf.data_type == "NUMERIC":
            return self._validate_numeric(row_idx, sf, val)
        if sf.data_type == "INTEGER":
            return self._validate_integer(row_idx, sf, val)
        if sf.data_type == "BOOLEAN":
            return self._validate_boolean(row_idx, sf, val)
        if sf.data_type == "DATE":
            return self._validate_date(row_idx, sf, val)
        return self._validate_string(row_idx, sf, val)

    def _validate_numeric(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        try:
            dec = parse_decimal(val)
        except (InvalidOperation, ValueError):
            return None, [
                self._error(row_idx, sf, val, "INVALID_TYPE", f"Invalid numeric value '{val}'.")
            ]

        if sf.scale is not None:
            quantum = Decimal(1).scaleb(-sf.scale)
            try:
                quantized = dec.quantize(quantum)
            except InvalidOperation:
                return None, [
                    self._error(row_idx, sf, val, "OUT_OF_RANGE", f"Value '{val}' is too large.")
                ]
            if quantized != dec:
                return None, [
                    self._error(
                        row_idx, sf, val, "INVALID_FORMAT",
                        f"Value '{val}' has more than {sf.scale} decimal places "
                        "(not rounded automatically).",
                    )
                ]
            dec = quantized

        if sf.precision is not None:
            exponent = dec.as_tuple().exponent
            scale = sf.scale if sf.scale is not None else max(0, -exponent if isinstance(exponent, int) else 0)
            int_digits = len(str(int(abs(dec))))
            if int_digits > sf.precision - scale:
                return None, [
                    self._error(
                        row_idx, sf, val, "OUT_OF_RANGE",
                        f"Value '{val}' exceeds precision {sf.precision} (scale {scale}).",
                    )
                ]

        errors: list[ValidationErrorDetail] = []
        if sf.min_value is not None and dec < sf.min_value:
            errors.append(
                self._error(
                    row_idx, sf, val, "OUT_OF_RANGE",
                    f"Field '{sf.field_name}' must be at least {_plain_decimal(sf.min_value)}.",
                )
            )
        elif dec < 0:
            errors.append(
                self._error(
                    row_idx, sf, val, "OUT_OF_RANGE", f"Field '{sf.field_name}' must not be negative."
                )
            )
        if sf.max_value is not None and dec > sf.max_value:
            errors.append(
                self._error(
                    row_idx, sf, val, "OUT_OF_RANGE",
                    f"Field '{sf.field_name}' must be at most {_plain_decimal(sf.max_value)}.",
                )
            )
        return dec, errors

    def _validate_integer(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        try:
            dec = parse_decimal(val)
            if dec != dec.to_integral_value():
                raise ValueError("not an integer")
            if sf.min_value is not None and dec < sf.min_value:
                return None, [
                    self._error(
                        row_idx, sf, val, "OUT_OF_RANGE",
                        f"Field '{sf.field_name}' must be at least {_plain_decimal(sf.min_value)}.",
                    )
                ]
            if sf.max_value is not None and dec > sf.max_value:
                return None, [
                    self._error(
                        row_idx, sf, val, "OUT_OF_RANGE",
                        f"Field '{sf.field_name}' must be at most {_plain_decimal(sf.max_value)}.",
                    )
                ]
            return int(dec), []
        except (InvalidOperation, ValueError):
            return None, [
                self._error(row_idx, sf, val, "INVALID_TYPE", f"Invalid integer value '{val}'.")
            ]

    def _validate_boolean(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        if isinstance(val, bool):
            return val, []
        text = str(val).strip().lower()
        if text in _TRUE_VALUES:
            return True, []
        if text in _FALSE_VALUES:
            return False, []
        return None, [
            self._error(row_idx, sf, val, "INVALID_TYPE", f"Invalid boolean value '{val}'.")
        ]

    def _validate_date(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        if isinstance(val, datetime):
            return val.date().isoformat(), []
        if isinstance(val, date):
            return val.isoformat(), []

        text = str(val).strip()

        def _try(formats: list[str]) -> date | None:
            for fmt in formats:
                try:
                    return datetime.strptime(text, fmt).date()
                except ValueError:
                    continue
            return None

        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            try:  # fast path for the usual YYYY-MM-DD; anything else (or 2026-02-31) takes the full path below
                return date.fromisoformat(text).isoformat(), []
            except ValueError:
                pass
        iso = _try(_ISO_FORMATS)
        if iso:
            return iso.isoformat(), []

        day_first = _try(_DAY_FIRST_FORMATS)
        month_first = _try(_MONTH_FIRST_FORMATS)
        if day_first and month_first and day_first != month_first:
            # Genuinely ambiguous (e.g. 03/04/2026): choose day-first but flag for human review.
            return day_first.isoformat(), [
                self._error(
                    row_idx, sf, val, "INVALID_FORMAT",
                    f"Date '{val}' is ambiguous (day-first assumed); please confirm.",
                    severity="WARNING",
                )
            ]
        resolved = day_first or month_first
        if resolved:
            return resolved.isoformat(), []

        # an ISO date-time (an Excel date cell, an export): the date is kept; a real time of day is not
        # silently dropped but flagged so a person sees it
        if len(text) >= 16 and text[4] == "-" and text[7] == "-" and text[10] in "T ":
            try:
                stamp = datetime.fromisoformat(text)
            except ValueError:
                stamp = None
            if stamp is not None:
                if stamp.time() == datetime.min.time():
                    return stamp.date().isoformat(), []
                return stamp.date().isoformat(), [
                    self._error(
                        row_idx, sf, val, "INVALID_FORMAT",
                        f"'{val}' has a time of day; only the date {stamp.date().isoformat()} is stored.",
                        severity="WARNING",
                    )
                ]

        return None, [
            self._error(
                row_idx, sf, val, "INVALID_FORMAT",
                f"Could not parse date '{val}' into YYYY-MM-DD format.",
            )
        ]

    def _validate_string(
        self, row_idx: int, sf: SchemaFieldDTO, val: Any
    ) -> tuple[Any, list[ValidationErrorDetail]]:
        str_val = str(val).strip()
        if sf.validation_regex and not re.match(sf.validation_regex, str_val):
            return str_val, [
                self._error(
                    row_idx, sf, val, "INVALID_FORMAT",
                    f"Value '{val}' violates pattern {sf.validation_regex}.",
                )
            ]
        if sf.allowed_values and str_val.casefold() not in {v.casefold() for v in sf.allowed_values}:
            return str_val, [
                self._error(
                    row_idx, sf, val, "INVALID_FORMAT",
                    f"Value '{val}' is not allowed; expected one of: {', '.join(sf.allowed_values)}.",
                )
            ]
        return str_val, []

    def validate_row(
        self,
        row_idx: int,
        raw_row: dict[str, Any],
        schema_fields: list[SchemaFieldDTO],
    ) -> ValidationResult:
        """Validate a single record against schema rules with exact Decimal math."""
        errors: list[ValidationErrorDetail] = []
        normalized: dict[str, Any] = {}

        for sf in schema_fields:
            norm, field_errors = self.validate_field(row_idx, sf, raw_row.get(sf.field_name))
            normalized[sf.field_name] = norm
            errors.extend(field_errors)

        has_critical = any(e.severity == "CRITICAL" for e in errors)
        return ValidationResult(
            is_valid=(not has_critical),
            normalized_row=normalized,
            errors=errors,
        )


deterministic_validator = DeterministicValidator()
