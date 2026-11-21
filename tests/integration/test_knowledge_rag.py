"""Integration test for Phase 7: pgvector Vector Search & Tenant-Isolated RAG."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from src.core.llm_provider import MockLLMProvider
from src.knowledge.synthesis import synthesizer
from src.main import app


@pytest.mark.asyncio
async def test_pgvector_indexing_and_search():
    # Use deterministic mock synthesizer response for CI/test isolation
    synthesizer.llm = MockLLMProvider("يحق للعميل السداد المبكر [policy.pdf: Page 12]")
    
    unique_suffix = uuid.uuid4().hex[:8]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Register Tenant A
        slug_a = f"company-rag-{unique_suffix}"
        reg_payload = {
            "company_name": "RAG Testing Corp",
            "slug": slug_a,
            "admin_name": "RAG Admin",
            "admin_email": f"rag_{unique_suffix}@corp.com",
            "admin_password": "SecurePassword123!",
        }
        res_a = await ac.post("/api/v1/auth/register-tenant", json=reg_payload)
        assert res_a.status_code == 201
        token_a = res_a.json()["access_token"]
        headers_a = {"Authorization": f"Bearer {token_a}"}

        # 2. Create Job and upload a valid file
        job_res = await ac.post("/api/v1/projects/jobs", json={"title": "Policy Ingestion"}, headers=headers_a)
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
        files = {"file": ("policy.pdf", pdf_bytes, "application/pdf")}
        up_res = await ac.post(
            f"/api/v1/projects/jobs/{job_id}/upload",
            files=files,
            headers=headers_a,
        )
        assert up_res.status_code == 201
        real_file_id = up_res.json()["id"]

        # 3. Index raw policy text into pgvector
        clause_text = (
            "يحق للعميل سداد قيمة التمويل بالكامل قبل انتهاء مدة العقد المحددة "
            "دون تطبيق أي غرامات سداد مبكر وفقاً للائحة البنك المركزي."
        )
        idx_res = await ac.post(
            "/api/v1/knowledge/index-text",
            params={
                "file_id": real_file_id,
                "text_content": clause_text,
                "section_title": "شروط السداد المبكر",
                "page_number": 12,
            },
            headers=headers_a,
        )
        assert idx_res.status_code == 201
        assert idx_res.json()["status"] == "indexed"
        assert idx_res.json()["dimension"] == 1024

        # 4. Search and verify semantic retrieval
        search_res = await ac.post(
            "/api/v1/knowledge/query",
            json={"query": "هل يجوز السداد المبكر وما هي الشروط؟", "top_k": 3},
            headers=headers_a,
        )
        assert search_res.status_code == 200
        search_data = search_res.json()
        assert len(search_data["citations"]) >= 1
        assert search_data["citations"][0]["page_no"] == 12

        # 5. Tenant Isolation in pgvector: Register Tenant B
        slug_b = f"company-rag-b-{unique_suffix}"
        res_b = await ac.post(
            "/api/v1/auth/register-tenant",
            json={
                "company_name": "Tenant B Corp",
                "slug": slug_b,
                "admin_name": "Admin B",
                "admin_email": f"b_{unique_suffix}@corp.com",
                "admin_password": "SecurePassword123!",
            },
        )
        token_b = res_b.json()["access_token"]
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # Tenant B queries pgvector -> Must NOT find Tenant A's policy chunks!
        search_b = await ac.post(
            "/api/v1/knowledge/query",
            json={"query": "هل يجوز السداد المبكر؟", "top_k": 3},
            headers=headers_b,
        )
        assert search_b.status_code == 200
        # No documents found for Tenant B
        assert len(search_b.json()["citations"]) == 0
