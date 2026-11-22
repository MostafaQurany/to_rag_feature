"""Shared Ollama HTTP helpers: bounded timeouts, retries with backoff and model unloading."""

import logging
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from src.core.config import settings

logger = logging.getLogger(__name__)


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=5.0, read=settings.ollama_read_timeout_s, write=10.0, pool=5.0)


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):  # connect/read timeouts, resets
        return True
    return isinstance(exc, OllamaServerError)


class OllamaServerError(RuntimeError):
    """5xx from Ollama (for example GPU out-of-memory while loading a model)."""


class OllamaRequestError(RuntimeError):
    """Non-retryable 4xx from Ollama (bad model name, bad request)."""


@retry(
    retry=retry_if_exception(_is_transient),
    stop=stop_after_attempt(max(1, settings.ollama_max_attempts)),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=8),
    reraise=True,
)
async def ollama_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=_timeout()) as client:
        resp = await client.post(f"{settings.ollama_base_url.rstrip('/')}{path}", json=payload)
    if resp.status_code >= 500:
        raise OllamaServerError(f"Ollama error {resp.status_code}: {resp.text[:200]}")
    if resp.status_code != 200:
        raise OllamaRequestError(f"Ollama error {resp.status_code}: {resp.text[:200]}")
    data: dict[str, Any] = resp.json()
    return data


async def unload_model(model: str) -> None:
    """Ask Ollama to free a model's memory now (keep_alive 0). Failures are non-fatal."""
    if not settings.ollama_sequential_models or not model:
        return
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0, read=15.0)) as client:
            await client.post(
                f"{settings.ollama_base_url.rstrip('/')}/api/generate",
                json={"model": model, "keep_alive": 0},
            )
    except httpx.HTTPError:
        logger.warning("Could not unload Ollama model %s", model)
