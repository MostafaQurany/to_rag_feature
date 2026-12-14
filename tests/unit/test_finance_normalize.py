"""Finance normalisers: national ID, mobile, statuses. Unknown values are reported, never guessed."""

from src.finance.normalize import canonical_value, check, national_id_facts
from src.schemas.registry import SchemaFieldDTO
from src.validation.deterministic import deterministic_validator


def test_national_id_structure() -> None:
    assert check("eg_national_id", "29001011234567").value == "29001011234567"
    assert check("eg_national_id", "٢٩٠٠١٠١١٢٣٤٥٦٧").value == "29001011234567"  # Arabic digits
    assert check("eg_national_id", "2900101 123 4567").value == "29001011234567"
    assert "14 digits" in (check("eg_national_id", "2900101123456").problem or "")
    assert "birth date" in (check("eg_national_id", "29013011234567").problem or "")  # month 13
    assert "governorate" in (check("eg_national_id", "29001019934567").problem or "")
    assert "first digit" in (check("eg_national_id", "19001011234567").problem or "")
    facts = national_id_facts("29001011234567")
    assert facts == {"birth_date": "1990-01-01", "governorate": "Dakahlia", "sex": "female"}  # 13th digit 6: even


def test_mobile_forms() -> None:
    for raw in ("01001234567", "+20 100 123 4567", "00201001234567", "1001234567", "٠١٠٠١٢٣٤٥٦٧"):
        assert check("eg_mobile", raw).value == "01001234567", raw
    bad = check("eg_mobile", "0222345678")
    assert bad.problem and bad.severity == "WARNING"


def test_statuses_map_to_one_canonical_value() -> None:
    for raw in ("مرتد", "المرتد", "راجع", "Returned", "BOUNCED"):
        assert check("cheque_status", raw).value == "bounced", raw
    assert check("cheque_status", "تحت التحصيل").value == "in_collection"
    assert check("payment_method", "فودافون كاش").value == "wallet"
    assert check("contract_status", "متعثر").value == "defaulted"
    assert check("currency", "ج.م").value == "EGP"
    unknown = check("cheque_status", "حاجة غريبة")
    assert unknown.problem and unknown.error_type == "UNKNOWN_VALUE" and unknown.severity == "CRITICAL"


def test_canonical_value_accepts_arabic_question_inflections_without_guessing() -> None:
    assert canonical_value("contract_status", "المتأخرة") == "overdue"
    assert canonical_value("contract_status", "متأخرين") == "overdue"
    assert canonical_value("contract_status", "قريب") is None


def test_loose_key_and_masking() -> None:
    from src.finance.normalize import build_loose_index, loose_key
    from src.finance.portfolio import mask

    assert {loose_key(v) for v in ("CUST-001", "cust 001", "CUST_1", "‏CUST001")} == {"CUST1"}
    index = build_loose_index({"CUST-001", "CUST-010"})
    assert index[loose_key("cust001")] == ["CUST-001"] and loose_key("CUST-10") != loose_key("CUST-1")
    assert mask("29001011234567") == "••••••••••4567" and mask(None) is None


def test_validator_uses_semantic_type() -> None:
    status = SchemaFieldDTO(field_name="status", data_type="STRING", semantic_type="cheque_status")
    assert deterministic_validator.validate_field(1, status, "محصل") == ("cleared", [])
    value, errors = deterministic_validator.validate_field(1, status, "؟؟")
    assert value is None and errors[0].error_type == "UNKNOWN_VALUE"
    mobile = SchemaFieldDTO(field_name="mobile", data_type="STRING", semantic_type="eg_mobile")
    value, errors = deterministic_validator.validate_field(1, mobile, "02 2234 5678")
    assert value == "02 2234 5678" and [e.severity for e in errors] == ["WARNING"]
