from typing import Literal

from sqlalchemy.dialects import postgresql

from src.finance.normalize import check_canonical
from src.knowledge.structured_query import Filter, QuerySpec, _conditions


def _sql_for(value: str, op: Literal["=", "!=", "contains"], field: str = "status") -> tuple[str, dict[str, object]]:
    conditions = _conditions(
        "00000000-0000-0000-0000-000000000001",
        QuerySpec(
            structured=True,
            schema_name="FinContract",
            filters=[Filter(field=field, op=op, value=value)],
        ),
        {
            "ids": [],
            "fields": {"status": "STRING", "customer": "STRING"},
            "semantic_types": {"status": "contract_status"},
        },
    )
    compiled = conditions[-1].compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), compiled.params


def test_semantic_filter_uses_canonical_value_for_equal_not_equal_and_contains() -> None:
    for op in ("=", "!=", "contains"):
        sql, params = _sql_for("المتأخرة", op)
        assert "overdue" in params.values()
        if op == "contains":
            assert "ILIKE" not in sql


def test_check_canonical_does_not_strip_feminine_suffix() -> None:
    result = check_canonical("contract_status", "متأخرة")
    assert result.value == "متأخرة"
    assert result.error_type == "UNKNOWN_VALUE"


def test_semantic_filter_strips_plural_suffix_for_query() -> None:
    _, params = _sql_for("متأخرين", "=")
    assert "overdue" in params.values()


def test_unknown_and_nonsemantic_filter_values_stay_unchanged() -> None:
    _, unknown_params = _sql_for("قريب", "=")
    _, plain_params = _sql_for("عميل", "=", "customer")
    assert "قريب" in unknown_params.values()
    assert "عميل" in plain_params.values()
