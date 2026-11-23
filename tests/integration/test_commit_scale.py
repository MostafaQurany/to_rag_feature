"""Large commits: windows, background execution, resume after interruption, set-based rollback."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from src.core.config import settings
from src.core.database import tenant_context
from src.main import app
from src.storage.models import Entity
from src.validation import approval_workflow
from tests.integration.test_approval_flow import _auth, _register, _row, _seed_job


def _rows(n: int) -> list[dict[str, Any]]:
    return [_row(f"LN-{i:04d}", amount=str(1000 + i)) for i in range(1, n + 1)]


async def _entity_count(tenant: dict[str, Any], job_id: str | None = None) -> int:
    async with tenant_context(tenant["tenant_id"]) as db:
        q = select(func.count()).select_from(Entity)
        if job_id:
            q = q.where(Entity.import_job_id == job_id)
        return int((await db.execute(q)).scalar_one())


@pytest.mark.asyncio
async def test_commit_in_windows_in_the_background_and_rollback_by_job_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "inline_commit_max_rows", 5)  # 30 rows -> background path
    monkeypatch.setattr(approval_workflow, "COMMIT_WINDOW", 7)  # several windows
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, _rows(30))
        res = await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "COMMITTING"  # validated now, written by the background step

        info = (await client.get(f"/api/v1/projects/jobs/{job}", headers=_auth(t))).json()
        assert info["status"] == "COMMITTED", info
        assert info["commit"]["created"] == 30 and info["commit"]["updated"] == 0
        assert info["commit_progress"]["after_row"] >= 30
        assert await _entity_count(t, job) == 30  # entities carry the job that created them

        again = await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        assert again.json()["already_committed"] is True and await _entity_count(t) == 30  # idempotent

        back = await client.post(f"/api/v1/staging/{job}/rollback", headers=_auth(t))
        assert back.status_code == 200 and back.json()["removed"] == 30
        assert await _entity_count(t) == 0


@pytest.mark.asyncio
async def test_interrupted_commit_resumes_without_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "inline_commit_max_rows", 5)
    monkeypatch.setattr(approval_workflow, "COMMIT_WINDOW", 10)
    real = approval_workflow.apply_window
    calls = {"n": 0}

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated crash in the second window")
        return await real(*args, **kwargs)

    monkeypatch.setattr(approval_workflow, "apply_window", flaky)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, _rows(30))
        await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        info = (await client.get(f"/api/v1/projects/jobs/{job}", headers=_auth(t))).json()
        assert info["status"] == "COMMITTING" and "Approve again" in info["error_message"]
        assert 0 < await _entity_count(t) < 30  # the first window is already stored

        monkeypatch.setattr(approval_workflow, "apply_window", real)
        await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        done = (await client.get(f"/api/v1/projects/jobs/{job}", headers=_auth(t))).json()
        assert done["status"] == "COMMITTED"
        assert done["commit"]["created"] == 30 and done["commit"]["unchanged"] == 0  # counted once, not twice
        assert await _entity_count(t) == 30  # no duplicates after the resume


@pytest.mark.asyncio
async def test_keys_corrected_in_review_are_what_gets_committed() -> None:
    """The stored key hash must follow a reviewer's correction of the key field."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        job = await _seed_job(t, [_row("LN-1"), _row("LN-1", name="Twin")])  # duplicate key: blocked
        blocked = await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        assert blocked.status_code == 409
        rows = (await client.get(f"/api/v1/staging/{job}/records?limit=10", headers=_auth(t))).json()["items"]
        second = next(r for r in rows if r["row_index"] == 2)
        fix = await client.patch(
            f"/api/v1/staging/{job}/records/{second['id']}",
            json={"field_name": "contract_number", "corrected_value": "LN-2"},
            headers=_auth(t),
        )
        assert fix.status_code == 200, fix.text
        ok = await client.post(f"/api/v1/staging/{job}/approve", headers=_auth(t))
        assert ok.status_code == 200 and ok.json()["created"] == 2
