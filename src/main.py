"""FastAPI Application Entrypoint."""

import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.requests import Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from src.api.v1.routes_auth import router as auth_router
from src.api.v1.routes_entities import router as entities_router
from src.api.v1.routes_finance import router as finance_router
from src.api.v1.routes_knowledge import router as knowledge_router
from src.api.v1.routes_projects import router as projects_router
from src.api.v1.routes_schemas import router as schemas_router
from src.api.v1.routes_settings import router as settings_router
from src.api.v1.routes_staging import router as staging_router
from src.core.api_errors import CodedHTTPException
from src.core.config import settings
from src.core.database import async_session_factory
from src.core.gemini_client import gemini_reachable

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup: refuse unsafe configuration outside development/test
    settings.validate_for_runtime()
    yield
    # Shutdown tasks


DOCS_ENABLED = settings.app_env in ("development", "test") or settings.enable_docs

app = FastAPI(
    title="Data Intelligence Platform API",
    version="1.0.0",
    description="Enterprise Document Intelligence & Multi-Tenant Data Onboarding Platform",
    lifespan=lifespan,
    docs_url="/docs" if DOCS_ENABLED else None,
    redoc_url="/redoc" if DOCS_ENABLED else None,
    openapi_url="/openapi.json" if DOCS_ENABLED else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth_router, prefix="/api/v1")
app.include_router(projects_router, prefix="/api/v1")
app.include_router(schemas_router, prefix="/api/v1")
app.include_router(staging_router, prefix="/api/v1")
app.include_router(knowledge_router, prefix="/api/v1")
app.include_router(entities_router, prefix="/api/v1")
app.include_router(settings_router, prefix="/api/v1")
app.include_router(finance_router, prefix="/api/v1")


@app.get("/", include_in_schema=False, response_model=None)
async def root_redirect() -> JSONResponse | RedirectResponse:
    """Open documentation in development; stay on a safe health response in production."""
    if DOCS_ENABLED:
        return RedirectResponse(url="/docs")
    return JSONResponse({"status": "ok", "docs": "disabled"})


@app.exception_handler(CodedHTTPException)
async def coded_error_handler(_request: Request, exc: CodedHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code},
        headers=exc.headers or {},
    )


@app.get("/healthz", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Basic liveness probe."""
    return {"status": "ok", "env": settings.app_env}


async def _check_database() -> bool:
    try:
        async with async_session_factory() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.exception("readyz: database check failed")
        return False


async def _check_redis() -> bool:
    try:
        from redis.asyncio import from_url

        client = from_url(settings.redis_url)
        try:
            return bool(await client.ping())
        finally:
            await client.aclose()
    except Exception:
        logger.exception("readyz: redis check failed")
        return False


async def _check_ollama() -> bool:
    """Reachability of the local model server. Informational: uploads and review work without it."""
    try:
        import httpx

        async with httpx.AsyncClient(timeout=2.0) as client:
            res = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            return res.status_code == 200
    except Exception:
        return False


def _check_storage() -> bool:
    try:
        os.makedirs(settings.storage_local_dir, exist_ok=True)
        return os.access(settings.storage_local_dir, os.W_OK)
    except OSError:
        logger.exception("readyz: storage check failed")
        return False


@app.get("/readyz", tags=["Health"])
async def readiness_check() -> JSONResponse:
    """Readiness probe: database, Redis and storage. HTTP 503 when any is down."""
    checks: dict[str, Any] = {
        "database": await _check_database(),
        "redis": await _check_redis(),
        "storage": _check_storage(),
    }
    ready = all(checks.values())
    # Models are optional for readiness (the API still serves uploads, review and SQL answers),
    # so an unreachable Ollama is reported but never turns the probe into a 503.
    optional: dict[str, str] = {}
    if "ollama" in (settings.llm_provider, settings.embedding_provider):
        optional["ollama"] = "ok" if await _check_ollama() else "unreachable"
    if "gemini" in (settings.llm_provider, settings.embedding_provider):
        model = settings.llm_model if settings.llm_provider == "gemini" else settings.embedding_model
        reachable = await gemini_reachable(model)
        optional["gemini"] = "no key" if reachable is None else ("ok" if reachable else "unreachable")
    body = {
        "status": "ready" if ready else "degraded",
        "checks": {k: ("ok" if v else "failed") for k, v in checks.items()},
        "optional": optional,
        "storage_backend": settings.storage_backend,
        "llm_provider": settings.llm_provider,
    }
    return JSONResponse(status_code=200 if ready else 503, content=body)
