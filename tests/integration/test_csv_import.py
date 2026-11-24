"""A CSV (Arabic, Windows-1256, ';') through the same import path as a workbook."""

import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app
from tests.integration.test_end_to_end_excel import _register, _wait_for


def _csv_cp1256() -> bytes:
    lines = ["رقم العميل;الاسم;المبلغ", "C-1;أحمد;1500", "", "C-2;منى;250.5", "C-3;سارة;abc"]
    return ("\r\n".join(lines) + "\r\n").encode("cp1256")


@pytest.mark.asyncio
async def test_csv_import_end_to_end() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        job = (await client.post("/api/v1/projects/jobs", json={"title": "csv"}, headers=h)).json()

        bad = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("evil.csv", b"MZ\x90\x00\x03\x00binary", "text/csv")},
            headers=h,
        )
        assert bad.status_code == 400  # binary content renamed to .csv

        up = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("payments.csv", _csv_cp1256(), "text/csv")},
            headers=h,
        )
        assert up.status_code == 201, up.text
        analysis = (await client.get(f"/api/v1/projects/jobs/{job['id']}/analysis", headers=h)).json()
        (table,) = analysis["sheets"]
        assert table["headers"] == ["رقم العميل", "الاسم", "المبلغ"] and table["total_rows"] == 3
        assert table["sheet_name"] == "payments.csv"

        cols = [{"source_column": c, "sample_values": table["column_samples"].get(c, [])} for c in table["headers"]]
        schema = (await client.post("/api/v1/schemas/from-file", json={"name": "Pay", "columns": cols}, headers=h)).json()
        types = {f["field_name"]: f["data_type"] for f in schema["fields"]}
        mapping = dict(zip(table["headers"], [f["field_name"] for f in schema["fields"]], strict=True))
        amount_field = mapping["المبلغ"]
        assert types[amount_field] == "STRING"  # 2 of 3 numbers: mixed, kept as text (with a note)

        started = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/process", json={"schema_id": schema["id"], "mapping": mapping}, headers=h
        )
        assert started.status_code == 202, started.text
        done = await _wait_for(client, h, job["id"], {"STAGING", "FAILED"})
        assert done["status"] == "STAGING", done
        assert done["quality"]["total"] == 3
        page = (await client.get(f"/api/v1/staging/{job['id']}/records?limit=50", headers=h)).json()["items"]
        assert sorted(r["row_index"] for r in page) == [2, 4, 5]  # file line numbers; the blank line is skipped
        full = (await client.get(f"/api/v1/staging/{job['id']}/records/{page[0]['id']}", headers=h)).json()
        assert full["provenance_pointer"]["sheet"] == "payments.csv"
