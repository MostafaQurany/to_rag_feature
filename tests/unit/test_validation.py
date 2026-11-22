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


def _sf(**kw):
    return SchemaFieldDTO(field_name="f", **kw)


def test_numeric_rejects_excess_scale_instead_of_rounding():
    v = DeterministicValidator()
    norm, errs = v.validate_field(1, _sf(data_type="NUMERIC", precision=18, scale=2), "10.005")
    assert norm is None and errs[0].error_type == "INVALID_FORMAT"


def test_numeric_enforces_precision():
    v = DeterministicValidator()
    _, errs = v.validate_field(1, _sf(data_type="NUMERIC", precision=6, scale=4), "123.5")
    assert errs and errs[0].error_type == "OUT_OF_RANGE"
    norm, errs = v.validate_field(1, _sf(data_type="NUMERIC", precision=6, scale=4), "14.5")
    assert not errs and norm == Decimal("14.5000")


@pytest.mark.parametrize("bad", ["1e5", "1,5", "1.2.3", "--5", True, float("nan"), "12abc"])
def test_numeric_rejects_ambiguous_input(bad):
    norm, errs = DeterministicValidator().validate_field(1, _sf(data_type="NUMERIC"), bad)
    assert norm is None and errs


def test_numeric_accepts_thousands_and_arabic_digits():
    v = DeterministicValidator()
    assert v.validate_field(1, _sf(data_type="NUMERIC"), "1,234.50")[0] == Decimal("1234.50")
    assert v.validate_field(1, _sf(data_type="NUMERIC"), "١٢٣٫٥")[0] == Decimal("123.5")


def test_integer_rejects_fraction_and_boolean_branch():
    v = DeterministicValidator()
    assert v.validate_field(1, _sf(data_type="INTEGER"), "3.7")[0] is None
    assert v.validate_field(1, _sf(data_type="INTEGER"), "3.0")[0] == 3
    assert v.validate_field(1, _sf(data_type="BOOLEAN"), "نعم")[0] is True
    assert v.validate_field(1, _sf(data_type="BOOLEAN"), "maybe")[0] is None


def test_ambiguous_date_is_warning_not_silent():
    norm, errs = DeterministicValidator().validate_field(1, _sf(data_type="DATE"), "03/04/2026")
    assert norm == "2026-04-03" and errs[0].severity == "WARNING"
    norm, errs = DeterministicValidator().validate_field(1, _sf(data_type="DATE"), "25/04/2026")
    assert norm == "2026-04-25" and not errs


def test_min_value_rejects_negative_tenor_and_boundary_is_inclusive():
    v = DeterministicValidator()
    sf = _sf(data_type="INTEGER", min_value=Decimal(1))
    assert v.validate_field(1, sf, "-3")[0] is None
    assert v.validate_field(1, sf, "0")[0] is None
    assert v.validate_field(1, sf, "1")[0] == 1


def test_min_value_message_is_human_readable():
    v = DeterministicValidator()
    sf = _sf(data_type="NUMERIC", min_value=Decimal("0.0000000000"))
    _, errs = v.validate_field(1, sf, "-200.00")
    assert errs[0].message.endswith("must be at least 0.")
    sf2 = _sf(data_type="INTEGER", min_value=Decimal("1.5000000000"))
    assert "at least 1.5." in v.validate_field(1, sf2, "1")[1][0].message
