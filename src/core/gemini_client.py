"""Google Gemini API over HTTP: bounded timeouts, retries with backoff, the key kept out of URLs and logs.

The key travels in the ``x-goog-api-key`` header only. Rate limits (429), server errors (5xx) and network
failures are retried with exponential backoff (``Retry-After`` honoured when given); any other 4xx is a
caller error and is raised at once. Error messages carry Gemini's own explanation, never the key.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from src.core.config import settings

logger = logging.getLogger(__name__)


class GeminiError(RuntimeError):
    """Gemini refused the request (bad model name, invalid schema, missing key ...): not retried."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Gemini error {status}: {message}")
        self.status = status
        self.message = message


class GeminiTransientError(RuntimeError):
    """429 / 5xx from Gemini: retried."""

    def __init__(self, status: int, message: str, retry_after: float | None) -> None:
        super().__init__(f"Gemini error {status}: {message}")
        self.retry_after = retry_after


def _is_transient(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError | GeminiTransientError)


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        return str(body.get("error", {}).get("message") or body)[:300]
    except ValueError:
        return resp.text[:300]


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=5.0, read=settings.gemini_read_timeout_s, write=30.0, pool=5.0)


# Tests replace this with an httpx.MockTransport; production uses the default network transport.
transport: httpx.AsyncBaseTransport | None = None


async def _request(method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    key = settings.gemini_api_key
    if not key:
        raise GeminiError(401, "GEMINI_API_KEY is not set")
    url = f"{settings.gemini_base_url.rstrip('/')}/{path.lstrip('/')}"
    async with httpx.AsyncClient(timeout=_timeout(), transport=transport) as client:
        resp = await client.request(method, url, json=payload, headers={"x-goog-api-key": key})
    if resp.status_code == 429 or resp.status_code >= 500:
        retry_after = resp.headers.get("retry-after")
        raise GeminiTransientError(
            resp.status_code, _message(resp), float(retry_after) if retry_after and retry_after.isdigit() else None
        )
    if resp.status_code != 200:
        raise GeminiError(resp.status_code, _message(resp))
    data: dict[str, Any] = resp.json()
    return data


async def gemini_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """One Gemini REST call with retries on rate limits, server errors and network failures."""
    async for attempt in AsyncRetrying(
        retry=retry_if_exception(_is_transient),
        stop=stop_after_attempt(max(1, settings.gemini_max_attempts)),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        reraise=True,
    ):
        with attempt:
            try:
                return await _request(method, path, payload)
            except GeminiTransientError as exc:
                if exc.retry_after:  # the server said how long to wait
                    await asyncio.sleep(min(exc.retry_after, 60))
                logger.warning("Gemini transient error, retrying: %s", exc)
                raise
    raise AssertionError("unreachable")  # pragma: no cover


async def gemini_reachable(model: str) -> bool | None:
    """True / False for a configured key, None when no key is set (nothing to check)."""
    if not settings.gemini_api_key:
        return None
    try:
        await _request("GET", f"models/{model}", None)
        return True
    except (GeminiError, GeminiTransientError, httpx.HTTPError):
        return False
