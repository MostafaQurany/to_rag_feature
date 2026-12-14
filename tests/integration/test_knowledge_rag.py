"""Hybrid retrieval, publication gate, citations and tenant isolation (RLS enforced)."""

import asyncio
import io
import uuid
from typing import Any

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.core.database import tenant_context
from src.core.llm_provider import MockLLMProvider
from src.knowledge.synthesis import synthesizer
from src.main import app

CLAUSE = (
    "يحق للعميل سداد قيمة التمويل بالكامل قبل انتهاء مدة العقد المحددة "
    "دون تطبيق أي غرامات سداد مبكر وفقاً للائحة البنك المركزي."
)


async def _register(client: AsyncClient, tag: str) -> dict[str, Any]:
    slug = f"rag-{tag}-{uuid.uuid4().hex[:8]}"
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
    data = res.json()
    data["headers"] = {"Authorization": f"Bearer {data['access_token']}"}
    return data


async def _upload_pdf(client: AsyncClient, t: dict[str, Any], name: str = "policy.pdf") -> str:
    job = (await client.post("/api/v1/projects/jobs", json={"title": "Policy"}, headers=t["headers"])).json()
    pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    up = await client.post(
        f"/api/v1/projects/jobs/{job['id']}/upload",
        files={"file": (name, pdf, "application/pdf")},
        headers=t["headers"],
    )
    assert up.status_code == 201, up.text
    return str(up.json()["id"])


async def _query(client: AsyncClient, t: dict[str, Any], q: str) -> dict[str, Any]:
    res = await client.post("/api/v1/knowledge/query", json={"query": q, "top_k": 3}, headers=t["headers"])
    assert res.status_code == 200, res.text
    return dict(res.json())


@pytest.mark.asyncio
async def test_publication_gate_citations_and_isolation() -> None:
    synthesizer.llm = MockLLMProvider("يحق للعميل السداد المبكر [policy.pdf: Page 12]")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        a = await _register(client, "a")
        file_id = await _upload_pdf(client, a, "credit_policy.pdf")

        idx = await client.post(
            "/api/v1/knowledge/index-text",
            json={"file_id": file_id, "text_content": CLAUSE, "section_title": "السداد", "page_number": 12},
            headers=a["headers"],
        )
        assert idx.status_code == 201, idx.text
        assert idx.json()["published"] is False

        # Not published yet -> nothing grounded
        before = await _query(client, a, "هل يجوز السداد المبكر وما هي الشروط؟")
        assert before["is_grounded"] is False and before["citations"] == []

        pub = await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=a["headers"])
        assert pub.json()["chunks"] == 1

        after = await _query(client, a, "هل يجوز السداد المبكر وما هي الشروط؟")
        assert after["is_grounded"] is True
        assert after["citations"][0] == {"file_name": "credit_policy.pdf", "page_no": 12}

        # Unrelated question: no fabricated grounding
        unrelated = await _query(client, a, "quarterly weather satellite orbit")
        assert unrelated["is_grounded"] is False

        # Tenant B sees nothing and cannot touch tenant A's file
        b = await _register(client, "b")
        assert (await _query(client, b, "هل يجوز السداد المبكر؟"))["citations"] == []
        assert (
            await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=b["headers"])
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/knowledge/index-text",
                json={"file_id": file_id, "text_content": "x"},
                headers=b["headers"],
            )
        ).status_code == 404


@pytest.mark.asyncio
async def test_publishing_an_unindexed_file_returns_conflict() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client, "empty-publish")
        file_id = await _upload_pdf(client, tenant, "empty.pdf")
        response = await client.post(
            f"/api/v1/knowledge/files/{file_id}/publish", headers=tenant["headers"]
        )
    assert response.status_code == 409
    assert response.json()["detail"].startswith("No chunks exist")


@pytest.mark.asyncio
async def test_search_ignores_chunks_from_other_embedding_models_and_delete_cascades() -> None:
    synthesizer.llm = MockLLMProvider("answer [f.pdf]")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client, "m")
        file_id = await _upload_pdf(client, t, "f.pdf")
        await client.post(
            "/api/v1/knowledge/index-text",
            json={"file_id": file_id, "text_content": CLAUSE, "page_number": 3},
            headers=t["headers"],
        )
        await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=t["headers"])
        assert (await _query(client, t, "السداد المبكر"))["is_grounded"] is True

        # Simulate a legacy chunk set produced by a different model
        async with tenant_context(t["tenant_id"]) as db:
            await db.execute(text("UPDATE document_chunks SET embedding_model = 'legacy-model'"))
        assert (await _query(client, t, "السداد المبكر"))["is_grounded"] is False

        deleted = await client.delete(f"/api/v1/knowledge/files/{file_id}", headers=t["headers"])
        assert deleted.status_code == 200 and deleted.json()["chunks_removed"] == 1
        async with tenant_context(t["tenant_id"]) as db:
            left = (await db.execute(text("SELECT count(*) FROM document_chunks"))).scalar_one()
        assert left == 0


@pytest.mark.asyncio
async def test_approved_import_becomes_searchable_with_real_provenance() -> None:
    synthesizer.llm = MockLLMProvider("found [loans.xlsx]")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client, "i")
        h = t["headers"]
        loan = next(s for s in (await client.get("/api/v1/schemas", headers=h)).json() if s["name"] == "LoanContract")

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["contract_number", "customer_name", "finance_amount", "currency"])
        ws.append(["LN-777", "Nadia Hassan", 5000, "EGP"])
        buf = io.BytesIO()
        wb.save(buf)

        job = (await client.post("/api/v1/projects/jobs", json={"title": "x"}, headers=h)).json()
        await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("loans.xlsx", buf.getvalue(), "application/octet-stream")},
            headers=h,
        )
        mapping = {c: c for c in ("contract_number", "customer_name", "finance_amount", "currency")}
        await client.post(
            f"/api/v1/projects/jobs/{job['id']}/process",
            json={"schema_id": loan["id"], "mapping": mapping},
            headers=h,
        )
        for _ in range(100):
            if (await client.get(f"/api/v1/projects/jobs/{job['id']}", headers=h)).json()["status"] == "STAGING":
                break
            await asyncio.sleep(0.2)

        # Before approval nothing is searchable
        assert (await _query(client, t, "Nadia Hassan loan"))["is_grounded"] is False

        approved = await client.post(f"/api/v1/staging/{job['id']}/approve", headers=h)
        assert approved.status_code == 200 and approved.json()["indexing_scheduled"] is True

        result = await _query(client, t, "Nadia Hassan loan")
        assert result["is_grounded"] is True
        assert result["citations"][0]["file_name"] == "loans.xlsx"


@pytest.mark.asyncio
async def test_hyphenated_identifiers_match_by_keyword() -> None:
    """'CN-A-2026-015' must match even though Postgres would tokenize it as '-2026' / '-015'."""
    synthesizer.llm = MockLLMProvider("found [c.pdf]")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client, "id")
        file_id = await _upload_pdf(client, t, "contracts.pdf")
        for text_content, page in (
            ("Contract CN-A-2026-015 has a duration of 24 months.", 1),
            ("General note about 2026 contracts and loans in general terms.", 2),
            ("Contract CN-A-2026-014 has a duration of 12 months.", 3),
        ):
            await client.post(
                "/api/v1/knowledge/index-text",
                json={"file_id": file_id, "text_content": text_content, "page_number": page},
                headers=t["headers"],
            )
        await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=t["headers"])
        async with tenant_context(t["tenant_id"]) as db:
            from src.knowledge.hybrid_retriever import retriever

            hits = await retriever.search("duration of CN-A-2026-015", t["tenant_id"], db, top_k=2)
        assert hits[0].content.startswith("Contract CN-A-2026-015") and hits[0].keyword_hit
