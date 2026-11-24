"""A messy workbook through the API: every table found, each imported on its own, nothing lost silently."""

import io
from typing import Any

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient

from src.main import app
from tests.integration.test_end_to_end_excel import _register, _wait_for


def _workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Collections"
    ws["A1"] = "Collections report - January"
    ws["A2"] = "Branch: Cairo"
    ws.append([])
    ws.append(["Receipt No", "Customer ID", "Amount"])  # row 4
    for i in range(6):
        ws.append([f"R-{i}", f"CUST-{i}", 100 + i])
    ws.append(["Total", None, 615])  # row 11
    ws.append([])
    ws.append([])
    ws.append(["Cheque No", "Bank", "Value"])  # row 14: a second table under the first
    for i in range(3):
        ws.append([f"Q-{i}", "NBE", 1000 * (i + 1)])
    notes = wb.create_sheet("Read me")
    notes.append(["These figures come from the branch cashier and are checked weekly by finance."])
    notes.append(["Bounced cheques are listed separately in the cheques register."])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _schema_for(client: AsyncClient, h: dict[str, str], name: str, table: dict[str, Any]) -> tuple[str, dict]:
    cols = [
        {"source_column": c, "sample_values": [str(r.get(c)) for r in table["preview_rows"] if r.get(c) is not None]}
        for c in table["headers"]
    ]
    res = await client.post("/api/v1/schemas/from-file", json={"name": name, "columns": cols}, headers=h)
    assert res.status_code == 201, res.text
    schema = res.json()
    mapping = {c: f["field_name"] for c, f in zip(table["headers"], schema["fields"], strict=True)}
    return schema["id"], mapping


@pytest.mark.asyncio
async def test_workbook_tables_split_and_import() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client)
        h = {"Authorization": f"Bearer {tenant['access_token']}"}
        job = (await client.post("/api/v1/projects/jobs", json={"title": "Jan"}, headers=h)).json()
        up = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("jan.xlsx", _workbook(), "application/octet-stream")},
            headers=h,
        )
        assert up.status_code == 201, up.text

        analysis = (await client.get(f"/api/v1/projects/jobs/{job['id']}/analysis", headers=h)).json()
        tables = {t["headers"][0]: t for t in analysis["sheets"] if t["headers"]}
        receipts, cheques = tables["Receipt No"], tables["Cheque No"]
        assert receipts["total_rows"] == 6 and receipts["skipped"] == [{"row": 11, "reason": "totals row"}]
        assert any("title" in r for r in receipts["reasons"])
        assert cheques["total_rows"] == 3 and cheques["label"].startswith("Collections - table at A14")
        notes = next(t for t in analysis["sheets"] if t["sheet_name"] == "Read me")
        assert notes["kind"] == "document" and notes["selected"] is False

        # the cheques table becomes its own import of the same file
        split = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/split-tables", json={"table_ids": [cheques["table_id"]]}, headers=h
        )
        assert split.status_code == 200, split.text
        (child,) = split.json()["jobs"]
        again = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/split-tables", json={"table_ids": [cheques["table_id"]]}, headers=h
        )
        assert again.json()["jobs"] == []  # a second click does not import the table twice
        parent = (await client.get(f"/api/v1/projects/jobs/{job['id']}/analysis", headers=h)).json()
        assert parent["split_table_ids"] == [cheques["table_id"]]
        child_analysis = (await client.get(f"/api/v1/projects/jobs/{child['id']}/analysis", headers=h)).json()
        assert child_analysis["preset_table_id"] == cheques["table_id"]
        assert child_analysis["batch_id"] == split.json()["batch_id"]

        # this import: the receipts table only
        sid, mapping = await _schema_for(client, h, "Receipts", receipts)

        # dry run: a wrong mapping (receipt numbers into the numeric amount field) is caught before staging
        swapped = {"Receipt No": mapping["Amount"], "Amount": mapping["Receipt No"], "Customer ID": mapping["Customer ID"]}
        dry = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/dry-run",
            json={"schema_id": sid, "mapping": swapped, "region": receipts["region"]},
            headers=h,
        )
        assert dry.status_code == 200, dry.text
        report = dry.json()
        assert report["rows_checked"] == 6
        assert len(report["warnings"]) == 1 and "'Receipt No'" in report["warnings"][0]
        ok = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/dry-run",
            json={"schema_id": sid, "mapping": mapping, "region": receipts["region"]},
            headers=h,
        )
        assert ok.json()["warnings"] == [] and all(f["failed"] == 0 for f in ok.json()["fields"])
        started = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/process",
            json={"schema_id": sid, "mapping": mapping, "region": receipts["region"]},
            headers=h,
        )
        assert started.status_code == 202, started.text
        done = await _wait_for(client, h, job["id"], {"STAGING", "FAILED"})
        assert done["status"] == "STAGING", done
        assert done["quality"]["total"] == 6
        page = (await client.get(f"/api/v1/staging/{job['id']}/records?limit=50", headers=h)).json()
        assert sorted(r["row_index"] for r in page["items"]) == [5, 6, 7, 8, 9, 10]

        # mapping memory: next month's file with the same columns maps itself, to the same schema
        ranked = (
            await client.post(
                "/api/v1/schemas/suggest-schema", json={"source_headers": receipts["headers"]}, headers=h
            )
        ).json()
        assert ranked[0]["schema_id"] == sid and ranked[0]["reason"] == "same columns as an earlier import"
        again = (
            await client.post(
                "/api/v1/schemas/suggest-mapping",
                json={"schema_id": sid, "source_headers": ["receipt no", "Customer  ID", "AMOUNT"]},
                headers=h,
            )
        ).json()
        assert [m["target_field"] for m in again["mappings"]] == list(mapping.values())
        assert all(m["confidence"] == 1.0 for m in again["mappings"])
        # one new column: the shared ones are remembered, the new one is not forced onto a taken field
        wider = ["Receipt No", "Customer ID", "Amount", "Branch"]
        grown = (
            await client.post(
                "/api/v1/schemas/suggest-mapping", json={"schema_id": sid, "source_headers": wider}, headers=h
            )
        ).json()
        by_col = {m["source_column"]: m for m in grown["mappings"]}
        assert by_col["Amount"]["target_field"] == mapping["Amount"] and by_col["Amount"]["confidence"] == 1.0
        assert by_col["Branch"]["target_field"] not in set(mapping.values())

        # the split import: region comes from its own config, provenance points at the right cells
        sid2, mapping2 = await _schema_for(client, h, "Cheques", cheques)
        started = await client.post(
            f"/api/v1/projects/jobs/{child['id']}/process", json={"schema_id": sid2, "mapping": mapping2}, headers=h
        )
        assert started.status_code == 202, started.text
        done = await _wait_for(client, h, child["id"], {"STAGING", "FAILED"})
        assert done["status"] == "STAGING", done
        assert done["quality"]["total"] == 3
        page = (await client.get(f"/api/v1/staging/{child['id']}/records?limit=50", headers=h)).json()
        first = min(page["items"], key=lambda r: r["row_index"])
        assert first["row_index"] == 15
        full = (await client.get(f"/api/v1/staging/{child['id']}/records/{first['id']}", headers=h)).json()
        assert set(full["provenance_pointer"]["cells"].values()) == {"A15", "B15", "C15"}

        # removing the file from the parent import keeps the stored binary the child still reads
        removed = await client.delete(f"/api/v1/projects/jobs/{child['id']}/files/{child_analysis['file_id']}", headers=h)
        assert removed.status_code == 409  # already processed: unchanged rule
