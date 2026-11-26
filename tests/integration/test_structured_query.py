"""Exact SQL answers for counts, extremes, filters and lists (the LLM only plans, never computes)."""

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from src.core.database import tenant_context
from src.core.llm_provider import MockLLMProvider
from src.knowledge.structured_query import (
    QuerySpec,
    execute_spec,
    load_catalog,
    looks_analytical,
    plan_query,
    try_structured_answer,
    validate_spec,
)
from src.main import app
from src.storage.models import Entity

AMOUNTS = ["100.10", "250.25", "250.25", "999.99", "5.00"]


async def _tenant_with_txns() -> tuple[str, str]:
    slug = f"sq-{uuid.uuid4().hex[:8]}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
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
        auth = res.json()
        headers = {"Authorization": f"Bearer {auth['access_token']}"}
        created = await client.post(
            "/api/v1/schemas",
            json={
                "name": "Txn",
                "fields": [
                    {"field_name": "record_id", "data_type": "STRING", "is_key": True, "is_required": True},
                    {"field_name": "customer", "data_type": "STRING"},
                    {"field_name": "amount", "data_type": "NUMERIC", "precision": 18, "scale": 2},
                    {"field_name": "day", "data_type": "DATE"},
                ],
            },
            headers=headers,
        )
        assert created.status_code in (200, 201), created.text
        schema_id = created.json()["id"]
    async with tenant_context(auth["tenant_id"]) as db:
        for i, amount in enumerate(AMOUNTS, start=1):
            db.add(
                Entity(
                    tenant_id=uuid.UUID(auth["tenant_id"]),
                    schema_id=uuid.UUID(schema_id),
                    external_key=f"k{i}",
                    attributes={
                        "record_id": f"R{i}",
                        "customer": "C-1" if i <= 3 else "C-2",
                        "amount": amount,
                        "day": f"2026-0{i}-15",
                    },
                    raw_source_values={},
                    provenance_summary={"file_name": "t.xlsx", "sheet": "S", "row": i + 1},
                    version=1,
                    is_current=True,
                )
            )
    return auth["tenant_id"], schema_id


def _plan(**kw: Any) -> MockLLMProvider:
    return MockLLMProvider(json.dumps({"structured": True, "schema_name": "Txn", **kw}))


@pytest.mark.asyncio
async def test_count_sum_avg_extremes_and_filters_are_exact() -> None:
    tenant_id, _ = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)

        async def run(**kw: Any) -> Any:
            return await execute_spec(db, tenant_id, QuerySpec(structured=True, schema_name="Txn", **kw), cat)

        assert "There are 5 Txn records" in (await run(op="count")).answer
        big = await run(op="count", filters=[{"field": "amount", "op": ">", "value": "200"}])
        assert "3 Txn records" in big.answer
        assert "1355.59" not in (await run(op="sum", field="amount")).answer
        assert "1605.59" in (await run(op="sum", field="amount")).answer  # 100.10+250.25*2+999.99+5.00
        mx = await run(op="max", field="amount")
        assert "999.99" in mx.answer and "R4" in mx.answer
        assert mx.citations == [{"file_name": "t.xlsx", "sheet": "S", "row": 5}]
        assert "5.00" in (await run(op="min", field="amount")).answer
        avg = await run(op="avg", field="amount")
        assert "321.1180" in avg.answer
        by_cust = await run(op="count", filters=[{"field": "customer", "op": "=", "value": "C-2"}])
        assert "2 Txn records" in by_cust.answer
        dated = await run(op="count", filters=[{"field": "day", "op": ">=", "value": "2026-03-01"}])
        assert "3 Txn records" in dated.answer

        listed = await run(op="list", order_by="amount", order="desc", limit=2)
        assert "Showing 2 of 5" in listed.answer
        assert listed.answer.splitlines()[1].startswith("1. record_id=R4")
        assert listed.note is not None and "partial" in listed.note
        assert len(listed.citations) == 2

        empty = await run(op="max", field="amount", filters=[{"field": "customer", "op": "=", "value": "nobody"}])
        assert "No Txn records" in empty.answer


@pytest.mark.asyncio
async def test_invalid_specs_are_rejected_and_never_run() -> None:
    tenant_id, _ = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)
    bad = [
        QuerySpec(structured=True, schema_name="Nope", op="count"),
        QuerySpec(structured=True, schema_name="Txn", op="sum", field="customer"),
        QuerySpec(structured=True, schema_name="Txn", op="max", field="ghost"),
        QuerySpec(structured=True, schema_name="Txn", op="count",
                  filters=[{"field": "amount", "op": ">", "value": "abc"}]),
        QuerySpec(structured=True, schema_name="Txn", op="count",
                  filters=[{"field": "customer", "op": ">", "value": "x"}]),
        QuerySpec(structured=True, schema_name="Txn", op="count",
                  filters=[{"field": "amount; DROP TABLE entities", "op": "=", "value": "1"}]),
    ]
    for spec in bad:
        with pytest.raises(ValueError):
            validate_spec(spec, cat)


@pytest.mark.asyncio
async def test_planner_failure_and_non_analytical_questions_fall_back() -> None:
    tenant_id, _ = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        garbage = MockLLMProvider("not json at all")
        assert await try_structured_answer(db, tenant_id, "how many records are there?", garbage) is None
        declines = MockLLMProvider(json.dumps({"structured": False}))
        assert await try_structured_answer(db, tenant_id, "how many records are there?", declines) is None
        # a non-analytical question never even calls the planner
        assert await try_structured_answer(db, tenant_id, "what is the early repayment clause", _plan(op="count")) is None
        cat = await load_catalog(db, tenant_id)
        assert await plan_query("how many?", cat, MockLLMProvider(json.dumps({"structured": True,
            "schema_name": "Txn", "op": "count"}))) is not None
    assert looks_analytical("What is the highest amount?") and looks_analytical("كم عدد المعاملات")
    assert not looks_analytical("What is the early repayment clause?")


@pytest.mark.asyncio
async def test_tenant_isolation_and_http_route() -> None:
    tenant_a, _ = await _tenant_with_txns()
    tenant_b, _ = await _tenant_with_txns()
    async with tenant_context(tenant_a) as db:
        cat_a = await load_catalog(db, tenant_a)
        answer = await try_structured_answer(
            db, tenant_a, "how many transactions?", _plan(op="count")
        )
    assert answer is not None and "5 Txn" in answer.answer
    # tenant B querying with tenant A's catalog still counts only its own rows
    async with tenant_context(tenant_b) as db:
        res = await execute_spec(db, tenant_b, QuerySpec(structured=True, schema_name="Txn", op="count"), cat_a)
        assert "0 Txn" in res.answer
    assert Decimal("1605.59") == sum(Decimal(a) for a in AMOUNTS)


@pytest.mark.asyncio
async def test_questions_that_name_a_field_reach_exact_sql_and_empty_fields_are_reported_honestly() -> None:
    from src.knowledge.structured_query import mentions_catalog

    tenant_id, _ = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)
        assert mentions_catalog("amount for any client", cat)  # a field name, no "total"/"how many" needed
        assert mentions_catalog("show me the Txn data", cat)  # a schema name
        assert not mentions_catalog("what is the early repayment clause", cat)
        assert not mentions_catalog("tell me about amounts", cat)  # "amounts" is not the field "amount"

        answer = await try_structured_answer(
            db, tenant_id, "amount for any client",
            MockLLMProvider(json.dumps({"structured": True, "schema_name": "Txn", "op": "sum", "field": "amount",
                                        "filters": [], "order_by": None, "order": "desc", "limit": 20})),
        )
        assert answer is not None and "1605.59" in answer.answer

        # records exist but the field is empty for all of them: say that, not "no records"
        empty = await execute_spec(
            db, tenant_id, QuerySpec(structured=True, schema_name="Txn", op="sum", field="amount",
                                     filters=[{"field": "customer", "op": "=", "value": "C-2"}]), cat,
        )
        assert "none has a value" not in empty.answer  # these rows do have amounts: no false "empty" message
    async with tenant_context(tenant_id) as db:
        from sqlalchemy import update as sa_update
        await db.execute(sa_update(Entity).where(Entity.tenant_id == uuid.UUID(tenant_id)).values(
            attributes={"record_id": "X", "customer": "C-1"}))
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)
        res = await execute_spec(db, tenant_id, QuerySpec(structured=True, schema_name="Txn", op="sum", field="amount"), cat)
        assert "5 Txn records" in res.answer and "none has a value in 'amount'" in res.answer


@pytest.mark.asyncio
async def test_group_by_top_n_monthly_and_count_distinct() -> None:
    tenant_id, schema_id = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)
        per = await execute_spec(
            db, tenant_id, QuerySpec(structured=True, schema_name="Txn", op="sum", field="amount", group_by="customer"), cat
        )
        # C-1: 100.10 + 250.25 + 250.25 = 600.60 ; C-2: 999.99 + 5.00 = 1004.99 (largest first)
        assert per.answer.splitlines()[1:] == ["- C-2: 1004.99", "- C-1: 600.60"]
        top1 = await execute_spec(
            db,
            tenant_id,
            QuerySpec(structured=True, schema_name="Txn", op="count", group_by="customer", limit=1),
            cat,
        )
        assert top1.answer.splitlines()[1:] == ["- C-1: 3"] and "1 of 2 groups" in (top1.note or "")
        monthly = await execute_spec(
            db,
            tenant_id,
            QuerySpec(structured=True, schema_name="Txn", op="count", group_by="day", group_period="month"),
            cat,
        )
        assert monthly.answer.splitlines()[1:] == [f"- 2026-0{i}: 1" for i in range(1, 6)]
        distinct = await execute_spec(
            db, tenant_id, QuerySpec(structured=True, schema_name="Txn", op="count_distinct", field="customer"), cat
        )
        assert distinct.answer.startswith("2 different customer values")
        with pytest.raises(ValueError):
            validate_spec(QuerySpec(structured=True, schema_name="Txn", op="count", group_by="amount", group_period="month"), cat)


@pytest.mark.asyncio
async def test_original_headers_become_field_labels() -> None:
    from src.knowledge.structured_query import _catalog_text, mentions_catalog
    from src.schemas.mapping_memory import remember

    tenant_id, schema_id = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        await remember(db, tenant_id, uuid.UUID(schema_id), ["رقم", "العميل", "المبلغ"], {"رقم": "record_id", "العميل": "customer", "المبلغ": "amount"})
    async with tenant_context(tenant_id) as db:
        cat = await load_catalog(db, tenant_id)
    assert cat["Txn"]["labels"]["amount"] == ["المبلغ"]
    assert "amount (NUMERIC; headers: المبلغ)" in _catalog_text(cat)
    assert mentions_catalog("ايه المبلغ بتاع C-1", cat)


class _Down(MockLLMProvider):
    async def generate(self, *args: Any, **kwargs: Any) -> Any:
        from src.core.gemini_client import GeminiTransientError

        raise GeminiTransientError(503, "high demand", None)


@pytest.mark.asyncio
async def test_model_down_planner_falls_back_and_answer_is_503(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, _ = await _tenant_with_txns()
    async with tenant_context(tenant_id) as db:
        assert await try_structured_answer(db, tenant_id, "total amount per customer", llm=_Down()) is None

    from src.knowledge import structured_query, synthesis

    monkeypatch.setattr(structured_query, "get_llm_provider", lambda: _Down())

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Gemini error 503: high demand")

    monkeypatch.setattr(synthesis.synthesizer, "answer_question", down)
    slug = f"dn-{uuid.uuid4().hex[:8]}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth = (
            await client.post(
                "/api/v1/auth/register-tenant",
                json={"company_name": slug, "slug": slug, "admin_name": "A",
                      "admin_email": f"a@{slug}.com", "admin_password": "SecurePassword123!"},
            )
        ).json()
        res = await client.post(
            "/api/v1/knowledge/query",
            json={"query": "ما هي سياسة السداد المبكر؟"},
            headers={"Authorization": f"Bearer {auth['access_token']}"},
        )
    assert res.status_code == 503 and "غير متاح" in res.json()["detail"]
