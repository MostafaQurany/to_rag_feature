"""HMAC-SHA256 Signed Outbound Webhook Publisher for Downstream Integrations."""

import hashlib
import hmac
import json
import time
import uuid
from typing import Any

import httpx


class WebhookEvent:
    def __init__(
        self,
        event_name: str,
        tenant_id: str,
        payload: dict[str, Any],
        event_id: str | None = None,
    ):
        # A caller-supplied deterministic id lets receivers de-duplicate retries
        self.event_id = event_id or str(uuid.uuid4())
        self.event_name = event_name
        self.tenant_id = tenant_id
        self.timestamp = int(time.time())
        self.payload = payload

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_name": self.event_name,
            "tenant_id": self.tenant_id,
            "timestamp": self.timestamp,
            "data": self.payload,
        }


class WebhookPublisher:
    def __init__(self, secret_key: str):
        self.secret_key = secret_key.encode("utf-8")

    def generate_signature(self, serialized_body: str) -> str:
        """Compute HMAC-SHA256 hex digest for outbound payload verification."""
        return hmac.new(
            self.secret_key,
            serialized_body.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    async def dispatch(
        self,
        endpoint_url: str,
        event: WebhookEvent,
        timeout: float = 10.0,
    ) -> bool:
        """Deliver signed JSON webhook to target subscriber URL."""
        body_dict = event.to_dict()
        serialized_body = json.dumps(body_dict, default=str)
        signature = self.generate_signature(serialized_body)

        headers = {
            "Content-Type": "application/json",
            "X-Signature-SHA256": signature,
            "X-Tenant-Id": event.tenant_id,
            "X-Event-Id": event.event_id,
            "X-Timestamp": str(event.timestamp),
        }

        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint_url, content=serialized_body, headers=headers)
            return resp.status_code in (200, 201, 202, 204)
