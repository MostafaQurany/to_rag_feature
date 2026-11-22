"""External Loan Management System Integration Adapter.

Converts domain-agnostic generic platform entities into formal Loan Management System contracts
without polluting core onboarding database tables.
"""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field


class LoanContractExport(BaseModel):
    external_loan_id: str
    tenant_id: str
    borrower_national_id: str
    borrower_name: str
    principal_amount: Decimal
    interest_rate: Decimal
    tenor_months: int
    disbursement_date: str | None = None
    contract_status: str = "PENDING_DISBURSEMENT"
    source_provenance: dict[str, Any] = Field(default_factory=dict)


class LoanAdapter:
    """Transforms generic entities into strict Loan System schema."""

    @staticmethod
    def transform_entity_to_loan_contract(
        entity_id: str,
        tenant_id: str,
        payload: dict[str, Any],
        provenance: dict[str, Any] | None = None,
    ) -> LoanContractExport:
        """Map generic key-value dictionary to LoanContractExport with exact Decimal conversion."""
        # Clean & convert exact decimal values
        raw_principal = payload.get("principal_amount") or payload.get("amount") or "0.00"
        principal = Decimal(str(raw_principal).replace(",", ""))

        raw_rate = payload.get("interest_rate") or payload.get("rate") or "0.00"
        interest_rate = Decimal(str(raw_rate).replace("%", "").strip())

        raw_tenor = payload.get("tenor_months") or payload.get("duration_months") or 12
        tenor_months = int(raw_tenor)

        return LoanContractExport(
            external_loan_id=str(entity_id),
            tenant_id=str(tenant_id),
            borrower_national_id=str(payload.get("national_id", "")),
            borrower_name=str(payload.get("full_name") or payload.get("customer_name") or "Unknown"),
            principal_amount=principal,
            interest_rate=interest_rate,
            tenor_months=tenor_months,
            disbursement_date=payload.get("disbursement_date"),
            source_provenance=provenance or {},
        )
