"""Tenant webhook delivery with retries, deterministic event ids and a delivery log."""

import asyncio
import ipaddress
import logging
import socket
import uuid
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select

from src.core.config import settings
from src.core.database import tenant_context
from src.integrations.webhooks import WebhookEvent, WebhookPublisher
from src.storage.models import WebhookDelivery, WebhookSubscription

logger = logging.getLogger(__name__)

SUPPORTED_EVENTS = {"import_job.approved", "import_job.rolled_back"}
MAX_ATTEMPTS = 3
_EVENT_NAMESPACE = uuid.UUID("6f1c2a7e-3b8d-4d0a-9c55-0b7f4c2e9a11")


def validate_webhook_url(url: str) -> None:
    """Reject non-http(s) URLs and, outside development/test, private/loopback targets (SSRF)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Webhook URL must be an absolute http(s) URL.")
    if settings.app_env in ("development", "test"):
        return
    if parsed.scheme != "https":
        raise ValueError("Webhook URL must use https.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
    except socket.gaierror as exc:
        raise ValueError("Webhook host could not be resolved.") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
            raise ValueError("Webhook URL must not point to a private or loopback address.")


def deterministic_event_id(subscription_id: uuid.UUID, event_name: str, event_key: str) -> str:
    return str(uuid.uuid5(_EVENT_NAMESPACE, f"{subscription_id}:{event_name}:{event_key}"))


async def notify_event(tenant_id: str, event_name: str, payload: dict[str, Any], event_key: str) -> int:
    """Deliver ``event_name`` to every matching active subscription. Returns delivered count."""
    delivered = 0
    try:
        async with tenant_context(tenant_id) as db:
            subs = list(
                (
                    await db.execute(
                        select(WebhookSubscription).where(
                            WebhookSubscription.tenant_id == uuid.UUID(tenant_id),
                            WebhookSubscription.is_active.is_(True),
                        )
                    )
                ).scalars()
            )
            for sub in subs:
                if event_name not in sub.events:
                    continue
                event_id = deterministic_event_id(sub.id, event_name, event_key)
                already = (
                    await db.execute(
                        select(WebhookDelivery).where(
                            WebhookDelivery.subscription_id == sub.id,
                            WebhookDelivery.event_id == event_id,
                        )
                    )
                ).scalar_one_or_none()
                if already is not None and already.status == "DELIVERED":
                    continue  # idempotent: never deliver the same event twice

                event = WebhookEvent(event_name, tenant_id, payload, event_id=event_id)
                publisher = WebhookPublisher(sub.secret)
                attempts = 0
                error: str | None = None
                ok = False
                for attempt in range(MAX_ATTEMPTS):
                    attempts = attempt + 1
                    try:
                        ok = await publisher.dispatch(sub.url, event)
                        error = None if ok else "Receiver did not return a 2xx status."
                    except Exception as exc:
                        ok = False
                        error = f"{type(exc).__name__}"
                    if ok:
                        break
                    await asyncio.sleep(0.5 * (2**attempt))

                record = already or WebhookDelivery(
                    tenant_id=uuid.UUID(tenant_id),
                    subscription_id=sub.id,
                    event_id=event_id,
                    event_name=event_name,
                    status="FAILED",
                )
                record.status = "DELIVERED" if ok else "FAILED"
                record.attempts = (record.attempts or 0) + attempts
                record.last_error = error
                db.add(record)
                delivered += 1 if ok else 0
    except Exception:
        logger.exception("Webhook notification failed for %s", event_name)
    return delivered
