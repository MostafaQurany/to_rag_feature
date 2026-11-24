"""Finance pack through the API: schemas installed, Arabic headers mapped, identities protected."""

import io
from typing import Any

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app
from tests.integration.test_end_to_end_excel import _register, _wait_for


def _xlsx(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _import(
    client: AsyncClient, h: dict[str, str], schema: dict[str, Any], title: str, data: bytes
) -> tuple[str, dict[str, Any]]:
    job = (await client.post("/api/v1/projects/jobs", json={"title": title}, headers=h)).json()
    up = await client.post(
        f"/api/v1/projects/jobs/{job['id']}/upload",
        files={"file": (f"{title}.xlsx", data, "application/octet-stream")},
        headers=h,
    )
    assert up.status_code == 201, up.text
    table = (await client.get(f"/api/v1/projects/jobs/{job['id']}/analysis", headers=h)).json()["sheets"][0]
    sug = (
        await client.post(
            "/api/v1/schemas/suggest-mapping",
            json={"schema_id": schema["id"], "source_headers": table["headers"]},
            headers=h,
        )
    ).json()
    mapping = {m["source_column"]: m["target_field"] for m in sug["mappings"] if m["target_field"]}
    res = await client.post(
        f"/api/v1/projects/jobs/{job['id']}/process", json={"schema_id": schema["id"], "mapping": mapping}, headers=h
    )
    assert res.status_code == 202, res.text
    done = await _wait_for(client, h, job["id"], {"STAGING", "FAILED"})
    assert done["status"] == "STAGING", done
    return job["id"], mapping


async def _records(client: AsyncClient, h: dict[str, str], job_id: str) -> dict[int, dict[str, Any]]:
    page = (await client.get(f"/api/v1/staging/{job_id}/records?limit=200", headers=h)).json()["items"]
    out = {}
    for r in page:
        out[r["row_index"]] = (await client.get(f"/api/v1/staging/{job_id}/records/{r['id']}", headers=h)).json()
    return out


@pytest.mark.asyncio
async def test_finance_pack_customers_and_identity_conflicts() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        installed = (await client.post("/api/v1/schemas/packs/finance", headers=h)).json()
        assert set(installed["created"]) >= {"FinCustomer", "FinContract", "FinPayment", "FinCheque"}
        again = (await client.post("/api/v1/schemas/packs/finance", headers=h)).json()
        assert again["created"] == [] and "FinCustomer" in again["already_present"]
        schemas = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}

        # customers with Arabic headers, Arabic digits and phone forms
        first = _xlsx(
            ["رقم العميل", "الاسم بالكامل", "الرقم القومي", "الموبايل"],
            [
                ["C-1", "أحمد علي", "29001011234567", "+20 100 123 4567"],
                ["C-2", "منى حسن", "٢٩٥٠٥٠٥٢١٠٠٠٢٢", "1112223334"],
            ],
        )
        job1, mapping = await _import(client, h, schemas["FinCustomer"], "customers_jan", first)
        assert mapping == {
            "رقم العميل": "customer_id",
            "الاسم بالكامل": "full_name",
            "الرقم القومي": "national_id",
            "الموبايل": "mobile",
        }
        recs = await _records(client, h, job1)
        assert recs[2]["normalized_payload"]["mobile"] == "01001234567"
        assert recs[3]["normalized_payload"]["national_id"] == "29505052100022"
        assert all(r["validation_status"] == "VALID" for r in recs.values())
        assert (await client.post(f"/api/v1/staging/{job1}/approve", headers=h)).status_code == 200

        # next month: C-1 now carries another person's national ID; C-9 is Mona again under a new ID
        second = _xlsx(
            ["رقم العميل", "الاسم بالكامل", "الرقم القومي", "الموبايل"],
            [
                ["C-1", "محمود سعيد", "28512121400019", "01001234567"],
                ["C-9", "منى حسن", "29505052100022", "01112223334"],
                ["C-2", "منى حسن", "29505052100022", "01112223335"],  # same person, new phone: a normal update
            ],
        )
        job2, _ = await _import(client, h, schemas["FinCustomer"], "customers_feb", second)
        recs = await _records(client, h, job2)
        conflict = recs[2]
        assert conflict["validation_status"] == "CRITICAL_ERROR"
        err = next(e for e in conflict["validation_errors"] if e["error_type"] == "IDENTITY_CONFLICT")
        assert "4567" in err["message"] and "0019" in err["message"]
        assert "29001011234567" not in str(err)  # only the last digits are shown
        same_person = recs[3]
        assert same_person["validation_status"] == "WARNING"
        assert [e["error_type"] for e in same_person["validation_errors"]] == ["POSSIBLE_SAME_PERSON"]
        # C-2 itself is an ordinary update, but in this file Mona also appears as C-9 (row 3): said on both rows
        assert [e["error_type"] for e in recs[4]["validation_errors"]] == ["POSSIBLE_SAME_PERSON"]
        assert "row 3" in recs[4]["validation_errors"][0]["message"]

        # the reviewer gives the conflicting row its own new ID: the conflict is settled
        fixed = await client.patch(
            f"/api/v1/staging/{job2}/records/{conflict['id']}",
            json={"field_name": "customer_id", "corrected_value": "C-10", "reason": "different person"},
            headers=h,
        )
        assert fixed.status_code == 200, fixed.text
        assert fixed.json()["validation_status"] == "VALID"


@pytest.mark.asyncio
async def test_cheque_statuses_are_normalised_or_flagged() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        await client.post("/api/v1/schemas/packs/finance", headers=h)
        schemas = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        cust = _xlsx(["رقم العميل", "الاسم بالكامل"], [["C-1", "أحمد"]])
        j, _ = await _import(client, h, schemas["FinCustomer"], "c", cust)
        assert (await client.post(f"/api/v1/staging/{j}/approve", headers=h)).status_code == 200
        contracts = _xlsx(["رقم العقد", "رقم العميل", "أصل التمويل"], [["CN-1", "C-1", 50000]])
        j, _ = await _import(client, h, schemas["FinContract"], "k", contracts)
        assert (await client.post(f"/api/v1/staging/{j}/approve", headers=h)).status_code == 200

        cheques = _xlsx(
            ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "حالة الشيك"],
            [
                ["100200", "NBE", 2500, "2026-03-01", "CN-1", "مرتد"],
                ["100201", "NBE", 2500, "2026-04-01", "CN-1", "تحت التحصيل"],
                ["100202", "NBE", 2500, "2026-05-01", "CN-1", "حاجة مش مفهومة"],
                ["100200", "CIB", 2500, "2026-03-01", "CN-1", "محصل"],  # same number, other bank: another cheque
            ],
        )
        job, mapping = await _import(client, h, schemas["FinCheque"], "cheques", cheques)
        assert mapping["حالة الشيك"] == "status" and mapping["قيمة الشيك"] == "amount"
        recs = await _records(client, h, job)
        assert recs[2]["normalized_payload"]["status"] == "bounced"
        assert recs[3]["normalized_payload"]["status"] == "in_collection"
        assert recs[4]["validation_status"] == "CRITICAL_ERROR"
        assert recs[4]["validation_errors"][0]["error_type"] == "UNKNOWN_VALUE"
        assert recs[5]["validation_status"] == "VALID"  # not a duplicate of row 2
