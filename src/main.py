"""FastAPI Application Entrypoint."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from src.api.v1.routes_auth import router as auth_router
from src.api.v1.routes_knowledge import router as knowledge_router
from src.api.v1.routes_projects import router as projects_router
from src.api.v1.routes_schemas import router as schemas_router
from src.api.v1.routes_staging import router as staging_router
from src.core.config import settings
from src.core.database import async_session_factory


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup tasks
    yield
    # Shutdown tasks


app = FastAPI(
    title="Data Intelligence Platform API",
    version="1.0.0",
    description="Enterprise Document Intelligence & Multi-Tenant Data Onboarding Platform",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/api/v1")
app.include_router(projects_router, prefix="/api/v1")
app.include_router(schemas_router, prefix="/api/v1")
app.include_router(staging_router, prefix="/api/v1")
app.include_router(knowledge_router, prefix="/api/v1")


@app.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    """Redirect root access to interactive API documentation."""
    return RedirectResponse(url="/docs")


@app.get("/healthz", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Basic liveness probe."""
    return {"status": "ok", "env": settings.app_env}


@app.get("/readyz", tags=["Health"])
async def readiness_check() -> dict[str, Any]:
    """Readiness probe checking database and core service connectivity."""
    db_status = "unhealthy"
    try:
        async with async_session_factory() as session:
            await session.execute(text("SELECT 1"))
            db_status = "healthy"
    except Exception as e:
        db_status = f"unreachable: {str(e)}"

    return {
        "status": "ready" if db_status == "healthy" else "degraded",
        "database": db_status,
        "storage_backend": settings.storage_backend,
        "llm_provider": settings.llm_provider,
    }
