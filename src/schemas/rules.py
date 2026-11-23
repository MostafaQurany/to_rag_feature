"""Deterministic suggestions for validation rules a schema field is missing.

Rules come from the field's name and type only (no model involved) and are proposals: a reviewer sees
them and can untick any before they are applied. A field that already has a value for a rule is never
overridden.
"""

from dataclasses import dataclass, field

_NON_NEGATIVE = {
    "amount", "principal", "payment", "fee", "fees", "price", "cost", "total", "tenor", "duration",
    "months", "days", "count", "quantity", "qty", "age", "salary", "income", "installment", "rate",
    "limit",
}
_MONEY = {"amount", "principal", "payment", "fee", "fees", "price", "cost", "total", "salary", "income",
          "installment", "limit"}


@dataclass
class FieldRuleState:
    """What a field already has (only the rule-related attributes)."""

    field_name: str
    data_type: str
    is_key: bool = False
    min_value: str | None = None
    precision: int | None = None
    scale: int | None = None
    references_schema: str | None = None


@dataclass
class RuleSuggestion:
    field_name: str
    changes: dict[str, object] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


def _tokens(name: str) -> set[str]:
    return {t for t in name.lower().replace("-", "_").split("_") if t}


def suggest_rules(
    state: FieldRuleState, other_keys: dict[str, tuple[str, str]]
) -> RuleSuggestion | None:
    """Proposed missing rules for one field.

    `other_keys` maps a key field name of another schema to (schema_name, field_name), so a field named
    like another schema's key can be checked against it ("borrower must exist in the customer sheet").
    """
    tokens = _tokens(state.field_name)
    out = RuleSuggestion(state.field_name)

    if state.data_type in {"NUMERIC", "INTEGER"} and state.min_value is None and tokens & _NON_NEGATIVE:
        out.changes["min_value"] = "0"
        out.reasons.append("cannot be negative")

    if state.data_type == "NUMERIC" and state.scale is None and tokens & _MONEY:
        out.changes["precision"] = state.precision or 18
        out.changes["scale"] = 2
        out.reasons.append("money: at most 2 decimal places (more is rejected, never rounded)")

    if (
        state.references_schema is None
        and not state.is_key
        and state.field_name in other_keys
    ):
        schema_name, ref_field = other_keys[state.field_name]
        out.changes["references_schema"] = schema_name
        out.changes["references_field"] = ref_field
        out.reasons.append(f"must exist in {schema_name}.{ref_field}")

    return out if out.changes else None
