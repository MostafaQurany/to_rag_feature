"""Suggested questions come from the tenant's own data; summaries cover every published file."""

import io
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook

from src.core.database import tenant_context
from src.core.llm_provider import MockLLMProvider
from src.knowledge.summarize import summarize_documents
from src.main import app
from src.storage.models import Entity


async def _register(client: AsyncClient) -> tuple[dict[str, str], str]:
    slug = f"sg-{uuid.uuid4().hex[:8]}"
    res = await client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": slug,
            "slug": slug,
            "admin_name": "Admin",
            "admin_email": f"a@{slug}.com",
            "admin_password": "SecurePassword123!",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, body["tenant_id"]


async def _add_loans(tenant_id: str, schema_id: str) -> None:
    async with tenant_context(tenant_id) as db:
        for i, amount in enumerate(("100.50", "250.00", "999.99"), start=1):
            db.add(
                Entity(
                    tenant_id=uuid.UUID(tenant_id),
                    schema_id=uuid.UUID(schema_id),
                    external_key=f"L{i}",
                    attributes={"loan_id": f"LN-00{i}", "amount": amount},
                    raw_source_values={},
                    provenance_summary={"file_name": "loans.xlsx", "sheet": "S", "row": i + 1},
                    version=1,
                    is_current=True,
                )
            )


@pytest.mark.asyncio
async def test_suggestions_follow_the_tenants_data_and_stay_isolated() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h1, t1 = await _register(client)
        h2, _ = await _register(client)

        # nothing uploaded: nothing to suggest (the page tells the user to upload first)
        empty = await client.get("/api/v1/knowledge/suggestions?lang=ar", headers=h1)
        assert empty.status_code == 200 and empty.json() == []

        created = await client.post(
            "/api/v1/schemas",
            json={
                "name": "Loan",
                "fields": [
                    {"field_name": "loan_id", "data_type": "STRING", "is_key": True, "is_required": True},
                    {"field_name": "amount", "data_type": "NUMERIC", "precision": 18, "scale": 2},
                ],
            },
            headers=h1,
        )
        await _add_loans(t1, created.json()["id"])

        ar = (await client.get("/api/v1/knowledge/suggestions?lang=ar", headers=h1)).json()
        assert ar[0] == "لخّص لي محتوى كل الملفات"
        assert "كم عدد سجلات Loan؟" in ar
        assert "ما إجمالي amount في Loan؟" in ar
        assert any("loan_id LN-001" in q for q in ar)  # a real key value from the data
        assert len(ar) <= 6

        en = (await client.get("/api/v1/knowledge/suggestions?lang=en", headers=h1)).json()
        assert "How many Loan records are there?" in en

        # the other company sees none of it
        other = await client.get("/api/v1/knowledge/suggestions?lang=ar", headers=h2)
        assert other.json() == []


@pytest.mark.asyncio
async def test_summary_covers_each_published_document_and_each_spreadsheet() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h, tenant_id = await _register(client)
        wb = Workbook()
        wb.active.append(["a"])
        buf = io.BytesIO()
        wb.save(buf)
        job = (await client.post("/api/v1/projects/jobs", json={"title": "t", "import_mode": "DELTA"}, headers=h)).json()
        up = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("policy.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=h,
        )
        file_id = up.json()["id"]
        indexed = await client.post(
            "/api/v1/knowledge/index-text",
            json={"file_id": file_id, "text_content": "Maximum tenor is 60 months.", "page_number": 1},
            headers=h,
        )
        assert indexed.status_code == 201, indexed.text
        await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=h)
        schema = (
            await client.post(
                "/api/v1/schemas",
                json={"name": "Loan", "fields": [{"field_name": "loan_id", "data_type": "STRING", "is_key": True, "is_required": True}]},
                headers=h,
            )
        ).json()
        await _add_loans(tenant_id, schema["id"])

    llm = MockLLMProvider("- ملخص تجريبي للمستند")
    async with tenant_context(tenant_id) as db:
        result = await summarize_documents(db, tenant_id, arabic=True, llm=llm)
        assert result is not None
        assert "### policy.xlsx" in result.answer and "- ملخص تجريبي للمستند" in result.answer
        assert "### loans.xlsx" in result.answer and "3 سجل معتمد" in result.answer  # spreadsheet: from the data
        assert {c["file_name"] for c in result.citations} == {"policy.xlsx", "loans.xlsx"}
        assert result.note is not None and "2 ملف" in result.note

    async with tenant_context(str(uuid.uuid4())) as db:  # a tenant with nothing
        assert await summarize_documents(db, str(uuid.uuid4()), arabic=True, llm=llm) is None


@pytest.mark.asyncio
async def test_identifier_questions_are_answered_from_committed_records_without_a_model() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h, tenant_id = await _register(client)
        schema = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Loan",
                    "fields": [
                        {"field_name": "loan_id", "data_type": "STRING", "is_key": True, "is_required": True},
                        {"field_name": "amount", "data_type": "NUMERIC", "precision": 18, "scale": 2},
                    ],
                },
                headers=h,
            )
        ).json()
        await _add_loans(tenant_id, schema["id"])
        res = await client.post("/api/v1/knowledge/query", json={"query": "ما بيانات loan_id LN-002؟"}, headers=h)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["method"] == "entity_lookup" and body["is_grounded"] is True
        assert "loan_id: LN-002" in body["answer"] and "amount: 250.00" in body["answer"]
        assert "LN-001" not in body["answer"]  # only the record that holds the identifier
        assert body["citations"] == [{"file_name": "loans.xlsx", "sheet": "S", "row": 3}]

        other, _ = await _register(client)  # another company never sees it
        miss = await client.post("/api/v1/knowledge/query", json={"query": "ما بيانات loan_id LN-002؟"}, headers=other)
        assert miss.json()["method"] != "entity_lookup"
