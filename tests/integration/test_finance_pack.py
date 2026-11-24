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


async def _approved(client: AsyncClient, h: dict[str, str], schema: dict[str, Any], title: str, data: bytes) -> None:
    job, _ = await _import(client, h, schema, title, data)
    res = await client.post(f"/api/v1/staging/{job}/approve", headers=h)
    assert res.status_code == 200, res.text


def _types(rec: dict[str, Any]) -> set[str]:
    return {e["error_type"] for e in rec.get("validation_errors") or []}


@pytest.mark.asyncio
async def test_replacement_accepted_and_ids_written_differently_are_linked() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        await client.post("/api/v1/schemas/packs/finance", headers=h)
        sc = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        heads = ["رقم العميل", "الاسم بالكامل", "الرقم القومي"]
        await _approved(client, h, sc["FinCustomer"], "c1", _xlsx(heads, [["C-1", "أحمد", "29001011234567"]]))

        job, _ = await _import(client, h, sc["FinCustomer"], "c2", _xlsx(heads, [["C-1", "محمود", "28512121400019"]]))
        rec = next(iter((await _records(client, h, job)).values()))
        assert "IDENTITY_CONFLICT" in _types(rec)
        ok = await client.post(
            f"/api/v1/staging/{job}/records/{rec['id']}/accept-identity",
            json={"reason": "C-1 was reassigned by the branch"},
            headers=h,
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["validation_status"] == "VALID"
        assert (await client.post(f"/api/v1/staging/{job}/approve", headers=h)).status_code == 200

        contracts = _xlsx(
            ["رقم العقد", "رقم العميل", "أصل التمويل"],
            [["CN-1", "c 001", 1000], ["CN-2", "C-2", 1000]],  # c 001 = C-1 written differently; C-2 does not exist
        )
        job, _ = await _import(client, h, sc["FinContract"], "k", contracts)
        recs = await _records(client, h, job)
        assert recs[2]["validation_status"] == "WARNING"
        assert recs[2]["normalized_payload"]["customer_id"] == "C-1"
        assert recs[2]["raw_payload"]["رقم العميل"] == "c 001"  # the file's own value is kept
        assert _types(recs[2]) == {"REFERENCE_NORMALISED"}
        assert recs[3]["validation_status"] == "CRITICAL_ERROR" and _types(recs[3]) == {"UNKNOWN_REFERENCE"}


@pytest.mark.asyncio
async def test_customer_record_and_aging() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        await client.post("/api/v1/schemas/packs/finance", headers=h)
        sc = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        await _approved(
            client, h, sc["FinCustomer"], "c",
            _xlsx(
                ["رقم العميل", "الاسم بالكامل", "الرقم القومي", "الموبايل"],
                [["C-1", "أحمد", "29001011234567", "01001234567"], ["C-2", "منى", "29505052100022", None]],
            ),
        )
        await _approved(
            client, h, sc["FinContract"], "k",
            _xlsx(["رقم العقد", "رقم العميل", "أصل التمويل"], [["CN-1", "C-1", 3000], ["CN-9", "C-2", 5000]]),
        )
        await _approved(
            client, h, sc["FinInstallment"], "s",
            _xlsx(
                ["كود القسط", "رقم العقد", "رقم القسط", "تاريخ الاستحقاق", "قيمة القسط"],
                [
                    ["CN-1/1", "CN-1", 1, "2026-01-01", 1000],
                    ["CN-1/2", "CN-1", 2, "2026-02-01", 1000],
                    ["CN-1/3", "CN-1", 3, "2026-03-01", 1000],
                ],
            ),
        )
        await _approved(
            client, h, sc["FinPayment"], "p",
            _xlsx(
                ["رقم الإيصال", "رقم العقد", "تاريخ السداد", "المبلغ"],
                [["R-1", "CN-1", "2026-01-05", 1000], ["R-2", "CN-1", "2026-02-10", 500]],
            ),
        )
        await _approved(
            client, h, sc["FinGuarantor"], "g",
            _xlsx(
                ["رقم الضامن", "رقم العقد", "الاسم بالكامل", "الرقم القومي"],
                [["G-1", "CN-1", "سعيد", "28512121400019"], ["G-2", "CN-9", "سعيد", "28512121400019"]],
            ),
        )
        await _approved(
            client, h, sc["FinCheque"], "q",
            _xlsx(
                ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "حالة الشيك"],
                [["700", "NBE", 1000, "2026-02-01", "CN-1", "مرتد"]],
            ),
        )

        res = await client.get("/api/v1/finance/customers/C-1?as_of=2026-03-20", headers=h)
        assert res.status_code == 200, res.text
        rec = res.json()
        (cn1,) = rec["contracts"]
        assert cn1["contract_number"] == "CN-1"
        assert (cn1["due_to_date"], cn1["paid"], cn1["overdue"], cn1["outstanding"]) == (
            "3000.00", "1500.00", "1500.00", "1500.00"
        )
        assert cn1["days_past_due"] == 47  # installment 2 (1 Feb) is the oldest not fully paid
        assert rec["customer"]["national_id"] == "29001011234567"  # admin sees it in full
        assert rec["cheques"]["bounced_now"] == 1 and rec["cheques"]["bounced_amount_now"] == "1000.00"
        (g,) = rec["guarantors"]
        assert g["also_guarantees"] == ["CN-9"]  # the same guarantor backs another customer's contract

        early = (await client.get("/api/v1/finance/customers/C-1?as_of=2026-01-10", headers=h)).json()
        assert early["contracts"][0]["overdue"] == "0.00" and early["contracts"][0]["days_past_due"] == 0

        agg = (await client.get("/api/v1/finance/aging?as_of=2026-03-20", headers=h)).json()
        by = {b["bucket"]: b for b in agg["buckets"]}
        assert by["31-60"]["contracts"] == 1 and by["31-60"]["overdue"] == "1500.00"
        assert agg["contracts_without_schedule"] == 1  # CN-9: no schedule, so no invented figures
        assert agg["par30_percent"] == "100.00"
        missing = await client.get("/api/v1/finance/customers/NOPE", headers=h)
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_money_checks_flag_payments_and_cheques() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        await client.post("/api/v1/schemas/packs/finance", headers=h)
        sc = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        await _approved(client, h, sc["FinCustomer"], "c", _xlsx(["رقم العميل", "الاسم بالكامل"], [["C-1", "أحمد"]]))
        await _approved(
            client, h, sc["FinContract"], "k",
            _xlsx(
                ["رقم العقد", "رقم العميل", "أصل التمويل", "تاريخ البداية", "تاريخ النهاية"],
                [["CN-1", "C-1", 2000, "2026-01-01", "2026-03-31"]],
            ),
        )
        await _approved(
            client, h, sc["FinInstallment"], "s",
            _xlsx(
                ["كود القسط", "رقم العقد", "رقم القسط", "تاريخ الاستحقاق", "قيمة القسط"],
                [["CN-1/1", "CN-1", 1, "2026-02-01", 1000], ["CN-1/2", "CN-1", 2, "2026-03-01", 1000]],
            ),
        )

        payments = _xlsx(
            ["رقم الإيصال", "رقم العقد", "تاريخ السداد", "المبلغ"],
            [
                ["R-1", "CN-1", "2025-12-20", 900],  # before the contract started
                ["R-2", "CN-1", "2026-02-01", 1000],
                ["R-3", "CN-1", "2026-03-01", 500],  # 2,400 paid against a 2,000 schedule
            ],
        )
        job, _ = await _import(client, h, sc["FinPayment"], "p", payments)
        recs = await _records(client, h, job)
        assert "PAYMENT_BEFORE_START" in _types(recs[2])
        assert all("OVERPAID_CONTRACT" in _types(r) for r in recs.values())
        over = next(e for e in recs[3]["validation_errors"] if e["error_type"] == "OVERPAID_CONTRACT")
        assert "2400" in over["message"] and "2000" in over["message"]
        assert all(r["validation_status"] == "WARNING" for r in recs.values())  # for review, not blocking

        cheques = _xlsx(
            ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "رقم القسط", "حالة الشيك"],
            [
                ["500", "NBE", 1000, "2026-02-01", "CN-1", 1, "محصل"],
                ["501", "NBE", 900, "2026-03-01", "CN-1", 2, "تحت التحصيل"],  # installment 2 is 1,000
                ["502", "NBE", 1000, "2026-05-01", "CN-1", None, "مستلم"],  # after the contract ends
            ],
        )
        job, _ = await _import(client, h, sc["FinCheque"], "q1", cheques)
        recs = await _records(client, h, job)
        assert recs[2]["validation_status"] == "VALID"
        assert "CHEQUE_AMOUNT_MISMATCH" in _types(recs[3])
        assert "CHEQUE_AFTER_CONTRACT_END" in _types(recs[4])
        assert (await client.post(f"/api/v1/staging/{job}/approve", headers=h)).status_code == 200

        # the cleared cheque 500 shows up again as "in collection" in a later file
        again = _xlsx(
            ["رقم الشيك", "البنك", "قيمة الشيك", "تاريخ الاستحقاق", "رقم العقد", "حالة الشيك"],
            [["500", "NBE", 1000, "2026-02-01", "CN-1", "تحت التحصيل"]],
        )
        job, _ = await _import(client, h, sc["FinCheque"], "q2", again)
        recs = await _records(client, h, job)
        assert "STATUS_BACKWARDS" in _types(recs[2])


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
