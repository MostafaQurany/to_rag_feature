"""Data Quality Report generator for Step 5 (Validate) and Step 6 (Preview)."""

from typing import Any
from pydantic import BaseModel, Field

from src.validation.deterministic import ValidationErrorDetail, ValidationResult


class DataQualityReport(BaseModel):
    total_records: int
    valid_records: int
    needs_review_records: int
    rejected_records: int
    quality_score_percent: float
    is_approvable: bool
    summary_errors: list[ValidationErrorDetail] = Field(default_factory=list)


def generate_quality_report(results: list[ValidationResult]) -> DataQualityReport:
    """Generate overall summary report from individual row validation results."""
    total = len(results)
    if total == 0:
        return DataQualityReport(
            total_records=0,
            valid_records=0,
            needs_review_records=0,
            rejected_records=0,
            quality_score_percent=100.0,
            is_approvable=True,
        )

    valid_count = sum(1 for r in results if r.is_valid and not r.errors)
    review_count = sum(
        1 for r in results if any(e.severity == "WARNING" for e in r.errors) and not any(e.severity == "CRITICAL" for e in r.errors)
    )
    rejected_count = sum(1 for r in results if any(e.severity == "CRITICAL" for e in r.errors))

    all_errors: list[ValidationErrorDetail] = []
    for r in results:
        all_errors.extend(r.errors)

    quality_score = (valid_count / total) * 100.0

    return DataQualityReport(
        total_records=total,
        valid_records=valid_count,
        needs_review_records=review_count,
        rejected_records=rejected_count,
        quality_score_percent=round(quality_score, 2),
        is_approvable=(rejected_count == 0),
        summary_errors=all_errors[:50],  # Top 50 errors for display
    )
