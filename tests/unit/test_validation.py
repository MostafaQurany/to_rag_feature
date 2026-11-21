"""Unit tests for Phase 5: Deterministic Validation, Quality Reports & Deduplication."""

from decimal import Decimal

import pytest

from src.schemas.registry import SchemaFieldDTO
from src.validation.dedup import EntityDeduplicator
from src.validation.deterministic import DeterministicValidator
from src.validation.quality_report import generate_quality_report


@pytest.fixture
def loan_schema_fields():
    return [
        SchemaFieldDTO(field_name="contract_number", data_type="STRING", is_required=True),
        SchemaFieldDTO(field_name="customer_name", data_type="STRING", is_required=True),
        SchemaFieldDTO(field_name="finance_amount", data_type="NUMERIC", precision=18, scale=4, is_required=True),
        SchemaFieldDTO(field_name="start_date", data_type="DATE", is_required=True),
        SchemaFieldDTO(field_name="phone", data_type="STRING", validation_regex=r"^\+?[0-9]{8,15}$"),
    ]


def test_validation_valid_row(loan_schema_fields):
    validator = DeterministicValidator()
    raw = {
        "contract_number": "LN-2026-001",
        "customer_name": "أحمد محمد",
        "finance_amount": "100,000.50",
        "start_date": "2026-01-15",
        "phone": "+201012345678",
    }
    res = validator.validate_row(1, raw, loan_schema_fields)
    assert res.is_valid is True
    assert len(res.errors) == 0
    assert res.normalized_row["finance_amount"] == Decimal("100000.5000")
    assert res.normalized_row["start_date"] == "2026-01-15"


def test_validation_negative_amount_and_missing_required(loan_schema_fields):
    validator = DeterministicValidator()
    raw = {
        "contract_number": None,  # Missing mandatory
        "customer_name": "محمود علي",
        "finance_amount": "-5000.00",  # Negative
        "start_date": "invalid-date-string",  # Invalid date
    }
    res = validator.validate_row(2, raw, loan_schema_fields)
    assert res.is_valid is False
    assert len(res.errors) == 3

    error_types = {e.error_type for e in res.errors}
    assert "MISSING_REQUIRED" in error_types
    assert "OUT_OF_RANGE" in error_types
    assert "INVALID_FORMAT" in error_types


def test_quality_report_calculation(loan_schema_fields):
    validator = DeterministicValidator()
    rows = [
        {"contract_number": "LN-001", "customer_name": "A", "finance_amount": "1000", "start_date": "2026-01-01"},
        {"contract_number": "LN-002", "customer_name": "B", "finance_amount": "2000", "start_date": "2026-01-02"},
        {"contract_number": None, "customer_name": "C", "finance_amount": "-500", "start_date": "bad"},
    ]
    results = [validator.validate_row(i, r, loan_schema_fields) for i, r in enumerate(rows, start=1)]
    report = generate_quality_report(results)

    assert report.total_records == 3
    assert report.valid_records == 2
    assert report.rejected_records == 1
    assert report.quality_score_percent == pytest.approx(66.67, 0.01)
    assert report.is_approvable is False


def test_entity_deduplication_and_diff():
    dedup = EntityDeduplicator()
    key_fields = ["contract_number"]

    existing = {
        dedup.compute_composite_key({"contract_number": "LN-001"}, key_fields): {
            "contract_number": "LN-001",
            "customer_name": "Old Name",
            "finance_amount": "1000",
        }
    }

    incoming = [
        {"contract_number": "LN-001", "customer_name": "Updated Name", "finance_amount": "1000"},  # UPDATE
        {"contract_number": "LN-002", "customer_name": "Brand New", "finance_amount": "5000"},     # NEW
    ]

    diffs = dedup.reconcile_batch(incoming, key_fields, existing)
    assert len(diffs) == 2

    # Record 1: UPDATE
    assert diffs[0].action == "UPDATE"
    assert "customer_name" in diffs[0].changed_fields
    assert diffs[0].changed_fields["customer_name"]["old"] == "Old Name"
    assert diffs[0].changed_fields["customer_name"]["new"] == "Updated Name"

    # Record 2: NEW
    assert diffs[1].action == "NEW"
