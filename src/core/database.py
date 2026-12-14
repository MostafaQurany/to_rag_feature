"""Async database configuration and session factories supporting PostgreSQL RLS.

Two engines exist on purpose:

* ``engine``       - connects as the non-superuser ``app_user`` (NOBYPASSRLS). All
                     tenant-scoped request handling uses it, with the tenant id
                     applied to every transaction via ``set_config``.
* ``admin_engine`` - connects as the schema owner. Used only for schema creation
                     (``src.storage.init_db``) and the pre-authentication flows
                     (tenant registration and login), where no tenant exists yet.
"""

import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, HTTPException, status
from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Session, SessionTransaction
from sqlalchemy.pool import NullPool

from src.core.config import settings
from src.core.security import TokenData, get_current_user

is_test_env = settings.app_env == "test" or bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _make_engine(url: str, pool_size: int, max_overflow: int) -> AsyncEngine:
    use_null_pool = is_test_env or settings.db_null_pool
    return create_async_engine(
        url,
        echo=(settings.log_level.upper() == "DEBUG"),
        pool_pre_ping=True,
        poolclass=NullPool if use_null_pool else None,
        **({} if use_null_pool else {"pool_size": pool_size, "max_overflow": max_overflow}),
    )


engine = _make_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
)
admin_engine = _make_engine(settings.migration_database_url, pool_size=2, max_overflow=1)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

admin_session_factory = async_sessionmaker(
    bind=admin_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


@event.listens_for(Session, "after_begin")
def _apply_tenant_context(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    """Set ``app.current_tenant_id`` at the start of EVERY transaction.

    ``set_config(..., true)`` is transaction-local, so it is reset on commit and
    must be re-applied for the next transaction of the same session. Bind
    parameters are not allowed in ``SET LOCAL``, hence ``set_config``.
    """
    tenant_id = session.info.get("tenant_id")
    if tenant_id:
        connection.execute(
            text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id)},
        )


def _validated_tenant_id(raw: str) -> str:
    try:
        return str(uuid.UUID(str(raw)))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid tenant claim in token",
        ) from exc


async def get_db_session(
    current_user: TokenData = Depends(get_current_user),
) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session bound to the authenticated user's tenant (RLS enforced)."""
    async with async_session_factory() as session:
        session.info["tenant_id"] = _validated_tenant_id(current_user.tenant_id)
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_admin_session() -> AsyncGenerator[AsyncSession, None]:
    """Session WITHOUT tenant context. Only for tenant registration and login."""
    async with admin_session_factory() as session:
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
        session.info["tenant_id"] = _validated_tenant_id(tenant_id)
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
