"""Database-level tenant isolation: RLS must hold even if application filters were missing."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.core.database import async_session_factory
from src.main import app
from src.storage.init_db import TENANT_ID_TABLES


async def _register(client: AsyncClient, tag: str) -> dict:
    slug = f"rls-{tag}-{uuid.uuid4().hex[:8]}"
    res = await client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": f"RLS {tag}",
            "slug": slug,
            "admin_name": "Admin",
            "admin_email": f"admin@{slug}.com",
            "admin_password": "StrongPassw0rd!",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


async def _count_jobs(tenant_id: str | None) -> int:
    async with async_session_factory() as session:
        if tenant_id:
            session.info["tenant_id"] = tenant_id
        res = await session.execute(text("SELECT count(*) FROM import_jobs"))
        return int(res.scalar_one())


@pytest.mark.asyncio
async def test_app_connects_as_non_superuser_without_bypassrls() -> None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT current_user, r.rolsuper, r.rolbypassrls "
                    "FROM pg_roles r WHERE r.rolname = current_user"
                )
            )
        ).one()
    assert row[0] == "app_user"
    assert row[1] is False
    assert row[2] is False


@pytest.mark.asyncio
async def test_rls_blocks_cross_tenant_reads_and_writes() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        a = await _register(client, "a")
        b = await _register(client, "b")
        headers_a = {"Authorization": f"Bearer {a['access_token']}"}
        res = await client.post(
            "/api/v1/projects/jobs",
            json={"title": "A job", "import_mode": "DELTA"},
            headers=headers_a,
        )
        assert res.status_code == 201

    # Tenant A sees its job, B sees nothing, no tenant context sees nothing.
    assert await _count_jobs(a["tenant_id"]) >= 1
    assert await _count_jobs(b["tenant_id"]) == 0
    assert await _count_jobs(None) == 0

    # Tenant B context cannot insert a row owned by tenant A (WITH CHECK).
    with pytest.raises(DBAPIError):
        async with async_session_factory() as session:
            session.info["tenant_id"] = b["tenant_id"]
            await session.execute(
                text(
                    "INSERT INTO import_jobs (id, tenant_id, title, import_mode, status) "
                    "VALUES (:id, :tenant, 'evil', 'DELTA', 'QUEUED')"
                ),
                {"id": str(uuid.uuid4()), "tenant": a["tenant_id"]},
            )
            await session.commit()


@pytest.mark.asyncio
async def test_tenant_context_survives_commit() -> None:
    """Tenant id must be re-applied for the second transaction of one session."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        a = await _register(client, "c")

    async with async_session_factory() as session:
        session.info["tenant_id"] = a["tenant_id"]
        first = (await session.execute(text("SELECT current_setting('app.current_tenant_id', true)"))).scalar_one()
        await session.commit()
        second = (await session.execute(text("SELECT current_setting('app.current_tenant_id', true)"))).scalar_one()
    assert first == a["tenant_id"]
    assert second == a["tenant_id"]


@pytest.mark.asyncio
async def test_all_tenant_tables_have_rls_policy_and_hide_rows_without_context() -> None:
    tables = [*TENANT_ID_TABLES, "tenants", "schema_fields"]
    async with async_session_factory() as session:
        for table in tables:
            row = (
                await session.execute(
                    text(
                        "SELECT c.relrowsecurity, EXISTS ("
                        "SELECT 1 FROM pg_policies p "
                        "WHERE p.schemaname = 'public' AND p.tablename = c.relname "
                        "AND p.policyname = 'tenant_isolation') "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = :table"
                    ),
                    {"table": table},
                )
            ).one()
            assert row[0] is True, table
            assert row[1] is True, table
            count = int((await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())
            assert count == 0, table
