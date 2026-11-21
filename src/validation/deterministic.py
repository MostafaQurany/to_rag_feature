"""Tier 1 Deterministic Validation Engine using exact Decimal arithmetic and business rules."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from pydantic import BaseModel, Field

from src.schemas.registry import SchemaFieldDTO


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


class DeterministicValidator:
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
            val = raw_row.get(sf.field_name)

            # 1. Mandatory check
            if sf.is_required and (val is None or str(val).strip() == ""):
                errors.append(
                    ValidationErrorDetail(
                        row_index=row_idx,
                        field_name=sf.field_name,
                        rejected_value=val,
                        error_type="MISSING_REQUIRED",
                        message=f"Mandatory field '{sf.field_name}' is missing.",
                        severity="CRITICAL",
                    )
                )
                normalized[sf.field_name] = None
                continue

            if val is None or str(val).strip() == "":
                normalized[sf.field_name] = None
                continue

            # 2. Type validation & normalization
            if sf.data_type == "NUMERIC":
                try:
                    # Strip commas and currency symbols
                    clean_str = re.sub(r"[^\d.\-]", "", str(val))
                    dec_val = Decimal(clean_str)

                    # Validate precision & scale if specified
                    if sf.scale is not None:
                        dec_val = dec_val.quantize(Decimal(10) ** -sf.scale)

                    normalized[sf.field_name] = dec_val

                    # Range checks (e.g. monetary amounts must not be negative)
                    if dec_val < 0:
                        errors.append(
                            ValidationErrorDetail(
                                row_index=row_idx,
                                field_name=sf.field_name,
                                rejected_value=val,
                                error_type="OUT_OF_RANGE",
                                message=f"Field '{sf.field_name}' must not be negative.",
                                severity="CRITICAL",
                            )
                        )
                except (InvalidOperation, ValueError):
                    errors.append(
                        ValidationErrorDetail(
                            row_index=row_idx,
                            field_name=sf.field_name,
                            rejected_value=val,
                            error_type="INVALID_TYPE",
                            message=f"Invalid numeric value '{val}'.",
                            severity="CRITICAL",
                        )
                    )
                    normalized[sf.field_name] = None

            elif sf.data_type == "DATE":
                parsed_date = None
                date_str = str(val).strip()
                for fmt in ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d"]:
                    try:
                        parsed_date = datetime.strptime(date_str, fmt).date()
                        break
                    except ValueError:
                        continue

                if parsed_date:
                    normalized[sf.field_name] = parsed_date.isoformat()
                else:
                    errors.append(
                        ValidationErrorDetail(
                            row_index=row_idx,
                            field_name=sf.field_name,
                            rejected_value=val,
                            error_type="INVALID_FORMAT",
                            message=f"Could not parse date '{val}' into YYYY-MM-DD format.",
                            severity="CRITICAL",
                        )
                    )
                    normalized[sf.field_name] = None

            elif sf.data_type == "INTEGER":
                try:
                    normalized[sf.field_name] = int(str(val).split(".")[0])
                except ValueError:
                    errors.append(
                        ValidationErrorDetail(
                            row_index=row_idx,
                            field_name=sf.field_name,
                            rejected_value=val,
                            error_type="INVALID_TYPE",
                            message=f"Invalid integer value '{val}'.",
                            severity="CRITICAL",
                        )
                    )
                    normalized[sf.field_name] = None

            else:  # STRING
                str_val = str(val).strip()
                normalized[sf.field_name] = str_val
                if sf.validation_regex:
                    if not re.match(sf.validation_regex, str_val):
                        errors.append(
                            ValidationErrorDetail(
                                row_index=row_idx,
                                field_name=sf.field_name,
                                rejected_value=val,
                                error_type="INVALID_FORMAT",
                                message=f"Value '{val}' violates pattern {sf.validation_regex}.",
                                severity="WARNING",
                            )
                        )

        has_critical = any(e.severity == "CRITICAL" for e in errors)
        return ValidationResult(
            is_valid=(not has_critical),
            normalized_row=normalized,
            errors=errors,
        )


deterministic_validator = DeterministicValidator()
