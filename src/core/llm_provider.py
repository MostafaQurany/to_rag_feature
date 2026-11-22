"""Pluggable Model Provider interface supporting Ollama (local), OpenAI (cloud), and Mock."""

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel

from src.core.config import settings
from src.core.ollama_client import ollama_post, unload_model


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
    return MockLLMProvider()
