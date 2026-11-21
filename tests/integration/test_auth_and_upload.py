"""Integration tests for Phase 1: Authentication, Tenant Isolation & Secure File Upload."""

import io
import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app


@pytest.mark.asyncio
async def test_tenant_registration_and_login():
    unique_suffix = uuid.uuid4().hex[:8]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Register Tenant A
        slug_a = f"company-al-noor-{unique_suffix}"
        reg_payload = {
            "company_name": "Al Noor Finance",
            "slug": slug_a,
            "admin_name": "Ahmed Mohamed",
            "admin_email": f"ahmed_{unique_suffix}@alnoor.com",
            "admin_password": "SecurePassword123!",
        }
        res = await ac.post("/api/v1/auth/register-tenant", json=reg_payload)
        assert res.status_code == 201
        data_a = res.json()
        assert "access_token" in data_a
        assert data_a["tenant_name"] == "Al Noor Finance"

        # 2. Login
        login_payload = {
            "tenant_slug": slug_a,
            "email": f"ahmed_{unique_suffix}@alnoor.com",
            "password": "SecurePassword123!",
        }
        login_res = await ac.post("/api/v1/auth/login", json=login_payload)
        assert login_res.status_code == 200
        token_a = login_res.json()["access_token"]

        # 3. Create Import Job
        headers_a = {"Authorization": f"Bearer {token_a}"}
        job_payload = {"title": "Q1 Contracts Migration", "import_mode": "DELTA"}
        job_res = await ac.post("/api/v1/projects/jobs", json=job_payload, headers=headers_a)
        assert job_res.status_code == 201
        job_a_id = job_res.json()["id"]

        # 4. Upload valid PDF file
        valid_pdf_content = b"%PDF-1.4 Mock PDF content for testing..."
        files_valid = {"file": ("contract.pdf", valid_pdf_content, "application/pdf")}
        upload_res = await ac.post(
            f"/api/v1/projects/jobs/{job_a_id}/upload",
            files=files_valid,
            headers=headers_a,
        )
        assert upload_res.status_code == 201
        upload_data = upload_res.json()
        assert upload_data["quarantine_status"] == "CLEAN"
        assert "sha256_hash" in upload_data

        # 5. Upload fake file (security check: magic byte mismatch)
        fake_pdf_content = b"THIS IS NOT A VALID PDF SIGNATURE"
        files_fake = {"file": ("fake_exploit.pdf", fake_pdf_content, "application/pdf")}
        fake_upload_res = await ac.post(
            f"/api/v1/projects/jobs/{job_a_id}/upload",
            files=files_fake,
            headers=headers_a,
        )
        assert fake_upload_res.status_code == 400
        assert "Security violation" in fake_upload_res.json()["detail"]

        # 6. Tenant Isolation Check: Register Tenant B
        slug_b = f"company-al-amal-{unique_suffix}"
        reg_b_payload = {
            "company_name": "Al Amal Trading",
            "slug": slug_b,
            "admin_name": "Mahmoud Ali",
            "admin_email": f"mahmoud_{unique_suffix}@alamal.com",
            "admin_password": "SecurePassword123!",
        }
        res_b = await ac.post("/api/v1/auth/register-tenant", json=reg_b_payload)
        assert res_b.status_code == 201
        token_b = res_b.json()["access_token"]
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # Tenant B tries to access Tenant A's job -> MUST return 404
        cross_tenant_res = await ac.get(f"/api/v1/projects/jobs/{job_a_id}", headers=headers_b)
        assert cross_tenant_res.status_code == 404
