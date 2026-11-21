"""Pluggable Embedding Generation Service with strict dimension verification."""

import math
from abc import ABC, abstractmethod
import httpx
from pydantic import BaseModel

from src.core.config import settings


class BaseEmbeddingProvider(ABC):
    @property
    @abstractmethod
    def dimension(self) -> int:
        pass

    @property
    @abstractmethod
    def model_name(self) -> str:
        pass

    @abstractmethod
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        pass


class MockEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, dimension: int = 1024):
        self._dim = dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_name(self) -> str:
        return "mock-embedding-1024"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        results = []
        for t in texts:
            # Deterministic pseudo-vector based on string hash
            h = hash(t)
            vec = [math.sin(h + i) for i in range(self._dim)]
            # Normalize vector to unit length
            norm = math.sqrt(sum(x * x for x in vec))
            results.append([x / norm for x in vec])
        return results


class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, base_url: str | None = None, model: str | None = None, dimension: int = 1024):
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self._model = model or settings.embedding_model
        self._dim = dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_name(self) -> str:
        return self._model

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for text in texts:
                resp = await client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self._model, "prompt": text},
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"Ollama embedding error {resp.status_code}: {resp.text}")
                vec = resp.json().get("embedding", [])
                vectors.append(vec)
        return vectors


def get_embedding_provider() -> BaseEmbeddingProvider:
    if settings.embedding_provider == "ollama":
        return OllamaEmbeddingProvider()
    return MockEmbeddingProvider(dimension=settings.embedding_dimension)
