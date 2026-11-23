"""Correction + approval + versioning behaviour against the real database (RLS enforced)."""

import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from src.core.database import tenant_context
from src.main import app
from src.schemas.registry import schema_registry
from src.storage.models import Entity, ImportJob, StagingRecord
from src.validation.deterministic import deterministic_validator, json_safe


async def _register(client: AsyncClient) -> dict[str, Any]:
    slug = f"appr-{uuid.uuid4().hex[:8]}"
    res = await client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": slug,
            "slug": slug,
            "admin_name": "Admin",
            "admin_email": f"a@{slug}.com",
            "admin_password": "StrongPassw0rd!",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _auth(tenant: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tenant['access_token']}"}


async def _seed_job(
    tenant: dict[str, Any], rows: list[dict[str, Any]], mode: str = "DELTA", status: str = "STAGING"
) -> str:
    """Create a STAGING job whose rows were validated by the real validator."""
    async with tenant_context(tenant["tenant_id"]) as db:
        await schema_registry.seed_default_templates(tenant["tenant_id"], db)
        schemas = await schema_registry.get_tenant_schemas(tenant["tenant_id"], db)
        loan = next(s for s in schemas if s.name == "LoanContract")
        fields = await schema_registry.get_field_dtos(loan.id, db)

        job = ImportJob(
            tenant_id=uuid.UUID(tenant["tenant_id"]), title="t", import_mode=mode, status=status
        )
        db.add(job)
        await db.flush()

        for idx, raw in enumerate(rows, start=1):
            result = deterministic_validator.validate_row(idx, raw, fields)
            errors = [e.model_dump(mode="json") for e in result.errors]
            db.add(
                StagingRecord(
                    tenant_id=uuid.UUID(tenant["tenant_id"]),
                    import_job_id=job.id,
                    schema_id=loan.id,
                    row_index=idx,
                    raw_payload=json_safe(raw),
                    normalized_payload=json_safe(result.normalized_row),
                    provenance_pointer={"file_id": "f", "row": idx},
                    validation_status="VALID" if not errors else (
                        "CRITICAL_ERROR"
                        if any(e["severity"] == "CRITICAL" for e in errors)
                        else "WARNING"
                    ),
                    validation_errors=errors or None,
                )
            )
        return str(job.id)


def _row(number: str, amount: str = "1000", name: str = "Ahmed") -> dict[str, Any]:
    return {
        "contract_number": number,
        "customer_name": name,
        "finance_amount": amount,
        "currency": "EGP",
    }


async def _entity_count(tenant: dict[str, Any]) -> int:
    async with tenant_context(tenant["tenant_id"]) as db:
        return int((await db.execute(select(func.count()).select_from(Entity))).scalar_one())


async def _records(client: AsyncClient, tenant: dict[str, Any], job_id: str) -> list[dict[str, Any]]:
    res = await client.get(f"/api/v1/staging/{job_id}/records?limit=200", headers=_auth(tenant))
    assert res.status_code == 200
    return res.json()["items"]


@pytest.mark.asyncio
async def test_invalid_correction_is_rejected_and_approval_stays_blocked() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job_id = await _seed_job(t, [_row("LN-1", amount="not-a-number")])
        rec = (await _records(client, t, job_id))[0]
        assert rec["validation_status"] == "CRITICAL_ERROR"

        bad = await client.patch(
            f"/api/v1/staging/{job_id}/records/{rec['id']}",
            json={"field_name": "finance_amount", "corrected_value": "12abc"},
            headers=_auth(t),
        )
        assert bad.status_code == 422

        assert (await _records(client, t, job_id))[0]["validation_status"] == "CRITICAL_ERROR"
        blocked = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
        assert blocked.status_code == 409
        assert await _entity_count(t) == 0


@pytest.mark.asyncio
async def test_valid_correction_then_idempotent_approval() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job_id = await _seed_job(t, [_row("LN-1", amount="oops"), _row("LN-2")])
        bad_rec = next(r for r in await _records(client, t, job_id) if r["row_index"] == 1)

        fix = await client.patch(
            f"/api/v1/staging/{job_id}/records/{bad_rec['id']}",
            json={"field_name": "finance_amount", "corrected_value": "2,500.50", "reason": "typo"},
            headers=_auth(t),
        )
        assert fix.status_code == 200, fix.text
        body = fix.json()
        assert body["validation_status"] == "VALID"
        assert body["normalized_payload"]["finance_amount"] == "2500.5000"
        assert body["raw_payload"]["finance_amount"] == "oops"  # original preserved

        first = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
        assert first.status_code == 200, first.text
        assert first.json()["created"] == 2
        assert await _entity_count(t) == 2

        second = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
        assert second.status_code == 200
        assert second.json()["already_committed"] is True
        assert await _entity_count(t) == 2  # zero additional entities

        late = await client.patch(
            f"/api/v1/staging/{job_id}/records/{bad_rec['id']}",
            json={"field_name": "finance_amount", "corrected_value": "1"},
            headers=_auth(t),
        )
        assert late.status_code == 409  # committed jobs are read-only


@pytest.mark.asyncio
async def test_empty_job_cannot_be_approved() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job_id = await _seed_job(t, [])
        res = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
        assert res.status_code == 409


@pytest.mark.asyncio
async def test_job_not_in_staging_cannot_be_approved() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job_id = await _seed_job(t, [_row("LN-1")], status="QUEUED")
        res = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
        assert res.status_code == 409


@pytest.mark.asyncio
async def test_other_tenant_cannot_approve_or_edit() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        a = await _register(client)
        b = await _register(client)
        job_id = await _seed_job(a, [_row("LN-1")])
        rec = (await _records(client, a, job_id))[0]

        assert (await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(b))).status_code == 404
        edit = await client.patch(
            f"/api/v1/staging/{job_id}/records/{rec['id']}",
            json={"field_name": "customer_name", "corrected_value": "x"},
            headers=_auth(b),
        )
        assert edit.status_code == 404
        other = await client.get(f"/api/v1/staging/{job_id}/records", headers=_auth(b))
        assert other.status_code == 404  # another company cannot even see that the job exists


@pytest.mark.asyncio
async def test_delta_versions_changed_rows_and_skips_unchanged() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        first = await _seed_job(t, [_row("LN-1", "1000"), _row("LN-2", "2000")])
        assert (await client.post(f"/api/v1/staging/{first}/approve", headers=_auth(t))).status_code == 200

        # LN-1 unchanged, LN-2 changed, LN-3 new. DELTA must never retire anything.
        second = await _seed_job(t, [_row("LN-1", "1000"), _row("LN-2", "2500"), _row("LN-3", "3000")])
        res = await client.post(f"/api/v1/staging/{second}/approve", headers=_auth(t))
        assert res.status_code == 200, res.text
        body = res.json()
        assert (body["created"], body["updated"], body["unchanged"], body["retired"]) == (1, 1, 1, 0)

        async with tenant_context(t["tenant_id"]) as db:
            current = (
                await db.execute(select(func.count()).select_from(Entity).where(Entity.is_current.is_(True)))
            ).scalar_one()
            versions = (
                await db.execute(select(func.max(Entity.version)).where(Entity.attributes["contract_number"].astext == "LN-2"))
            ).scalar_one()
        assert current == 3
        assert versions == 2


@pytest.mark.asyncio
async def test_full_snapshot_requires_confirmation_to_retire_missing_records() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        base = await _seed_job(t, [_row("LN-1"), _row("LN-2")])
        assert (await client.post(f"/api/v1/staging/{base}/approve", headers=_auth(t))).status_code == 200

        snap = await _seed_job(t, [_row("LN-1")], mode="FULL_SNAPSHOT")
        refused = await client.post(f"/api/v1/staging/{snap}/approve", headers=_auth(t))
        assert refused.status_code == 409
        assert "confirm_deletions" in refused.json()["detail"]

        async with tenant_context(t["tenant_id"]) as db:
            still_current = (
                await db.execute(select(func.count()).select_from(Entity).where(Entity.is_current.is_(True)))
            ).scalar_one()
        assert still_current == 2  # nothing retired without confirmation

        ok = await client.post(f"/api/v1/staging/{snap}/approve?confirm_deletions=true", headers=_auth(t))
        assert ok.status_code == 200, ok.text
        assert ok.json()["retired"] == 1


@pytest.mark.asyncio
async def test_rollback_restores_previous_versions_and_blocks_when_superseded() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        first = await _seed_job(t, [_row("LN-1", "1000"), _row("LN-2", "2000")])
        assert (await client.post(f"/api/v1/staging/{first}/approve", headers=_auth(t))).status_code == 200
        second = await _seed_job(t, [_row("LN-1", "1500"), _row("LN-3", "3000")])
        assert (await client.post(f"/api/v1/staging/{second}/approve", headers=_auth(t))).status_code == 200

        # The first job's LN-1 was superseded by the second job -> cannot roll back first yet
        blocked = await client.post(f"/api/v1/staging/{first}/rollback", headers=_auth(t))
        assert blocked.status_code == 409

        ok = await client.post(f"/api/v1/staging/{second}/rollback", headers=_auth(t))
        assert ok.status_code == 200, ok.text
        assert (ok.json()["removed"], ok.json()["restored"]) == (2, 1)

        async with tenant_context(t["tenant_id"]) as db:
            rows = (
                await db.execute(
                    select(Entity.attributes["contract_number"].astext, Entity.version, Entity.is_current)
                )
            ).all()
        assert sorted(rows) == [("LN-1", 1, True), ("LN-2", 1, True)]

        # Not repeatable, and now the first job can be rolled back
        assert (await client.post(f"/api/v1/staging/{second}/rollback", headers=_auth(t))).status_code == 409
        assert (await client.post(f"/api/v1/staging/{first}/rollback", headers=_auth(t))).status_code == 200
        assert await _entity_count(t) == 0


@pytest.mark.asyncio
async def test_excluding_a_blocked_record_unblocks_approval_and_is_audited() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job_id = await _seed_job(t, [_row("LN-1"), _row("LN-2", amount="bad")])
        bad = next(r for r in await _records(client, t, job_id) if r["validation_status"] == "CRITICAL_ERROR")
        h = _auth(t)

        assert (await client.post(f"/api/v1/staging/{job_id}/approve", headers=h)).status_code == 409
        short = await client.post(
            f"/api/v1/staging/{job_id}/records/{bad['id']}/exclude", json={"reason": "x"}, headers=h
        )
        assert short.status_code == 422  # a real reason is required
        ex = await client.post(
            f"/api/v1/staging/{job_id}/records/{bad['id']}/exclude",
            json={"reason": "Confirmed duplicate row"},
            headers=h,
        )
        assert ex.status_code == 200 and ex.json()["validation_status"] == "EXCLUDED"

        ok = await client.post(f"/api/v1/staging/{job_id}/approve", headers=h)
        assert ok.status_code == 200 and ok.json()["created"] == 1  # excluded row is not committed

        async with tenant_context(t["tenant_id"]) as db:
            from src.storage.models import EntityCorrection

            audit = (
                await db.execute(select(EntityCorrection).where(EntityCorrection.field_name == "__excluded__"))
            ).scalars().all()
        assert len(audit) == 1 and audit[0].reason == "Confirmed duplicate row"
        assert audit[0].original_extracted_value == "CRITICAL_ERROR"
