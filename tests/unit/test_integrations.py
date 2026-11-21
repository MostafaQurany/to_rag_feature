"""Unit tests for Phase 9: External Loan Adapter & Signed Webhook Publisher."""

from decimal import Decimal
import json
import pytest
from src.integrations.loan_adapter import LoanAdapter
from src.integrations.webhooks import WebhookEvent, WebhookPublisher


def test_loan_adapter_exact_decimals():
    payload = {
        "full_name": "Al-Noor Co.",
        "national_id": "10020030040050",
        "principal_amount": "1,500,000.75",
        "interest_rate": "12.5%",
        "tenor_months": 24,
        "disbursement_date": "2026-05-01",
    }
    loan_contract = LoanAdapter.transform_entity_to_loan_contract(
        entity_id="entity-uuid-123",
        tenant_id="tenant-uuid-456",
        payload=payload,
        provenance={"file_name": "contracts.pdf", "page_no": 5},
    )

    assert loan_contract.borrower_name == "Al-Noor Co."
    assert loan_contract.borrower_national_id == "10020030040050"
    assert loan_contract.principal_amount == Decimal("1500000.75")
    assert loan_contract.interest_rate == Decimal("12.5")
    assert loan_contract.tenor_months == 24
    assert loan_contract.source_provenance["page_no"] == 5


def test_webhook_hmac_signature_generation():
    secret = "super_secure_webhook_key"
    publisher = WebhookPublisher(secret_key=secret)

    event = WebhookEvent(
        event_name="import_job.approved",
        tenant_id="tenant-123",
        payload={"job_id": "job-abc", "committed_count": 250},
    )

    body_str = json.dumps(event.to_dict(), default=str)
    sig = publisher.generate_signature(body_str)

    assert len(sig) == 64  # SHA256 hex digest length
    # Verify signature reproducibility
    assert sig == publisher.generate_signature(body_str)
