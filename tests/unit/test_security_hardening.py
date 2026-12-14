"""Focused tests for deployment and request hardening."""

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.api.v1 import routes_auth
from src.api.v1.routes_auth import LoginRequest, TenantRegisterRequest, login, register_tenant
from src.api.v1.routes_knowledge import publication_result
from src.core import gemini_client, security
from src.core.api_errors import CodedHTTPException, error_code_for_model_error
from src.core.config import Settings, settings
from src.core.rate_limit import InMemoryRateLimiter, RateLimiter, client_ip
from src.knowledge import summarize as summarize_module


def test_runtime_rejects_bundled_service_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    production = Settings(
        _env_file=None,
        APP_ENV="production",
        JWT_SECRET_KEY="x" * 40,
        DATABASE_URL="postgresql+asyncpg://app_user:app_secure_password@db:5432/rag",
        MIGRATION_DATABASE_URL="postgresql+asyncpg://postgres:postgrespassword@db:5432/rag",
        EMBEDDING_PROVIDER="gemini",
        GEMINI_API_KEY="configured",
        STORAGE_BACKEND="minio",
    )
    with pytest.raises(RuntimeError, match="default service credentials"):
        production.validate_for_runtime()


@pytest.mark.asyncio
async def test_async_password_verification_does_not_block_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_verify(plain_password: str, hashed_password: str) -> bool:
        started.set()
        release.wait(timeout=2)
        return True

    monkeypatch.setattr(security, "verify_password", slow_verify)
    verification = asyncio.create_task(security.verify_password_async("plain", "hash"))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.01)

    ticks = 0
    for _ in range(3):
        await asyncio.sleep(0)
        ticks += 1
    release.set()

    assert await verification is True
    assert ticks == 3


@pytest.mark.asyncio
async def test_async_password_verification_limits_argon2_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_verify(plain_password: str, hashed_password: str) -> bool:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return True

    monkeypatch.setattr(security, "verify_password", slow_verify)
    results = await asyncio.gather(
        *(security.verify_password_async("plain", "hash") for _ in range(6))
    )

    assert results == [True] * 6
    assert peak <= 2


@pytest.mark.asyncio
async def test_login_wrong_password_still_returns_401(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant = SimpleNamespace(id=uuid4(), is_active=True, name="Tenant")
    user = SimpleNamespace(
        id=uuid4(),
        is_active=True,
        hashed_password="stored-hash",
        email="user@example.com",
        role="ADMIN",
    )

    class FakeResult:
        def __init__(self, value: Any) -> None:
            self.value = value

        def scalar_one_or_none(self) -> Any:
            return self.value

    class FakeDB:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, _query: Any) -> FakeResult:
            self.calls += 1
            return FakeResult(tenant if self.calls == 1 else user)

    class AllowAllLimiter:
        async def hit(self, *_args: Any, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(allowed=True, retry_after=0)

    async def wrong_password(_plain: str, _hashed: str) -> bool:
        return False

    monkeypatch.setattr(routes_auth, "request_rate_limiter", AllowAllLimiter())
    monkeypatch.setattr(routes_auth, "verify_password_async", wrong_password)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/auth/login",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 1234),
        }
    )

    with pytest.raises(HTTPException) as exc:
        await login(
            LoginRequest(
                tenant_slug="tenant",
                email="user@example.com",
                password="wrong",
            ),
            request,
            FakeDB(),
        )

    assert exc.value.status_code == 401


def test_minio_defaults_are_ignored_when_local_storage_is_selected() -> None:
    production = Settings(
        _env_file=None,
        APP_ENV="production",
        JWT_SECRET_KEY="x" * 40,
        DATABASE_URL="postgresql+asyncpg://app_user:unique-app@db:5432/rag",
        MIGRATION_DATABASE_URL="postgresql+asyncpg://postgres:unique-owner@db:5432/rag",
        EMBEDDING_PROVIDER="gemini",
        GEMINI_API_KEY="configured",
        STORAGE_BACKEND="local",
    )
    production.validate_for_runtime()


def test_registration_defaults_by_environment() -> None:
    assert Settings(_env_file=None, APP_ENV="development").allow_registration is True
    assert Settings(_env_file=None, APP_ENV="test").allow_registration is True
    assert Settings(_env_file=None, APP_ENV="production").allow_registration is False
    assert Settings(_env_file=None, APP_ENV="production", ALLOW_REGISTRATION="true").allow_registration is True


@pytest.mark.asyncio
async def test_registration_is_forbidden_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "allow_registration", False)
    with pytest.raises(HTTPException) as exc:
        await register_tenant(
            TenantRegisterRequest(
                company_name="x",
                slug="x",
                admin_name="x",
                admin_email="x@example.com",
                admin_password="password",
            ),
            None,
        )
    assert getattr(exc.value, "status_code", None) == 403


def test_production_docs_are_disabled_and_root_does_not_target_docs() -> None:
    main = Path("src/main.py").read_text(encoding="utf-8")
    assert 'docs_url="/docs" if DOCS_ENABLED else None' in main
    assert 'redoc_url="/redoc" if DOCS_ENABLED else None' in main
    assert 'openapi_url="/openapi.json" if DOCS_ENABLED else None' in main
    assert "if DOCS_ENABLED:" in main


@pytest.mark.asyncio
async def test_rate_limiter_returns_retry_after() -> None:
    limiter = InMemoryRateLimiter()
    first = await limiter.hit("tenant", limit=1, window_seconds=60)
    second = await limiter.hit("tenant", limit=1, window_seconds=60)
    assert first.allowed is True
    assert second.allowed is False
    assert second.retry_after >= 1


def test_forwarded_for_is_ignored_without_trusted_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"203.0.113.4")],
        "client": ("127.0.0.1", 1234),
    }
    monkeypatch.setattr(settings, "trust_proxy_headers", False)
    assert client_ip(Request(scope)) == "127.0.0.1"


def test_forwarded_for_uses_the_trusted_proxy_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"198.51.100.7, 203.0.113.9")],
        "client": ("127.0.0.1", 1234),
    }
    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    assert client_ip(Request(scope)) == "203.0.113.9"


@pytest.mark.asyncio
async def test_redis_limiter_repairs_ttl_atomically(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.count = 0
            self.ttl = -1
            self.script = ""

        async def eval(self, script: str, keys: int, key: str, window: int) -> list[int]:
            self.script = script
            self.count += 1
            if self.ttl < 0:
                self.ttl = window
            return [self.count, self.ttl]

    redis = FakeRedis()
    limiter = RateLimiter()
    monkeypatch.setattr(limiter, "_client", lambda: redis)

    first = await limiter.hit("email", limit=1, window_seconds=60)
    second = await limiter.hit("email", limit=1, window_seconds=60)

    assert first.allowed is True
    assert second.allowed is False
    assert redis.ttl == 60
    assert "redis.call('INCR'" in redis.script
    assert "redis.call('TTL'" in redis.script
    assert "redis.call('EXPIRE'" in redis.script


@pytest.mark.asyncio
async def test_memory_limiter_prunes_expired_entries_and_caps_size(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr("src.core.rate_limit.time.monotonic", lambda: now)
    limiter = InMemoryRateLimiter(max_entries=2)
    limiter._entries["expired"] = (1, 99.0)

    await limiter.hit("first", limit=10, window_seconds=60)
    await limiter.hit("second", limit=10, window_seconds=60)
    await limiter.hit("third", limit=10, window_seconds=60)

    assert "expired" not in limiter._entries
    assert len(limiter._entries) <= 2


@pytest.mark.asyncio
async def test_document_summary_reserves_before_model_and_preserves_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def documents(*args: Any, **kwargs: Any) -> list[tuple[str, str, str]]:
        return [("policy.pdf", "real text", "1")]

    async def spreadsheets(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def reserve() -> None:
        events.append("reserve")

    class QuotaLLM:
        async def generate(self, **kwargs: Any) -> Any:
            events.append("model")
            raise gemini_client.GeminiQuotaError(429, "daily quota", None)

    monkeypatch.setattr(summarize_module, "_document_files", documents)
    monkeypatch.setattr(summarize_module, "_spreadsheets", spreadsheets)

    with pytest.raises(gemini_client.GeminiQuotaError):
        await summarize_module.summarize_documents(
            None, "tenant", arabic=False, llm=QuotaLLM(), before_model_call=reserve
        )

    assert events == ["reserve", "model"]
    assert error_code_for_model_error(gemini_client.GeminiQuotaError(429, "daily quota", None)) == "llm_quota"


@pytest.mark.asyncio
async def test_spreadsheet_summary_does_not_reserve_model_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def documents(*args: Any, **kwargs: Any) -> list[tuple[str, str, str]]:
        return []

    async def spreadsheets(*args: Any, **kwargs: Any) -> list[Any]:
        return [summarize_module.FileSummary("loans.xlsx", "spreadsheet", "3 rows")]

    async def reserve() -> None:
        events.append("reserve")

    monkeypatch.setattr(summarize_module, "_document_files", documents)
    monkeypatch.setattr(summarize_module, "_spreadsheets", spreadsheets)

    result = await summarize_module.summarize_documents(
        None, "tenant", arabic=False, llm=None, before_model_call=reserve
    )

    assert result is not None
    assert events == []


def test_model_errors_have_machine_codes() -> None:
    assert error_code_for_model_error(RuntimeError("GEMINI_API_KEY is not set")) == "llm_not_configured"
    assert error_code_for_model_error(gemini_client.GeminiTransientError(429, "quota per day exhausted", None)) == "llm_quota"
    assert error_code_for_model_error(gemini_client.GeminiTransientError(503, "busy", None)) == "llm_busy"


def test_publish_requires_at_least_one_chunk() -> None:
    with pytest.raises(CodedHTTPException, match="No chunks") as exc:
        publication_result(0)
    assert exc.value.status_code == 409


def test_compose_ports_bind_loopback_and_hnsw_uses_cosine() -> None:
    compose = Path("docker/docker-compose.yml").read_text(encoding="utf-8")
    init_db = Path("src/storage/init_db.py").read_text(encoding="utf-8")
    assert '"127.0.0.1:5434:5432"' in compose
    assert '"127.0.0.1:6380:6379"' in compose
    assert '"127.0.0.1:9002:8333"' in compose
    assert '"127.0.0.1:8000:8000"' in compose
    assert "vector_cosine_ops" in init_db


@pytest.mark.asyncio
async def test_gemini_daily_quota_skips_model_and_uses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "gemini_max_attempts", 2)
    monkeypatch.setattr(settings, "gemini_model_cooldown_s", 3600.0)
    gemini_client.reset_exhausted_models()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = request.url.path.split("/models/")[1].split(":", 1)[0]
        seen.append(model)
        if model == "daily":
            return httpx.Response(429, json={"error": {"message": "Quota per DAY exhausted"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    monkeypatch.setattr(gemini_client, "transport", httpx.MockTransport(handler))
    monkeypatch.setattr(gemini_client, "wait_exponential", lambda **_: (lambda _state: 0))
    from src.core.llm_provider import GeminiProvider

    provider = GeminiProvider(model="daily", fallbacks=["backup"])
    assert (await provider.generate("q")).model == "backup"
    assert seen == ["daily", "backup"]
    seen.clear()
    assert (await provider.generate("q")).model == "backup"
    assert seen == ["backup"]
    first_client = await gemini_client._client_for_current_loop()
    second_client = await gemini_client._client_for_current_loop()
    assert first_client is second_client
