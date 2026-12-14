"""Pluggable model provider: Ollama (local GPU), Google Gemini (API, no GPU needed), and Mock."""

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel

from src.core.config import settings
from src.core.gemini_client import (
    GeminiError,
    GeminiQuotaError,
    GeminiTimeoutError,
    GeminiTransientError,
    gemini_call,
    mark_model_exhausted,
    model_is_exhausted,
)
from src.core.ollama_client import ollama_post, unload_model

logger = logging.getLogger(__name__)


class LLMResponse(BaseModel):
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str


class BaseLLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        """Generate response from LLM."""
        pass


class OllamaProvider(BaseLLMProvider):
    def __init__(self, base_url: str | None = None, model: str | None = None):
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.llm_model

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "options": {
                "temperature": temperature,
                "num_ctx": settings.ollama_num_ctx,
            },
            "stream": False,
            "think": settings.ollama_think,
        }
        if json_schema:
            payload["format"] = json_schema

        # Sequential lifecycle: free the embedding model before the LLM is loaded
        if settings.embedding_provider == "ollama":
            await unload_model(settings.embedding_model)
        data = await ollama_post("/api/chat", payload)

        content = data.get("message", {}).get("content", "")
        prompt_tokens = data.get("prompt_eval_count", 0)
        completion_tokens = data.get("eval_count", 0)

        return LLMResponse(
            content=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=self.model,
        )


class GeminiProvider(BaseLLMProvider):
    """Google Gemini (``models/{model}:generateContent``): the same contract as the local model.

    With a JSON schema the reply is constrained to JSON (``responseJsonSchema``); a model that refuses the
    schema is asked again with JSON output only and the schema in the prompt. Callers validate the reply
    either way. A reply blocked by safety filters comes back empty, which callers treat as "no answer".
    """

    def __init__(self, model: str | None = None, fallbacks: list[str] | None = None):
        self.model = model or settings.llm_model
        if fallbacks is None:
            fallbacks = [m.strip() for m in settings.gemini_fallback_models.split(",") if m.strip()]
        self.fallbacks = [m for m in fallbacks if m != self.model]

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        """The primary model; when it stays overloaded or out of quota, the next fallback model."""
        async def generate_from_models() -> LLMResponse:
            models = [self.model, *self.fallbacks]
            available = [model for model in models if not model_is_exhausted(model)]
            if not available:
                raise GeminiQuotaError(429, "All configured Gemini models are exhausted for the cooldown period", None)
            for i, model in enumerate(available):
                try:
                    return await self._generate(model, prompt, system_prompt, json_schema, temperature)
                except GeminiQuotaError:
                    mark_model_exhausted(model)
                    if i == len(available) - 1:
                        raise
                    logger.warning("Gemini model %s is out of daily quota; trying %s", model, available[i + 1])
                except GeminiTransientError:
                    if i == len(available) - 1:
                        raise
                    logger.warning("Gemini model %s unavailable after retries; trying %s", model, available[i + 1])
            raise AssertionError("unreachable")  # pragma: no cover

        try:
            async with asyncio.timeout(settings.gemini_max_request_seconds):
                return await generate_from_models()
        except TimeoutError as exc:
            raise GeminiTimeoutError("Gemini request exceeded its time budget") from exc

    async def _generate(
        self,
        model: str,
        prompt: str,
        system_prompt: str | None,
        json_schema: dict[str, Any] | None,
        temperature: float,
    ) -> LLMResponse:
        config: dict[str, Any] = {"temperature": temperature}
        if json_schema:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = json_schema
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        path = f"models/{model}:generateContent"
        try:
            data = await gemini_call("POST", path, body)
        except GeminiError as exc:
            if not json_schema or exc.status != 400:
                raise
            # schema features this model does not accept: JSON mode, schema described in the prompt
            config.pop("responseJsonSchema", None)
            body["contents"][0]["parts"][0]["text"] = (
                f"{prompt}\n\nReply with only a JSON object that matches this JSON schema:\n{json.dumps(json_schema)}"
            )
            data = await gemini_call("POST", path, body)

        candidates = data.get("candidates") or []
        parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
        content = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            content=content,
            prompt_tokens=int(usage.get("promptTokenCount", 0)),
            completion_tokens=int(usage.get("candidatesTokenCount", 0)),
            model=model,
        )


class MockLLMProvider(BaseLLMProvider):
    def __init__(self, canned_response: str | None = None):
        self.canned_response = canned_response or "{}"

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        return LLMResponse(
            content=self.canned_response,
            prompt_tokens=50,
            completion_tokens=30,
            model="mock-provider",
        )


def get_llm_provider() -> BaseLLMProvider:
    if settings.llm_provider == "ollama":
        return OllamaProvider()
    if settings.llm_provider == "gemini":
        return GeminiProvider()
    return MockLLMProvider()
