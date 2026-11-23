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
