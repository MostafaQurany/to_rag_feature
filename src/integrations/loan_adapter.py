"""External Loan Management System Integration Adapter.

Converts domain-agnostic generic platform entities into formal Loan Management System contracts
without polluting core onboarding database tables. Missing values are never invented: required
inputs raise ``ValueError`` and optional ones stay ``None``.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field


class LoanContractExport(BaseModel):
    external_loan_id: str
    tenant_id: str
    borrower_national_id: str | None = None
    borrower_name: str
    principal_amount: Decimal
    interest_rate: Decimal | None = None
    tenor_months: int | None = None
    disbursement_date: str | None = None
    contract_status: str = "PENDING_DISBURSEMENT"
    source_provenance: dict[str, Any] = Field(default_factory=dict)


def _first(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


class LoanAdapter:
    """Transforms generic entities into strict Loan System schema."""

    @staticmethod
    def transform_entity_to_loan_contract(
        entity_id: str,
        tenant_id: str,
        payload: dict[str, Any],
        provenance: dict[str, Any] | None = None,
    ) -> LoanContractExport:
        """Map a generic attribute dictionary to LoanContractExport with exact Decimal conversion."""
        raw_principal = _first(payload, "principal_amount", "finance_amount", "amount")
        name = _first(payload, "full_name", "customer_name")
        missing = [label for label, value in (("principal amount", raw_principal), ("borrower name", name)) if value is None]
        if missing:
            raise ValueError(f"Cannot export entity {entity_id}: missing {', '.join(missing)}.")

        try:
            principal = Decimal(str(raw_principal).replace(",", ""))
            raw_rate = _first(payload, "interest_rate", "rate")
            interest_rate = Decimal(str(raw_rate).replace("%", "").strip()) if raw_rate is not None else None
            raw_tenor = _first(payload, "tenor_months", "duration_months")
            tenor_months = int(Decimal(str(raw_tenor))) if raw_tenor is not None else None
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Cannot export entity {entity_id}: invalid numeric value.") from exc

        national_id = _first(payload, "national_id")
        return LoanContractExport(
            external_loan_id=str(entity_id),
            tenant_id=str(tenant_id),
            borrower_national_id=str(national_id) if national_id is not None else None,
            borrower_name=str(name),
            principal_amount=principal,
            interest_rate=interest_rate,
            tenor_months=tenor_months,
            disbursement_date=_first(payload, "disbursement_date", "start_date"),
            source_provenance=provenance or {},
        )
