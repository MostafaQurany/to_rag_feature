"""Tenant settings: system status and outbound webhook subscriptions (administrators)."""

import secrets
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.v1.utils import parse_uuid
from src.core.config import settings
from src.core.database import get_db_session
from src.core.gemini_client import gemini_reachable
from src.core.security import TokenData, require_roles
from src.integrations.dispatcher import SUPPORTED_EVENTS, validate_webhook_url
from src.storage.models import WebhookDelivery, WebhookSubscription

router = APIRouter(prefix="/settings", tags=["Settings & Integrations"])
ADMIN = require_roles("ADMIN")


class SystemStatus(BaseModel):
    app_env: str
    storage_backend: str
    task_executor: str
    embedding_provider: str
    embedding_model: str
    embedding_dimension: int
    llm_provider: str
    llm_model: str
    llm_reachable: bool | None
    supported_webhook_events: list[str]


@router.get("/system", response_model=SystemStatus)
async def system_status(current_user: TokenData = Depends(ADMIN)) -> Any:
    """Non-secret runtime configuration and model reachability (Ollama or Gemini; the key is never shown)."""
    reachable: bool | None = None
    if settings.llm_provider == "ollama":
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                reachable = (await client.get(f"{settings.ollama_base_url}/api/tags")).status_code == 200
        except httpx.HTTPError:
            reachable = False
    elif settings.llm_provider == "gemini":
        reachable = bool(await gemini_reachable(settings.llm_model))  # no key counts as unreachable
    return SystemStatus(
        app_env=settings.app_env,
        storage_backend=settings.storage_backend,
        task_executor=settings.task_executor,
        embedding_provider=settings.embedding_provider,
        embedding_model=settings.embedding_model,
        embedding_dimension=settings.embedding_dimension,
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        llm_reachable=reachable,
        supported_webhook_events=sorted(SUPPORTED_EVENTS),
    )


class WebhookCreate(BaseModel):
    url: str = Field(max_length=1024)
    events: list[str] = Field(min_length=1)


class WebhookOut(BaseModel):
    id: str
    url: str
    events: list[str]
    is_active: bool
    secret: str | None = None  # only returned once, at creation


@router.get("/webhooks", response_model=list[WebhookOut])
async def list_webhooks(
    current_user: TokenData = Depends(ADMIN), db: AsyncSession = Depends(get_db_session)
) -> Any:
    rows = (
        await db.execute(
            select(WebhookSubscription)
            .where(WebhookSubscription.tenant_id == uuid.UUID(current_user.tenant_id))
            .order_by(WebhookSubscription.created_at.desc())
        )
    ).scalars()
    return [WebhookOut(id=str(w.id), url=w.url, events=w.events, is_active=w.is_active) for w in rows]


@router.post("/webhooks", response_model=WebhookOut, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    req: WebhookCreate,
    current_user: TokenData = Depends(ADMIN),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    unknown = [e for e in req.events if e not in SUPPORTED_EVENTS]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unsupported events: {unknown}")
    try:
        validate_webhook_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    secret = secrets.token_hex(32)
    sub = WebhookSubscription(
        tenant_id=uuid.UUID(current_user.tenant_id), url=req.url, secret=secret, events=req.events
    )
    db.add(sub)
    await db.commit()
    await db.refresh(sub)
    return WebhookOut(id=str(sub.id), url=sub.url, events=sub.events, is_active=True, secret=secret)


@router.delete("/webhooks/{webhook_id}", status_code=status.HTTP_200_OK)
async def delete_webhook(
    webhook_id: str,
    current_user: TokenData = Depends(ADMIN),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    sub = (
        await db.execute(
            select(WebhookSubscription).where(
                WebhookSubscription.id == parse_uuid(webhook_id, "webhook_id"),
                WebhookSubscription.tenant_id == uuid.UUID(current_user.tenant_id),
            )
        )
    ).scalar_one_or_none()
    if sub is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    await db.delete(sub)
    return {"status": "deleted"}


class DeliveryOut(BaseModel):
    event_id: str
    event_name: str
    status: str
    attempts: int
    last_error: str | None
    subscription_id: str


@router.get("/webhooks/deliveries", response_model=list[DeliveryOut])
async def list_deliveries(
    current_user: TokenData = Depends(ADMIN), db: AsyncSession = Depends(get_db_session)
) -> Any:
    rows = (
        await db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.tenant_id == uuid.UUID(current_user.tenant_id))
            .order_by(WebhookDelivery.created_at.desc())
            .limit(100)
        )
    ).scalars()
    return [
        DeliveryOut(
            event_id=d.event_id,
            event_name=d.event_name,
            status=d.status,
            attempts=d.attempts,
            last_error=d.last_error,
            subscription_id=str(d.subscription_id),
        )
        for d in rows
    ]
