"""Questions limited to chosen files / imports / batches, or to a file named in the question."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from src.core.database import tenant_context
from src.knowledge.scope import ScopeRequest, resolve_scope
from src.knowledge.structured_query import QuerySpec, execute_spec, load_catalog
from src.main import app
from src.storage.models import DocumentFile, Entity, ImportJob


async def _two_files() -> tuple[str, dict[str, str], dict[str, str], str]:
    """Txn records from loans_march.xlsx (3 rows, 600) and loans_april.xlsx (2 rows, 50); returns ids."""
    slug = f"sc-{uuid.uuid4().hex[:8]}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth = (
            await client.post(
                "/api/v1/auth/register-tenant",
                json={
                    "company_name": slug, "slug": slug, "admin_name": "A",
                    "admin_email": f"a@{slug}.com", "admin_password": "SecurePassword123!",
                },
            )
        ).json()
        h = {"Authorization": f"Bearer {auth['access_token']}"}
        schema = (
            await client.post(
                "/api/v1/schemas",
                json={"name": "Txn", "fields": [
                    {"field_name": "record_id", "data_type": "STRING", "is_key": True, "is_required": True},
                    {"field_name": "amount", "data_type": "NUMERIC", "precision": 18, "scale": 2},
                ]},
                headers=h,
            )
        ).json()
    t = uuid.UUID(auth["tenant_id"])
    jobs: dict[str, str] = {}
    files: dict[str, str] = {}
    async with tenant_context(auth["tenant_id"]) as db:
        for name, amounts, batch in (("loans_march.xlsx", [100, 200, 300], "B-1"), ("loans_april.xlsx", [20, 30], None)):
            job = ImportJob(
                tenant_id=t, title=name, import_mode="DELTA", status="COMMITTED",
                created_by_user_id=uuid.UUID(auth["user_id"]), config={"batch_id": batch} if batch else {},
            )
            db.add(job)
            await db.flush()
            f = DocumentFile(
                tenant_id=t, import_job_id=job.id, file_name=name, file_size_bytes=1, mime_type="x",
                storage_path=f"p/{name}", sha256_hash="0" * 64, quarantine_status="CLEAN", detected_type="SPREADSHEET",
            )
            db.add(f)
            await db.flush()
            jobs[name], files[name] = str(job.id), str(f.id)
            for i, a in enumerate(amounts):
                db.add(
                    Entity(
                        tenant_id=t, schema_id=uuid.UUID(schema["id"]), external_key=f"{name}{i}",
                        attributes={"record_id": f"{name}-{i}", "amount": str(a)}, raw_source_values={},
                        provenance_summary={"file_name": name, "row": i + 2}, import_job_id=job.id,
                    )
                )
    return auth["tenant_id"], jobs, files, auth["access_token"]


@pytest.mark.asyncio
async def test_scope_limits_exact_answers_and_breakdown_by_file() -> None:
    tenant, jobs, files, _ = await _two_files()
    spec = QuerySpec(structured=True, schema_name="Txn", op="sum", field="amount")
    async with tenant_context(tenant) as db:
        cat = await load_catalog(db, tenant)
        everything = await execute_spec(db, tenant, spec, cat)
        assert "is 650." in everything.answer
        assert "- loans_march.xlsx: 600" in everything.answer and "- loans_april.xlsx: 50" in everything.answer

        march = await resolve_scope(db, tenant, ScopeRequest(file_ids=[files["loans_march.xlsx"]]), "total?")
        assert march is not None and march.names == ["loans_march.xlsx"]
        only = await execute_spec(db, tenant, spec, cat, job_ids=march.job_ids)
        assert "is 600." in only.answer and "By file" not in only.answer

        batch = await resolve_scope(db, tenant, ScopeRequest(batch_ids=["B-1"]), "x")
        assert batch is not None and batch.job_ids == [uuid.UUID(jobs["loans_march.xlsx"])]

        named = await resolve_scope(db, tenant, None, "في ملف loans_april ايه اجمالي المبلغ؟")
        assert named is not None and named.auto and named.names == ["loans_april.xlsx"]
        assert "loans_april.xlsx" in named.label(arabic=True)
        assert await resolve_scope(db, tenant, None, "what is the total amount?") is None


@pytest.mark.asyncio
async def test_scope_options_search_and_paging() -> None:
    _, _, _, token = await _two_files()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = {"Authorization": f"Bearer {token}"}
        found = (await client.get("/api/v1/knowledge/scope-options?q=april", headers=h)).json()
        assert [o["label"] for o in found if o["kind"] == "file"] == ["loans_april.xlsx"]
        everything = (await client.get("/api/v1/knowledge/scope-options?q=loans&limit=1", headers=h)).json()
        assert len([o for o in everything if o["kind"] == "file"]) == 1
        assert any(o["kind"] == "batch" and o["id"] == "B-1" for o in everything)
