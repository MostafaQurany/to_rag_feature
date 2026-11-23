"""Rules proposed from company documents are kept only when the quoted text proves them."""

import asyncio
import json
from decimal import Decimal

from src.core.llm_provider import MockLLMProvider
from src.schemas.policy_rules import PolicyChunk, PolicyField, extract_policy_rules
from src.schemas.registry import SchemaFieldDTO
from src.validation.deterministic import deterministic_validator

TEXT = (
    "Financing policy. The maximum financing tenor is 60 months. "
    "The minimum finance amount is EGP 5,000. Account status must be one of Active, Closed or Defaulted."
)
CHUNKS = [PolicyChunk(file_name="policy.docx", page_no=2, text=TEXT)]
FIELDS = [
    PolicyField("duration_months", "INTEGER"),
    PolicyField("finance_amount", "NUMERIC"),
    PolicyField("status", "STRING"),
    PolicyField("notes", "STRING"),
]


def _run(rules: list[dict], fields: list[PolicyField] = FIELDS) -> list:
    llm = MockLLMProvider(json.dumps({"rules": rules}))
    return asyncio.run(extract_policy_rules(llm, fields, CHUNKS))


def _rule(field: str, rule: str, value: str, quote: str, source: int = 1) -> dict:
    return {"field_name": field, "rule": rule, "value": value, "source": source, "quote": quote}


def test_rules_stated_in_the_document_are_kept_with_their_source():
    found = _run(
        [
            _rule("duration_months", "max_value", "60", "The maximum financing tenor is 60 months."),
            _rule("finance_amount", "min_value", "5000", "The minimum finance amount is EGP 5,000."),
            _rule(
                "status",
                "allowed_values",
                "Active|Closed|Defaulted",
                "Account status must be one of Active, Closed or Defaulted.",
            ),
        ]
    )
    by = {(r.field_name, r.rule): r for r in found}
    assert by[("duration_months", "max_value")].value == "60"
    assert by[("finance_amount", "min_value")].value == "5000"
    assert by[("status", "allowed_values")].value == ["Active", "Closed", "Defaulted"]
    assert by[("duration_months", "max_value")].file_name == "policy.docx"
    assert by[("duration_months", "max_value")].page_no == 2


def test_invented_or_unsupported_proposals_are_dropped():
    found = _run(
        [
            # quote is not in the document
            _rule("duration_months", "max_value", "120", "The maximum financing tenor is 120 months."),
            # number is not inside the (real) quote
            _rule("duration_months", "max_value", "48", "The maximum financing tenor is 60 months."),
            # excerpt number does not exist
            _rule("finance_amount", "min_value", "5000", "The minimum finance amount is EGP 5,000.", source=9),
            # numeric rule on a text field / list rule on a number field
            _rule("notes", "max_value", "60", "The maximum financing tenor is 60 months."),
            _rule("finance_amount", "allowed_values", "5000|6000", "The minimum finance amount is EGP 5,000."),
            # a list needs at least two values that all appear in the quote
            _rule("status", "allowed_values", "Active|Pending", "Account status must be one of Active, Closed or Defaulted."),
            # not a real field
            _rule("ghost", "min_value", "1", "The minimum finance amount is EGP 5,000."),
        ]
    )
    assert found == []


def test_existing_rules_are_not_overridden_and_garbage_output_is_ignored():
    fields = [PolicyField("duration_months", "INTEGER", max_value="36")]
    assert _run([_rule("duration_months", "max_value", "60", "The maximum financing tenor is 60 months.")], fields) == []
    assert asyncio.run(extract_policy_rules(MockLLMProvider("not json"), FIELDS, CHUNKS)) == []
    assert asyncio.run(extract_policy_rules(MockLLMProvider("{}"), FIELDS, [])) == []


def test_validator_enforces_max_value_and_allowed_values():
    tenor = SchemaFieldDTO(field_name="duration_months", data_type="INTEGER", max_value=Decimal("60"))
    amount = SchemaFieldDTO(field_name="finance_amount", data_type="NUMERIC", max_value=Decimal("1000000"))
    status = SchemaFieldDTO(field_name="status", data_type="STRING", allowed_values=["Active", "Closed"])
    ok = deterministic_validator.validate_row(1, {"duration_months": "48", "finance_amount": "500", "status": "active"}, [tenor, amount, status])
    assert ok.is_valid and ok.errors == []
    bad = deterministic_validator.validate_row(
        2, {"duration_months": "72", "finance_amount": "2000000", "status": "Frozen"}, [tenor, amount, status]
    )
    text = " ".join(e.message for e in bad.errors)
    assert "must be at most 60" in text
    assert "must be at most 1000000" in text
    assert "not allowed; expected one of: Active, Closed" in text


def test_the_quote_decides_whether_a_limit_is_a_floor_or_a_ceiling():
    # the model called a ceiling a floor (seen with the real model): the quote's own words win
    wrong = _run([_rule("duration_months", "min_value", "60", "The maximum financing tenor is 60 months.")])
    assert [(r.rule, r.value) for r in wrong] == [("max_value", "60")]
    right = _run([_rule("finance_amount", "max_value", "5000", "The minimum finance amount is EGP 5,000.")])
    assert [(r.rule, r.value) for r in right] == [("min_value", "5000")]
    # a quote with no bound word (or both) proves no direction -> dropped
    chunks = [PolicyChunk("p.docx", 1, "Tenor 60 months is typical. Between 12 and 60 months, minimum 12, maximum 60.")]
    llm = MockLLMProvider(json.dumps({"rules": [_rule("duration_months", "max_value", "60", "Tenor 60 months is typical.")]}))
    assert asyncio.run(extract_policy_rules(llm, FIELDS, chunks)) == []
    both = MockLLMProvider(json.dumps({"rules": [_rule("duration_months", "max_value", "60", "minimum 12, maximum 60.")]}))
    assert asyncio.run(extract_policy_rules(both, FIELDS, chunks)) == []
    # Arabic wording
    ar = [PolicyChunk("p.docx", 1, "الحد الأقصى لمدة التمويل هو 60 شهراً.")]
    arabic = MockLLMProvider(json.dumps({"rules": [_rule("duration_months", "min_value", "60", "الحد الأقصى لمدة التمويل هو 60 شهراً.")]}))
    assert [(r.rule, r.value) for r in asyncio.run(extract_policy_rules(arabic, FIELDS, ar))] == [("max_value", "60")]


def test_summary_questions_are_recognised_and_long_text_is_sampled_end_to_end():
    from src.knowledge.summarize import _evenly, looks_like_summary

    for q in (
        "انا رفعتلك فيلات كتير عايز ملخصهم و محتوي كل واحد فيهم",
        "لخص لي المستندات",
        "Summarize each file",
        "give me an overview of every document",
    ):
        assert looks_like_summary(q), q
    for q in ("ما نسبة الفائدة في عقد ليلى؟", "What is the document issuance fee?", "how many records are there"):
        assert not looks_like_summary(q), q

    text = "".join(f"[{i:04d}]" for i in range(3000))  # 18,000 chars
    cut = _evenly(text, 7000)
    assert len(cut) <= 7100
    assert cut.startswith("[0000]") and "[2999]" in text and cut.count("...") == 4
    assert _evenly("short", 7000) == "short"
