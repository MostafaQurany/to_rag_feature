"""Columns with no schema field get fields created automatically; a wrongly added file can be removed."""

import base64
import io
import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook

from src.core.database import tenant_context
from src.main import app
from src.storage.models import Entity


async def _register(client: AsyncClient) -> dict[str, str]:
    slug = f"af-{uuid.uuid4().hex[:8]}"
    res = await client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": slug,
            "slug": slug,
            "admin_name": "Admin",
            "admin_email": f"a@{slug}.com",
            "admin_password": "SecurePassword123!",
        },
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _tenant_of(h: dict[str, str]) -> str:
    payload = h["Authorization"].split()[1].split(".")[1]
    return str(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["tenant_id"])


async def _add_customer(h: dict[str, str], schema_id: str, key: str) -> None:
    """One approved Customer record (as a committed import would leave it)."""
    tenant = _tenant_of(h)
    async with tenant_context(tenant) as db:
        db.add(
            Entity(
                tenant_id=uuid.UUID(tenant),
                schema_id=uuid.UUID(schema_id),
                external_key=key,
                attributes={"customer_id": key},
                raw_source_values={"customer_id": key},
                provenance_summary={},
            )
        )


@pytest.mark.asyncio
async def test_extend_schema_and_create_schema_from_file() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await _register(client)
        base = await client.post(
            "/api/v1/schemas",
            json={"name": "Cust", "fields": [{"field_name": "customer_id", "data_type": "STRING"}]},
            headers=h,
        )
        sid = base.json()["id"]
        res = await client.post(
            f"/api/v1/schemas/{sid}/extend",
            json={
                "columns": [
                    {"source_column": "Principal (EGP)", "sample_values": ["100.50", "20"]},
                    {"source_column": "Customer Id", "sample_values": ["a"]},
                    {"source_column": "الاسم", "sample_values": ["ليلى"]},
                ]
            },
            headers=h,
        )
        assert res.status_code == 201, res.text
        made = {c["source_column"]: c for c in res.json()}
        assert made["Principal (EGP)"]["field_name"] == "principal_egp"
        assert made["Principal (EGP)"]["data_type"] == "NUMERIC"
        assert made["Customer Id"]["field_name"] == "customer_id"  # the column IS that field: reused, not duplicated
        assert made["الاسم"]["field_name"] == "column_3"
        listed = {s["id"]: s for s in (await client.get("/api/v1/schemas", headers=h)).json()}
        assert {f["field_name"] for f in listed[sid]["fields"]} >= {"customer_id", "principal_egp", "column_3"}
        assert all(not f["is_required"] for f in listed[sid]["fields"] if f["field_name"] != "customer_id")

        scratch = await client.post(
            "/api/v1/schemas/from-file",
            json={"name": "Loans file", "columns": [{"source_column": "Loan Ref", "sample_values": ["L1"]}]},
            headers=h,
        )
        assert scratch.status_code == 201, scratch.text
        assert [f["field_name"] for f in scratch.json()["fields"]] == ["loan_ref"]

        ranked = await client.post(
            "/api/v1/schemas/suggest-schema",
            json={"source_headers": ["Loan Ref", "Customer ID"]},
            headers=h,
        )
        # the file-derived schema only competes when the file is essentially that sheet (<80% overlap here)
        assert ranked.status_code == 200 and [r["schema_name"] for r in ranked.json()] == ["Cust"]


@pytest.mark.asyncio
async def test_wrongly_added_file_can_be_removed_before_processing() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await _register(client)
        job = (await client.post("/api/v1/projects/jobs", json={"title": "t", "import_mode": "DELTA"}, headers=h)).json()
        wb = Workbook()
        wb.active.append(["a", "b"])
        buf = io.BytesIO()
        wb.save(buf)
        up = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("x.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=h,
        )
        assert up.status_code == 201, up.text
        gone = await client.delete(f"/api/v1/projects/jobs/{job['id']}/files/{up.json()['id']}", headers=h)
        assert gone.status_code == 200
        after = (await client.get(f"/api/v1/projects/jobs/{job['id']}", headers=h)).json()
        assert after["files"] == []
        again = await client.delete(f"/api/v1/projects/jobs/{job['id']}/files/{up.json()['id']}", headers=h)
        assert again.status_code == 404


@pytest.mark.asyncio
async def test_suggest_and_apply_rules_then_validation_uses_them() -> None:
    from src.validation.deterministic import deterministic_validator  # noqa: F401  (rules are enforced there)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await _register(client)
        customer = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Customer",
                    "fields": [
                        {"field_name": "customer_id", "data_type": "STRING", "is_key": True, "is_required": True}
                    ],
                },
                headers=h,
            )
        ).json()
        loan = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Loan",
                    "fields": [
                        {"field_name": "loan_id", "data_type": "STRING"},
                        {"field_name": "customer_id", "data_type": "STRING"},
                        {"field_name": "finance_amount", "data_type": "NUMERIC"},
                        {"field_name": "duration_months", "data_type": "INTEGER"},
                    ],
                },
                headers=h,
            )
        ).json()
        names = {"field_names": ["loan_id", "customer_id", "finance_amount", "duration_months"]}
        # Customer has no records yet: linking to it would block every loan row, so it is not proposed
        early = await client.post(f"/api/v1/schemas/{loan['id']}/suggest-rules", json=names, headers=h)
        assert "customer_id" not in {s["field_name"] for s in early.json()}
        await _add_customer(h, customer["id"], "C-1")
        sug = await client.post(f"/api/v1/schemas/{loan['id']}/suggest-rules", json=names, headers=h)
        assert sug.status_code == 200, sug.text
        by = {s["field_name"]: s for s in sug.json()}
        assert set(by) == {"customer_id", "finance_amount", "duration_months"}
        assert by["customer_id"]["changes"]["references_schema"] == "Customer"
        assert by["duration_months"]["changes"] == {"min_value": "0"}

        rules = [{"field_name": n, **s["changes"]} for n, s in by.items()]
        applied = await client.post(f"/api/v1/schemas/{loan['id']}/apply-rules", json={"rules": rules}, headers=h)
        assert applied.status_code == 200 and applied.json()["applied"] == 3, applied.text
        fields = {
            f["field_name"]: f
            for s in (await client.get("/api/v1/schemas", headers=h)).json()
            if s["id"] == loan["id"]
            for f in s["fields"]
        }
        assert fields["finance_amount"]["scale"] == 2 and fields["finance_amount"]["min_value"] == "0"
        assert fields["customer_id"]["references_schema"] == "Customer"
        # nothing left to suggest once applied
        again = await client.post(
            f"/api/v1/schemas/{loan['id']}/suggest-rules", json={"field_names": list(fields)}, headers=h
        )
        assert again.json() == []
        bad = await client.post(
            f"/api/v1/schemas/{loan['id']}/apply-rules",
            json={"rules": [{"field_name": "loan_id", "min_value": "0"}]},
            headers=h,
        )
        assert bad.status_code == 422  # min_value on a text field


@pytest.mark.asyncio
async def test_foreign_key_columns_are_detected_from_data_and_linked() -> None:
    from src.core.database import tenant_context
    from src.storage.models import Entity

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        slug = f"fk-{uuid.uuid4().hex[:8]}"
        reg = (
            await client.post(
                "/api/v1/auth/register-tenant",
                json={
                    "company_name": slug,
                    "slug": slug,
                    "admin_name": "Admin",
                    "admin_email": f"a@{slug}.com",
                    "admin_password": "SecurePassword123!",
                },
            )
        ).json()
        h = {"Authorization": f"Bearer {reg['access_token']}"}
        cust = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Customer",
                    "fields": [
                        {"field_name": "customer_id", "data_type": "STRING", "is_key": True, "is_required": True}
                    ],
                },
                headers=h,
            )
        ).json()
        loan = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Loan",
                    "fields": [
                        {"field_name": "loan_id", "data_type": "STRING"},
                        {"field_name": "customer_name", "data_type": "STRING"},
                    ],
                },
                headers=h,
            )
        ).json()
    async with tenant_context(reg["tenant_id"]) as db:
        for i in (1, 2, 3):
            db.add(
                Entity(
                    tenant_id=uuid.UUID(reg["tenant_id"]),
                    schema_id=uuid.UUID(cust["id"]),
                    external_key=f"CUST-00{i}",
                    attributes={"customer_id": f"CUST-00{i}"},
                    raw_source_values={},
                    provenance_summary={},
                    version=1,
                    is_current=True,
                )
            )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        rows = [
            {"Loan Ref": "L1", "Borrower Key": "CUST-001", "Ghost": "X-1"},
            {"Loan Ref": "L2", "Borrower Key": "CUST-002", "Ghost": "X-2"},
        ]
        res = await client.post(
            "/api/v1/schemas/suggest-mapping",
            json={"schema_id": loan["id"], "source_headers": ["Loan Ref", "Borrower Key", "Ghost"], "sample_rows": rows},
            headers=h,
        )
        assert res.status_code == 200, res.text
        by = {m["source_column"]: m for m in res.json()["mappings"]}
        assert by["Borrower Key"]["references_schema"] == "Customer"
        assert by["Borrower Key"]["references_field"] == "customer_id"
        assert by["Borrower Key"]["target_field"] is None  # not guessed as customer_name
        assert by["Ghost"]["references_schema"] is None  # values unknown to any key -> never linked

        made = await client.post(
            f"/api/v1/schemas/{loan['id']}/extend",
            json={
                "columns": [
                    {
                        "source_column": "Borrower Key",
                        "sample_values": ["CUST-001"],
                        "references_schema": "Customer",
                        "references_field": "customer_id",
                    }
                ]
            },
            headers=h,
        )
        assert made.status_code == 201, made.text
        assert made.json()[0]["field_name"] == "borrower_key"
        fields = {
            f["field_name"]: f
            for s in (await client.get("/api/v1/schemas", headers=h)).json()
            if s["id"] == loan["id"]
            for f in s["fields"]
        }
        assert fields["borrower_key"]["references_schema"] == "Customer"

        # next time the same column maps straight to the field that already references Customer
        again = await client.post(
            "/api/v1/schemas/suggest-mapping",
            json={"schema_id": loan["id"], "source_headers": ["Borrower Key"], "sample_rows": rows},
            headers=h,
        )
        assert again.json()["mappings"][0]["target_field"] == "borrower_key"

        bad = await client.post(
            f"/api/v1/schemas/{loan['id']}/extend",
            json={"columns": [{"source_column": "X", "references_schema": "Nope", "references_field": "id"}]},
            headers=h,
        )
        assert bad.status_code == 422


@pytest.mark.asyncio
async def test_policy_rules_are_stored_with_their_source_and_contradictions_rejected() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await _register(client)
        loan = (
            await client.post(
                "/api/v1/schemas",
                json={
                    "name": "Loan",
                    "fields": [
                        {"field_name": "duration_months", "data_type": "INTEGER"},
                        {"field_name": "status", "data_type": "STRING"},
                    ],
                },
                headers=h,
            )
        ).json()
        src = {"max_value": {"file_name": "policy.docx", "page_no": 2, "quote": "The maximum tenor is 60 months."}}
        ok = await client.post(
            f"/api/v1/schemas/{loan['id']}/apply-rules",
            json={
                "rules": [
                    {"field_name": "duration_months", "min_value": "1", "max_value": "60", "sources": src},
                    {"field_name": "status", "allowed_values": ["Active", "Closed"]},
                ]
            },
            headers=h,
        )
        assert ok.status_code == 200, ok.text
        fields = {
            f["field_name"]: f
            for s in (await client.get("/api/v1/schemas", headers=h)).json()
            if s["id"] == loan["id"]
            for f in s["fields"]
        }
        assert fields["duration_months"]["max_value"] == "60"
        assert fields["duration_months"]["rule_sources"]["max_value"]["file_name"] == "policy.docx"
        assert fields["status"]["allowed_values"] == ["Active", "Closed"]

        crossed = await client.post(
            f"/api/v1/schemas/{loan['id']}/apply-rules",
            json={"rules": [{"field_name": "duration_months", "max_value": "0"}]},
            headers=h,
        )
        assert crossed.status_code == 422  # min 1 is above the new max 0
        wrong = await client.post(
            f"/api/v1/schemas/{loan['id']}/apply-rules",
            json={"rules": [{"field_name": "status", "max_value": "5"}]},
            headers=h,
        )
        assert wrong.status_code == 422  # a number limit on a text field


@pytest.mark.asyncio
async def test_retrying_an_import_never_duplicates_schemas_or_fields() -> None:
    cols = [
        {"source_column": "Record ID", "sample_values": ["R1"]},
        {"source_column": "Amount", "sample_values": ["10.50", "20.00"]},
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await _register(client)
        first = await client.post("/api/v1/schemas/from-file", json={"name": "Tx file", "columns": cols}, headers=h)
        again = await client.post("/api/v1/schemas/from-file", json={"name": "Tx file", "columns": cols}, headers=h)
        assert first.status_code == again.status_code == 201
        assert again.json()["id"] == first.json()["id"] and again.json()["version"] == 1  # same schema, no v2

        # a column that already has its field is mapped to it, not to a "_2" copy
        extended = await client.post(
            f"/api/v1/schemas/{first.json()['id']}/extend", json={"columns": cols}, headers=h
        )
        assert {c["source_column"]: c["field_name"] for c in extended.json()} == {
            "Record ID": "record_id",
            "Amount": "amount",
        }
        fields = [f["field_name"] for s in (await client.get("/api/v1/schemas", headers=h)).json()
                  if s["id"] == first.json()["id"] for f in s["fields"]]
        assert sorted(fields) == ["amount", "record_id"]
