"""Security utilities: Password hashing, JWT token handling, and RBAC authentication."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from typing import Any
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select

from src.core.config import settings

ph = PasswordHasher()
security_bearer = HTTPBearer()
_argon2_semaphore = BoundedSemaphore(2)
_argon2_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="argon2")


class TokenData(BaseModel):
    user_id: str
    tenant_id: str
    email: str
    role: str


def hash_password(password: str) -> str:
    """Hash a raw password using Argon2id."""
    return ph.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify raw password against stored Argon2id hash."""
    try:
        return ph.verify(hashed_password, plain_password)
    except VerifyMismatchError:
        return False


def _hash_password_limited(password: str) -> str:
    with _argon2_semaphore:
        return hash_password(password)


def _verify_password_limited(plain_password: str, hashed_password: str) -> bool:
    with _argon2_semaphore:
        return verify_password(plain_password, hashed_password)


async def hash_password_async(password: str) -> str:
    """Hash a raw password without blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_argon2_executor, _hash_password_limited, password)


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    """Verify a raw password without blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _argon2_executor,
        _verify_password_limited,
        plain_password,
        hashed_password,
    )


def create_access_token(data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
    """Encode JWT token containing user and tenant context."""
    to_encode = data.copy()
    expire = datetime.now(UTC) + (expires_delta or timedelta(minutes=settings.jwt_expire_minutes))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Security(security_bearer),
) -> TokenData:
    """Validate JWT context, then load active user, tenant and role under tenant RLS."""
    token = credentials.credentials
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
        user_id = payload.get("user_id")
        tenant_id = payload.get("tenant_id")
        if not user_id or not tenant_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token claims: missing user_id or tenant_id",
            )
        user_uuid = UUID(str(user_id))
        tenant_uuid = UUID(str(tenant_id))
    except jwt.PyJWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Could not validate credentials: {str(e)}",
        ) from e
    except (TypeError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token claims",
        ) from e

    # Local import avoids database.py -> security.py import cycle.
    from src.core.database import async_session_factory
    from src.storage.models import Tenant, User

    async with async_session_factory() as session:
        session.info["tenant_id"] = str(tenant_uuid)
        result = await session.execute(
            select(User, Tenant)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(
                User.id == user_uuid,
                User.tenant_id == tenant_uuid,
                User.is_active.is_(True),
                Tenant.is_active.is_(True),
            )
        )
        row = result.one_or_none()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User or tenant is inactive or does not exist",
        )
    user, tenant = row
    return TokenData(
        user_id=str(user.id),
        tenant_id=str(tenant.id),
        email=user.email,
        role=user.role,
    )


def require_roles(*allowed_roles: str) -> Any:
    """Enforce Role-Based Access Control (RBAC)."""
    async def role_checker(current_user: TokenData = Depends(get_current_user)) -> TokenData:
        if current_user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"User role '{current_user.role}' lacks permission for this action. Required: {allowed_roles}",
            )
        return current_user
    return role_checker
