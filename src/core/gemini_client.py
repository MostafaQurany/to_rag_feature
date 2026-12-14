"""Google Gemini API over HTTP: bounded timeouts, retries with backoff, the key kept out of URLs and logs.

The key travels in the ``x-goog-api-key`` header only. Rate limits (429), server errors (5xx) and network
failures are retried with exponential backoff (``Retry-After`` honoured when given); any other 4xx is a
caller error and is raised at once. Error messages carry Gemini's own explanation, never the key.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import weakref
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
        self.status = status
        self.message = message
        self.retry_after = retry_after


class GeminiQuotaError(GeminiTransientError):
    """A model's per-day quota is exhausted and must be skipped."""


class GeminiTimeoutError(RuntimeError):
    """The complete Gemini request exceeded its configured time budget."""


def _is_transient(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError | GeminiTransientError) and not isinstance(exc, GeminiQuotaError)


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        return str(body.get("error", {}).get("message") or body)[:300]
    except ValueError:
        return resp.text[:300]


def _is_daily_quota_response(resp: httpx.Response) -> bool:
    """Inspect the full body; quota error details can appear after the displayed message limit."""
    return bool(
        re.search(
            r"(?:per[\s_-]*day|daily).*(?:quota|limit)|(?:quota|limit).*(?:per[\s_-]*day|daily)",
            resp.text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    )


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=5.0, read=settings.gemini_read_timeout_s, write=30.0, pool=5.0)


# Tests replace this with an httpx.MockTransport; production uses the default network transport.
transport: httpx.AsyncBaseTransport | None = None
_clients: weakref.WeakKeyDictionary[Any, tuple[object, httpx.AsyncClient]] = weakref.WeakKeyDictionary()
_clients_lock = threading.Lock()
_exhausted_models: dict[str, float] = {}
_exhausted_lock = threading.Lock()


def reset_exhausted_models() -> None:
    with _exhausted_lock:
        _exhausted_models.clear()


def mark_model_exhausted(model: str) -> None:
    with _exhausted_lock:
        _exhausted_models[model] = asyncio.get_running_loop().time() + settings.gemini_model_cooldown_s


def model_is_exhausted(model: str) -> bool:
    now = asyncio.get_running_loop().time()
    with _exhausted_lock:
        until = _exhausted_models.get(model)
        if until is None:
            return False
        if until <= now:
            _exhausted_models.pop(model, None)
            return False
        return True


async def _client_for_current_loop() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    with _clients_lock:
        current = _clients.get(loop)
    if current is not None and current[0] is transport:
        return current[1]
    if current is not None:
        await current[1].aclose()
    client = httpx.AsyncClient(timeout=_timeout(), transport=transport)
    with _clients_lock:
        _clients[loop] = (transport, client)
    return client


async def _request(method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    key = settings.gemini_api_key
    if not key:
        raise GeminiError(401, "GEMINI_API_KEY is not set")
    url = f"{settings.gemini_base_url.rstrip('/')}/{path.lstrip('/')}"
    client = await _client_for_current_loop()
    resp = await client.request(method, url, json=payload, headers={"x-goog-api-key": key})
    if resp.status_code == 429 or resp.status_code >= 500:
        message = _message(resp)
        retry_after = resp.headers.get("retry-after")
        retry_seconds = float(retry_after) if retry_after and retry_after.isdigit() else None
        if resp.status_code == 429 and _is_daily_quota_response(resp):
            raise GeminiQuotaError(resp.status_code, message, retry_seconds)
        raise GeminiTransientError(resp.status_code, message, retry_seconds)
    if resp.status_code != 200:
        raise GeminiError(resp.status_code, _message(resp))
    data: dict[str, Any] = resp.json()
    return data


async def gemini_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """One Gemini REST call with retries on rate limits, server errors and network failures."""
    async def call_with_retries() -> dict[str, Any]:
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
                    if exc.retry_after:
                        await asyncio.sleep(min(exc.retry_after, settings.gemini_max_request_seconds))
                    logger.warning("Gemini transient error, retrying: %s", exc)
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    try:
        async with asyncio.timeout(settings.gemini_max_request_seconds):
            return await call_with_retries()
    except TimeoutError as exc:
        raise GeminiTimeoutError("Gemini request exceeded its time budget") from exc


async def gemini_reachable(model: str) -> bool | None:
    """True / False for a configured key, None when no key is set (nothing to check)."""
    if not settings.gemini_api_key:
        return None
    try:
        await _request("GET", f"models/{model}", None)
        return True
    except (GeminiError, GeminiTransientError, httpx.HTTPError):
        return False
