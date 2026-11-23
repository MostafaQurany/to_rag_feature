"""Review at any size: paging, live counts and set-based bulk actions (no per-row loops, no full lists)."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from src.core.database import tenant_context
from src.main import app
from src.storage.models import EntityCorrection
from tests.integration.test_approval_flow import _auth, _register, _row, _seed_job


def _rows(n: int, bad_every: int = 3) -> list[dict[str, Any]]:
    out = []
    for i in range(1, n + 1):
        out.append(_row(f"LN-{i:04d}", amount="not-a-number" if i % bad_every == 0 else "1000"))
    return out


async def _get(client: AsyncClient, t: dict[str, Any], url: str) -> Any:
    res = await client.get(url, headers=_auth(t))
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.asyncio
async def test_summary_and_keyset_paging_cover_every_row_exactly_once() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, _rows(95))  # 31 invalid (every 3rd), 64 valid

        s = await _get(client, t, f"/api/v1/staging/{job}/summary")
        assert (s["total"], s["valid"], s["critical"], s["excluded"]) == (95, 64, 31, 0)
        assert "finance_amount" in s["columns"] and "contract_number" in s["columns"]

        seen: list[int] = []
        after = None
        pages = 0
        while True:
            url = f"/api/v1/staging/{job}/records?limit=40" + (f"&after_row={after}" if after else "")
            page = await _get(client, t, url)
            assert page["total"] == 95 and len(page["items"]) <= 40
            seen += [r["row_index"] for r in page["items"]]
            pages += 1
            after = page["next_after"]
            if after is None:
                break
        assert pages == 3 and seen == list(range(1, 96))  # ordered, no gaps, no repeats

        bad = await _get(client, t, f"/api/v1/staging/{job}/records?status=CRITICAL_ERROR&limit=200")
        assert bad["total"] == 31 and len(bad["items"]) == 31 and bad["next_after"] is None
        assert all(r["validation_status"] == "CRITICAL_ERROR" for r in bad["items"])
        assert "raw_payload" not in bad["items"][0]  # slim rows

        too_big = await client.get(f"/api/v1/staging/{job}/records?limit=5000", headers=_auth(t))
        assert too_big.status_code == 422  # page size is capped
        bogus = await client.get(f"/api/v1/staging/{job}/records?status=NOPE", headers=_auth(t))
        assert bogus.status_code == 422


@pytest.mark.asyncio
async def test_bulk_exclude_and_restore_are_audited_one_row_per_record() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, _rows(30))  # 10 invalid

        short = await client.post(
            f"/api/v1/staging/{job}/bulk-exclude", json={"status": "CRITICAL_ERROR", "reason": "x"}, headers=_auth(t)
        )
        assert short.status_code == 422  # a reason is mandatory

        done = await client.post(
            f"/api/v1/staging/{job}/bulk-exclude",
            json={"status": "CRITICAL_ERROR", "reason": "bad amounts, left out"},
            headers=_auth(t),
        )
        assert done.status_code == 200 and done.json() == {"affected": 10}
        s = await _get(client, t, f"/api/v1/staging/{job}/summary")
        assert (s["critical"], s["excluded"], s["valid"]) == (0, 10, 20)

        async with tenant_context(t["tenant_id"]) as db:
            audit = (
                await db.execute(
                    select(func.count()).select_from(EntityCorrection).where(EntityCorrection.field_name == "__excluded__")
                )
            ).scalar_one()
        assert audit == 10  # one audit row per excluded record, with the reviewer's reason

        again = await client.post(
            f"/api/v1/staging/{job}/bulk-exclude",
            json={"status": "CRITICAL_ERROR", "reason": "second pass"},
            headers=_auth(t),
        )
        assert again.json() == {"affected": 0}  # nothing left to exclude: idempotent

        back = await client.post(
            f"/api/v1/staging/{job}/bulk-restore", json={"reason": "changed my mind"}, headers=_auth(t)
        )
        assert back.json() == {"affected": 10}
        s2 = await _get(client, t, f"/api/v1/staging/{job}/summary")
        assert (s2["critical"], s2["excluded"], s2["valid"]) == (10, 0, 20)  # back to what validation says


@pytest.mark.asyncio
async def test_another_company_cannot_page_or_bulk_edit_the_job() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        a = await _register(client)
        b = await _register(client)
        job = await _seed_job(a, _rows(6))
        for url in (f"/api/v1/staging/{job}/summary", f"/api/v1/staging/{job}/records"):
            assert (await client.get(url, headers=_auth(b))).status_code == 404
        res = await client.post(
            f"/api/v1/staging/{job}/bulk-exclude", json={"status": "CRITICAL_ERROR", "reason": "intruder"}, headers=_auth(b)
        )
        assert res.status_code == 404
        s = await _get(client, a, f"/api/v1/staging/{job}/summary")
        assert s["excluded"] == 0


@pytest.mark.asyncio
async def test_bulk_restore_handles_a_clean_row_that_was_excluded_by_hand() -> None:
    """A row with no validation errors stores JSON null, not an empty list: restore must not choke on it."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, _rows(6))  # rows 3 and 6 invalid
        clean = (await _get(client, t, f"/api/v1/staging/{job}/records?status=VALID&limit=1"))["items"][0]
        one = await client.post(
            f"/api/v1/staging/{job}/records/{clean['id']}/exclude", json={"reason": "not needed"}, headers=_auth(t)
        )
        assert one.status_code == 200
        back = await client.post(f"/api/v1/staging/{job}/bulk-restore", json={"reason": "undo all"}, headers=_auth(t))
        assert back.status_code == 200 and back.json() == {"affected": 1}
        s = await _get(client, t, f"/api/v1/staging/{job}/summary")
        assert (s["valid"], s["critical"], s["excluded"]) == (4, 2, 0)


@pytest.mark.asyncio
async def test_pipeline_flags_duplicates_in_sql_and_reports_progress() -> None:
    import asyncio
    import io

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Loans"
    ws.append(["contract_number", "customer_name", "finance_amount", "currency"])
    ws.append(["LN-1", "Ahmed", "1000", "EGP"])  # row 2: first of its key
    ws.append(["LN-2", "Sara", "2000", "EGP"])  # row 3
    ws.append(["LN-1", "Other", "9", "EGP"])  # row 4: same key as row 2 -> blocking
    ws.append(["LN-3", "Sara", "2000", "EGP"])  # row 5: same values as row 3, different key -> warning
    ws.append(["LN-4", "Mona", "3000", "EGP"])  # row 6: clean
    buf = io.BytesIO()
    wb.save(buf)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        h = _auth(t)
        loan = next(s for s in (await client.get("/api/v1/schemas", headers=h)).json() if s["name"] == "LoanContract")
        job = (await client.post("/api/v1/projects/jobs", json={"title": "d", "import_mode": "DELTA"}, headers=h)).json()
        up = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("d.xlsx", buf.getvalue(), "application/octet-stream")},
            headers=h,
        )
        assert up.status_code == 201, up.text
        mapping = {c: c for c in ("contract_number", "customer_name", "finance_amount", "currency")}
        started = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/process",
            json={"schema_id": loan["id"], "mapping": mapping, "sheet_name": "Loans"},
            headers=h,
        )
        assert started.status_code == 202, started.text
        for _ in range(100):
            done = (await client.get(f"/api/v1/projects/jobs/{job['id']}", headers=h)).json()
            if done["status"] in ("STAGING", "FAILED"):
                break
            await asyncio.sleep(0.2)
        assert done["status"] == "STAGING", done

        s = await _get(client, t, f"/api/v1/staging/{job['id']}/summary")
        assert (s["total"], s["critical"], s["warning"], s["valid"]) == (5, 1, 1, 3)

        rows = {r["row_index"]: r for r in (await _get(client, t, f"/api/v1/staging/{job['id']}/records?limit=200"))["items"]}
        dup = rows[4]
        assert dup["validation_status"] == "CRITICAL_ERROR"
        assert any(e["error_type"] == "DUPLICATE_KEY" and "same as row 2" in e["message"] for e in dup["validation_errors"])
        maybe = rows[5]
        assert maybe["validation_status"] == "WARNING"
        assert any(e["error_type"] == "POTENTIAL_DUPLICATE" and "row 3" in e["message"] for e in maybe["validation_errors"])
        assert rows[2]["validation_status"] == rows[3]["validation_status"] == "VALID"  # first occurrences stay clean
        assert done["quality"]["total"] == 5 and done["quality"]["critical"] == 1


@pytest.mark.asyncio
async def test_duplicate_groups_are_reported_and_resolved_in_bulk() -> None:
    import asyncio
    import io

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Loans"
    ws.append(["contract_number", "customer_name", "finance_amount", "currency"])
    ws.append(["LN-1", "Ahmed", "1000", "EGP"])  # 2
    ws.append(["LN-1", "Ahmed", "1000", "EGP"])  # 3  exact copy of 2
    ws.append(["LN-1", "Ahmed", "7777", "EGP"])  # 4  same key, different amount
    ws.append(["LN-2", "Sara", "2000", "EGP"])  # 5
    ws.append(["LN-2", "Sara", "2000", "EGP"])  # 6  exact copy of 5
    ws.append(["LN-3", "Mona", "3000", "EGP"])  # 7
    buf = io.BytesIO()
    wb.save(buf)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        h = _auth(t)
        loan = next(s for s in (await client.get("/api/v1/schemas", headers=h)).json() if s["name"] == "LoanContract")
        job = (await client.post("/api/v1/projects/jobs", json={"title": "d", "import_mode": "DELTA"}, headers=h)).json()
        await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("d.xlsx", buf.getvalue(), "application/octet-stream")},
            headers=h,
        )
        mapping = {c: c for c in ("contract_number", "customer_name", "finance_amount", "currency")}
        await client.post(
            f"/api/v1/projects/jobs/{job['id']}/process",
            json={"schema_id": loan["id"], "mapping": mapping, "sheet_name": "Loans"},
            headers=h,
        )
        for _ in range(100):
            if (await client.get(f"/api/v1/projects/jobs/{job['id']}", headers=h)).json()["status"] in ("STAGING", "FAILED"):
                break
            await asyncio.sleep(0.2)
        base = f"/api/v1/staging/{job['id']}"

        rep = await _get(client, t, f"{base}/duplicates")
        assert (rep["groups"], rep["extra_rows"], rep["identical_groups"], rep["conflicting_groups"]) == (2, 3, 1, 1)
        assert "exact copies" in rep["suggestion"]

        # safe pass: only groups whose copies are all equal (LN-2); the conflicting LN-1 group is left for a human
        safe = await client.post(f"{base}/resolve-duplicates", json={"keep": "first", "scope": "identical", "reason": "exact copies"}, headers=h)
        assert safe.json() == {"affected": 1}
        s = await _get(client, t, f"{base}/summary")
        assert s["excluded"] == 1
        assert (await _get(client, t, f"{base}/duplicates"))["groups"] == 1

        # the human decides the latest LN-1 row is right: earlier ones go, the kept row becomes clean
        allr = await client.post(f"{base}/resolve-duplicates", json={"keep": "last", "scope": "all", "reason": "latest is correct"}, headers=h)
        assert allr.json() == {"affected": 2}
        rows = {r["row_index"]: r for r in (await _get(client, t, f"{base}/records?limit=200"))["items"]}
        assert rows[2]["validation_status"] == rows[3]["validation_status"] == "EXCLUDED"
        assert rows[4]["validation_status"] == "VALID" and not rows[4]["validation_errors"]
        assert (await _get(client, t, f"{base}/duplicates"))["groups"] == 0
        assert (await _get(client, t, f"{base}/summary"))["critical"] == 0
