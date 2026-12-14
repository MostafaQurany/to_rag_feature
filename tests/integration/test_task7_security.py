from __future__ import annotations

import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update

from src.core.config import settings
from src.core.database import admin_session_factory
from src.main import app
from src.storage.models import Tenant, User


async def _register(client: AsyncClient, suffix: str) -> dict:
    slug = f"task7-{suffix}-{uuid.uuid4().hex[:8]}"
    response = await client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": "Task 7",
            "slug": slug,
            "admin_name": "Task 7 Admin",
            "admin_email": f"admin-{slug}@example.com",
            "admin_password": "StrongPassw0rd!",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_auth_reads_database_status_and_role_from_token_tenant_context() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth = await _register(client, "auth")
        headers = {"Authorization": f"Bearer {auth['access_token']}"}
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

        async with admin_session_factory() as db:
            await db.execute(update(User).where(User.id == auth["user_id"]).values(is_active=False))
            await db.commit()
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401

        async with admin_session_factory() as db:
            await db.execute(update(User).where(User.id == auth["user_id"]).values(is_active=True))
            await db.execute(update(Tenant).where(Tenant.id == auth["tenant_id"]).values(is_active=False))
            await db.commit()
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401

        async with admin_session_factory() as db:
            await db.execute(update(Tenant).where(Tenant.id == auth["tenant_id"]).values(is_active=True))
            await db.execute(update(User).where(User.id == auth["user_id"]).values(role="OPERATOR"))
            await db.commit()
        demoted = await client.post("/api/v1/schemas/packs/finance", headers=headers)
        assert demoted.status_code == 403

        async with admin_session_factory() as db:
            await db.execute(delete(User).where(User.id == auth["user_id"]))
            await db.commit()
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_login_ip_limit_blocks_new_emails_and_uses_trusted_rightmost_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "login_rate_limit", 1000)
    monkeypatch.setattr(settings, "login_ip_rate_limit", 60)
    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    ip = f"198.51.100.{int(uuid.uuid4().hex[:2], 16) or 1}"
    headers = {"X-Forwarded-For": f"203.0.113.77, {ip}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth = await _register(client, "login-rate")
        for attempt in range(60):
            response = await client.post(
                "/api/v1/auth/login",
                headers=headers,
                json={
                    "tenant_slug": "unknown",
                    "email": f"new-{attempt}@example.com",
                    "password": "wrong",
                },
            )
            assert response.status_code == 401
        blocked = await client.post(
            "/api/v1/auth/login",
            headers=headers,
            json={
                "tenant_slug": "unknown",
                "email": "new-61@example.com",
                "password": "wrong",
            },
        )
        assert blocked.status_code == 429
        assert auth["tenant_id"]


@pytest.mark.asyncio
async def test_25_parallel_authenticated_requests_have_no_connection_error() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth = await _register(client, "parallel")
        headers = {"Authorization": f"Bearer {auth['access_token']}"}
        responses = await asyncio.gather(
            *(client.get("/api/v1/auth/me", headers=headers) for _ in range(25))
        )
    assert [response.status_code for response in responses] == [200] * 25
