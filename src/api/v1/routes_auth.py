"""Authentication and Tenant Onboarding Router."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db_session
from src.core.security import (
    TokenData,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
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
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Register a new isolated company tenant and its primary administrator."""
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
    hashed_pwd = hash_password(req.admin_password)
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
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Authenticate a user within their company tenant and issue JWT token."""
    # Find tenant
    tenant_res = await db.execute(select(Tenant).where(Tenant.slug == req.tenant_slug))
    tenant = tenant_res.scalar_one_or_none()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Company '{req.tenant_slug}' not found.",
        )

    # Find user
    user_res = await db.execute(
        select(User).where(User.tenant_id == tenant.id, User.email == req.email)
    )
    user = user_res.scalar_one_or_none()
    if not user or not verify_password(req.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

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
