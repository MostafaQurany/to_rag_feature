"""Unit tests for Phase 4: Schema Mapping Engine & Ambiguity Detection."""

import pytest

from src.schemas.mapping_engine import SchemaMappingEngine


@pytest.mark.asyncio
async def test_mapping_arabic_synonyms():
    engine = SchemaMappingEngine()
    source_headers = ["اسم المقترض", "قيمة التمويل", "رقم التليفون", "تاريخ البداية"]
    target_fields = ["customer_name", "finance_amount", "phone", "start_date"]

    res = await engine.suggest_mappings(
        schema_id="sch_123",
        schema_name="LoanContract",
        source_headers=source_headers,
        target_fields=target_fields,
    )

    mapping_dict = {m.source_column: m.target_field for m in res.mappings}
    assert mapping_dict["اسم المقترض"] == "customer_name"
    assert mapping_dict["قيمة التمويل"] == "finance_amount"
    assert mapping_dict["رقم التليفون"] == "phone"
    assert mapping_dict["تاريخ البداية"] == "start_date"
    assert res.overall_confidence >= 0.90
    assert res.requires_user_disambiguation is False


@pytest.mark.asyncio
async def test_mapping_ambiguous_column_flagging():
    engine = SchemaMappingEngine()
    source_headers = ["Client Name", "Balance", "Date"]
    target_fields = ["full_name", "outstanding_balance", "start_date"]

    res = await engine.suggest_mappings(
        schema_id="sch_123",
        schema_name="CustomerLedger",
        source_headers=source_headers,
        target_fields=target_fields,
    )

    balance_mapping = next(m for m in res.mappings if m.source_column == "Balance")
    assert balance_mapping.is_ambiguous is True
    assert balance_mapping.target_field is None
    assert "outstanding_balance" in balance_mapping.ambiguity_options
    assert res.requires_user_disambiguation is True
