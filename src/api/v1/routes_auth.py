"""Authentication and Tenant Onboarding Router."""

import hashlib
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_errors import CodedHTTPException
from src.core.config import settings
from src.core.database import get_admin_session
from src.core.rate_limit import client_ip, request_rate_limiter
from src.core.security import (
    TokenData,
    create_access_token,
    get_current_user,
    hash_password_async,
    verify_password_async,
)
from src.storage.models import Tenant, User

router = APIRouter(prefix="/auth", tags=["Authentication & Multi-Tenancy"])


class TenantRegisterRequest(BaseModel):
    company_name: str
    slug: str
    admin_name: str
    admin_email: EmailStr
    admin_password: str


class LoginRequest(BaseModel):
    tenant_slug: str
    email: EmailStr
    password: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    tenant_id: str
    tenant_name: str
    role: str


@router.post("/register-tenant", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register_tenant(
    req: TenantRegisterRequest,
    db: AsyncSession = Depends(get_admin_session),
) -> Any:
    """Register a new isolated company tenant and its primary administrator."""
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Tenant registration is disabled.")
    # Check if slug exists
    res = await db.execute(select(Tenant).where(Tenant.slug == req.slug))
    if res.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Company slug '{req.slug}' is already registered.",
        )

    # 1. Create Tenant
    tenant = Tenant(name=req.company_name, slug=req.slug)
    db.add(tenant)
    await db.flush()

    # 2. Create Admin User
    hashed_pwd = await hash_password_async(req.admin_password)
    admin_user = User(
        tenant_id=tenant.id,
        email=req.admin_email,
        hashed_password=hashed_pwd,
        full_name=req.admin_name,
        role="ADMIN",
    )
    db.add(admin_user)
    await db.commit()
    await db.refresh(admin_user)

    token = create_access_token(
        data={
            "user_id": str(admin_user.id),
            "tenant_id": str(tenant.id),
            "email": admin_user.email,
            "role": admin_user.role,
        }
    )

    return AuthResponse(
        access_token=token,
        user_id=str(admin_user.id),
        tenant_id=str(tenant.id),
        tenant_name=tenant.name,
        role=admin_user.role,
    )


@router.post("/login", response_model=AuthResponse)
async def login(
    req: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_admin_session),
) -> Any:
    """Authenticate a user within their company tenant and issue JWT token."""
    ip = client_ip(request)
    key = hashlib.sha256(
        f"{ip}\0{req.tenant_slug.casefold()}\0{req.email.casefold()}".encode()
    ).hexdigest()
    result = await request_rate_limiter.hit(
        f"rate:login:{key}", settings.login_rate_limit, settings.rate_limit_window_seconds
    )
    if not result.allowed:
        raise CodedHTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts. Try again later.",
            "rate_limited",
            headers={"Retry-After": str(result.retry_after)},
        )
    ip_key = hashlib.sha256(ip.encode()).hexdigest()
    ip_result = await request_rate_limiter.hit(
        f"rate:login:ip:{ip_key}", settings.login_ip_rate_limit, settings.rate_limit_window_seconds
    )
    if not ip_result.allowed:
        raise CodedHTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many login attempts. Try again later.",
            "rate_limited",
            headers={"Retry-After": str(ip_result.retry_after)},
        )
    # Find tenant
    tenant_res = await db.execute(select(Tenant).where(Tenant.slug == req.tenant_slug))
    tenant = tenant_res.scalar_one_or_none()
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid company, email or password",
    )
    if not tenant or not tenant.is_active:
        raise invalid

    # Find user
    user_res = await db.execute(
        select(User).where(User.tenant_id == tenant.id, User.email == req.email)
    )
    user = user_res.scalar_one_or_none()
    if not user or not user.is_active:
        raise invalid
    if not await verify_password_async(req.password, user.hashed_password):
        raise invalid

    token = create_access_token(
        data={
            "user_id": str(user.id),
            "tenant_id": str(tenant.id),
            "email": user.email,
            "role": user.role,
        }
    )

    return AuthResponse(
        access_token=token,
        user_id=str(user.id),
        tenant_id=str(tenant.id),
        tenant_name=tenant.name,
        role=user.role,
    )


@router.get("/me")
async def get_me(current_user: TokenData = Depends(get_current_user)) -> Any:
    """Get profile information for the authenticated user."""
    return current_user.model_dump()
