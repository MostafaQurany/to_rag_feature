"""Stable error responses for API clients."""

import httpx
from fastapi import HTTPException


class CodedHTTPException(HTTPException):
    """HTTP error with a machine-readable top-level code."""

    def __init__(self, status_code: int, detail: str, code: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


def error_code_for_model_error(exc: BaseException) -> str:
    """Map provider failures to the public API error vocabulary."""
    from src.core.gemini_client import GeminiError, GeminiQuotaError, GeminiTransientError
    from src.knowledge.embeddings import EmbeddingDimensionError

    message = str(exc).lower()
    if isinstance(exc, GeminiQuotaError) or "quota" in message and "day" in message:
        return "llm_quota"
    if (isinstance(exc, GeminiError) and exc.status == 401) or "api_key is not set" in message:
        return "llm_not_configured"
    if isinstance(exc, GeminiError):
        return "llm_busy"
    if isinstance(exc, GeminiTransientError) or "busy" in message or "unavailable" in message:
        return "llm_busy"
    if isinstance(exc, EmbeddingDimensionError):
        return "search_unavailable"
    if isinstance(exc, (httpx.HTTPError, RuntimeError)):
        return "llm_busy"
    return "search_unavailable"
