"""The finance scenario pack imported through the API gives exactly the expected answers."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app
from tests.integration.test_end_to_end_excel import _register
from tests.integration.test_finance_pack import _import, _records

_spec = importlib.util.spec_from_file_location(
    "make_finance_pack", Path(__file__).resolve().parents[2] / "scripts" / "make_finance_pack.py"
)
assert _spec and _spec.loader
pack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pack)


@pytest.mark.asyncio
async def test_finance_scenario_pack() -> None:
    exp: dict[str, Any] = pack.EXPECTED
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        assert (await client.post("/api/v1/schemas/packs/finance", headers=h)).status_code == 200
        schemas = {s["name"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}

        for name, (schema, headers, rows) in pack.FILES.items():
            job, _ = await _import(client, h, schemas[schema], name.removesuffix(".xlsx"), pack.xlsx_bytes(headers, rows))
            recs = await _records(client, h, job)
            flags = sorted(
                (e["error_type"], r["row_index"])
                for r in recs.values()
                for e in (r.get("validation_errors") or [])
            )
            assert flags == sorted(exp["import_flags"].get(name, [])), (name, flags)
            for row, values in exp["normalised"].get(name, {}).items():
                for field, value in values.items():
                    assert recs[row]["normalized_payload"][field] == value, (name, row, field)
            approved = await client.post(f"/api/v1/staging/{job}/approve", headers=h)
            assert approved.status_code == 200, (name, approved.text)

        aging = (await client.get(f"/api/v1/finance/aging?as_of={exp['as_of']}", headers=h)).json()
        assert aging["contracts"] == exp["aging"]["contracts"]
        assert aging["outstanding_total"] == exp["aging"]["outstanding_total"]
        assert aging["par30_percent"] == exp["aging"]["par30_percent"]
        got = {b["bucket"]: (b["contracts"], b["overdue"]) for b in aging["buckets"]}
        assert got == exp["aging"]["buckets"]

        for cid, want in exp["customers"].items():
            rec = (await client.get(f"/api/v1/finance/customers/{cid}?as_of={exp['as_of']}", headers=h)).json()
            totals, (contract,) = rec["totals"], rec["contracts"]
            assert totals["paid"] == want["paid"], cid
            assert totals["overdue"] == want["overdue"], cid
            assert totals["outstanding"] == want["outstanding"], cid
            assert contract["days_past_due"] == want["days_past_due"], cid
            for k, v in want.get("cheques", {}).items():
                assert rec["cheques"][k] == v, (cid, k)
            if "also_guarantees" in want:
                assert rec["guarantors"][0]["also_guarantees"] == want["also_guarantees"]
