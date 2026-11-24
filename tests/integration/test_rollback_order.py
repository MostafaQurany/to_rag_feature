"""An import that a later import built on cannot be rolled back until the later one is."""

import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app
from tests.integration.test_end_to_end_excel import _register
from tests.integration.test_finance_pack import _import, _xlsx


@pytest.mark.asyncio
async def test_rollback_requires_later_imports_first() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        await client.post("/api/v1/schemas/packs/finance", headers=h)
        sc = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        heads = ["رقم العميل", "الاسم بالكامل"]

        first, _ = await _import(client, h, sc["FinCustomer"], "jan", _xlsx(heads, [["C-1", "أحمد"], ["C-2", "منى"]]))
        assert (await client.post(f"/api/v1/staging/{first}/approve", headers=h)).status_code == 200
        second, _ = await _import(client, h, sc["FinCustomer"], "feb", _xlsx(heads, [["C-1", "أحمد علي"]]))
        assert (await client.post(f"/api/v1/staging/{second}/approve", headers=h)).status_code == 200

        blocked = await client.post(f"/api/v1/staging/{first}/rollback", headers=h)
        assert blocked.status_code == 409 and "Roll that import back first" in blocked.text
        assert (await client.post(f"/api/v1/staging/{second}/rollback", headers=h)).status_code == 200
        ok = await client.post(f"/api/v1/staging/{first}/rollback", headers=h)
        assert ok.status_code == 200, ok.text
        assert ok.json()["removed"] == 2
