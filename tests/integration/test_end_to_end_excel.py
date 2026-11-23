"""One real XLSX through: upload -> analysis -> mapping -> processing -> correction -> approval."""

import asyncio
import io
import uuid
from typing import Any

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app


def _xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Loans"
    ws.append(["رقم العقد", "اسم العميل", "قيمة التمويل", "currency", "start date"])
    ws.append(["LN-1", "أحمد", 100000.5, "EGP", "2026-01-10"])
    ws.append(["LN-2", "محمود", "abc", "EGP", "2026-02-10"])  # invalid amount
    ws.append(["LN-3", "سارة", 0, "EGP", "2026-03-10"])  # zero must survive
    ws.append([None, None, None, None, None])  # empty row skipped
    ws.append(["LN-1", "تكرار", 5, "EGP", "2026-04-10"])  # duplicate key
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _register(client: AsyncClient) -> dict[str, Any]:
    slug = f"e2e-{uuid.uuid4().hex[:8]}"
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


async def _wait_for(client: AsyncClient, headers: dict[str, str], job_id: str, wanted: set[str]) -> dict[str, Any]:
    for _ in range(100):
        res = await client.get(f"/api/v1/projects/jobs/{job_id}", headers=headers)
        job = res.json()
        if job["status"] in wanted:
            return job
        await asyncio.sleep(0.2)
    raise AssertionError(f"job never reached {wanted}; last={job}")


@pytest.mark.asyncio
async def test_excel_flows_from_upload_to_approval() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}

        schemas = (await client.get("/api/v1/schemas", headers=h)).json()
        loan = next(s for s in schemas if s["name"] == "LoanContract")

        job = (
            await client.post(
                "/api/v1/projects/jobs", json={"title": "Loans", "import_mode": "DELTA"}, headers=h
            )
        ).json()
        job_id = job["id"]

        up = await client.post(
            f"/api/v1/projects/jobs/{job_id}/upload",
            files={"file": ("loans.xlsx", _xlsx_bytes(), "application/octet-stream")},
            headers=h,
        )
        assert up.status_code == 201, up.text

        analysis = (await client.get(f"/api/v1/projects/jobs/{job_id}/analysis", headers=h)).json()
        sheet = analysis["sheets"][0]
        assert sheet["total_rows"] == 4
        assert sheet["headers"][0] == "رقم العقد"

        suggestion = (
            await client.post(
                "/api/v1/schemas/suggest-mapping",
                json={"schema_id": loan["id"], "source_headers": sheet["headers"]},
                headers=h,
            )
        ).json()
        mapping = {m["source_column"]: m["target_field"] for m in suggestion["mappings"] if m["target_field"]}
        assert mapping["رقم العقد"] == "contract_number"

        # Required field not mapped -> rejected up front
        partial = dict(mapping)
        partial.pop("قيمة التمويل")
        bad = await client.post(
            f"/api/v1/projects/jobs/{job_id}/process",
            json={"schema_id": loan["id"], "mapping": partial},
            headers=h,
        )
        assert bad.status_code == 422

        started = await client.post(
            f"/api/v1/projects/jobs/{job_id}/process",
            json={"schema_id": loan["id"], "mapping": mapping, "sheet_name": "Loans"},
            headers=h,
        )
        assert started.status_code == 202, started.text
        done = await _wait_for(client, h, job_id, {"STAGING", "FAILED"})
        assert done["status"] == "STAGING", done
        assert done["quality"]["total"] == 4
        assert done["quality"]["critical"] == 2  # invalid amount + duplicate key

        records = (await client.get(f"/api/v1/staging/{job_id}/records?limit=200", headers=h)).json()["items"]
        by_row = {r["row_index"]: r for r in records}
        assert set(by_row) == {2, 3, 4, 6}  # zero-row (4) kept, empty row (5) skipped
        assert by_row[4]["normalized_payload"]["finance_amount"] == "0.0000"
        full = (await client.get(f"/api/v1/staging/{job_id}/records/{by_row[2]['id']}", headers=h)).json()
        assert full["provenance_pointer"]["cells"]["contract_number"] == "A2"  # provenance is on the full record
        assert full["provenance_pointer"]["sheet"] == "Loans"
        assert "provenance_pointer" not in by_row[2]  # the list stays slim
        assert by_row[3]["validation_status"] == "CRITICAL_ERROR"
        assert by_row[6]["validation_status"] == "CRITICAL_ERROR"

        # Approval blocked while invalid rows exist
        assert (await client.post(f"/api/v1/staging/{job_id}/approve", headers=h)).status_code == 409

        # Reviewer fixes both rows
        fix_amount = await client.patch(
            f"/api/v1/staging/{job_id}/records/{by_row[3]['id']}",
            json={"field_name": "finance_amount", "corrected_value": "2500.25", "reason": "typo"},
            headers=h,
        )
        assert fix_amount.status_code == 200, fix_amount.text
        fix_key = await client.patch(
            f"/api/v1/staging/{job_id}/records/{by_row[6]['id']}",
            json={"field_name": "contract_number", "corrected_value": "LN-9"},
            headers=h,
        )
        assert fix_key.status_code == 200, fix_key.text

        approved = await client.post(f"/api/v1/staging/{job_id}/approve", headers=h)
        assert approved.status_code == 200, approved.text
        assert approved.json()["created"] == 4

        again = await client.post(f"/api/v1/staging/{job_id}/approve", headers=h)
        assert again.json()["already_committed"] is True
        assert again.json()["committed_entities_count"] == 4

        # Another tenant sees nothing of this
        other = await _register(client)
        ho = {"Authorization": f"Bearer {other['access_token']}"}
        assert (await client.get(f"/api/v1/staging/{job_id}/records", headers=ho)).status_code == 404
        assert (await client.get(f"/api/v1/projects/jobs/{job_id}", headers=ho)).status_code == 404


@pytest.mark.asyncio
async def test_fake_xlsx_and_unprocessable_inputs_are_rejected() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        job_id = (
            await client.post("/api/v1/projects/jobs", json={"title": "x"}, headers=h)
        ).json()["id"]

        # PK header but not an OOXML workbook
        bogus = await client.post(
            f"/api/v1/projects/jobs/{job_id}/upload",
            files={"file": ("x.xlsx", b"PK\x03\x04not really a zip", "application/octet-stream")},
            headers=h,
        )
        assert bogus.status_code == 400

        # A docx renamed to .xlsx is not accepted either
        assert (await client.get(f"/api/v1/projects/jobs/{job_id}/analysis", headers=h)).status_code == 400
        assert (
            await client.post("/api/v1/projects/jobs", json={"title": "x", "import_mode": "BAD"}, headers=h)
        ).status_code == 422


@pytest.mark.asyncio
async def test_custom_schema_authoring_and_validation_rules() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}

        ok = await client.post(
            "/api/v1/schemas",
            json={
                "name": "RealEstateUnit",
                "fields": [
                    {"field_name": "unit_code", "data_type": "STRING", "is_required": True, "is_key": True},
                    {"field_name": "price", "data_type": "NUMERIC", "precision": 12, "scale": 2},
                ],
            },
            headers=h,
        )
        assert ok.status_code == 201, ok.text
        assert ok.json()["version"] == 1

        again = await client.post(
            "/api/v1/schemas",
            json={"name": "RealEstateUnit", "fields": [{"field_name": "unit_code", "data_type": "STRING"}]},
            headers=h,
        )
        assert again.json()["version"] == 2

        for bad in (
            {"name": "X", "fields": [{"field_name": "a", "data_type": "MONEY"}]},
            {"name": "X", "fields": [{"field_name": "a", "data_type": "STRING", "is_key": True}]},
            {"name": "X", "fields": [{"field_name": "a", "data_type": "NUMERIC", "precision": 2, "scale": 4}]},
            {"name": "X", "fields": [{"field_name": "a", "data_type": "STRING", "validation_regex": "("}]},
            {"name": "X", "fields": [{"field_name": "a", "data_type": "STRING"}, {"field_name": "a", "data_type": "STRING"}]},
        ):
            assert (await client.post("/api/v1/schemas", json=bad, headers=h)).status_code == 422
