"""Async database configuration and session factory supporting PostgreSQL RLS."""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from src.core.config import settings

is_test_env = settings.app_env == "test" or bool(os.environ.get("PYTEST_CURRENT_TEST"))

engine = create_async_engine(
    settings.database_url,
    echo=(settings.log_level.upper() == "DEBUG"),
    pool_pre_ping=True,
    poolclass=NullPool if is_test_env else None,
    **({} if is_test_env else {"pool_size": 10, "max_overflow": 20}),
)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


async def get_db_session(tenant_id: str | None = None) -> AsyncGenerator[AsyncSession, None]:
    """Dependency that yields a tenant-isolated async database session."""
    async with async_session_factory() as session:
        if tenant_id:
            # Enforce Row-Level Security session context for current tenant
            await session.execute(
                text("SET LOCAL app.current_tenant_id = :tenant_id"),
                {"tenant_id": tenant_id}
            )
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def tenant_context(tenant_id: str) -> AsyncGenerator[AsyncSession, None]:
    """Context manager for background workers to execute with RLS."""
    async with async_session_factory() as session:
        await session.execute(
            text("SET LOCAL app.current_tenant_id = :tenant_id"),
            {"tenant_id": tenant_id}
        )
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
