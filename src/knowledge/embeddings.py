"""Pluggable Embedding Generation Service with strict dimension verification."""

import hashlib
import math
import re
from abc import ABC, abstractmethod

import httpx

from src.core.config import settings

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens; a leading Arabic definite article 'ال' is stripped."""
    tokens: list[str] = []
    for tok in _TOKEN_RE.findall(text.lower()):
        if len(tok) > 3 and tok.startswith("ال"):
            tok = tok[2:]
        tokens.append(tok)
    return tokens


class EmbeddingDimensionError(RuntimeError):
    """Provider returned vectors that do not match its declared dimension."""


class BaseEmbeddingProvider(ABC):
    provider_name: str = "unknown"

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

    async def embed_checked(self, texts: list[str]) -> list[list[float]]:
        """Embed and verify every vector has exactly ``dimension`` components."""
        vectors = await self.embed_texts(texts)
        if len(vectors) != len(texts):
            raise EmbeddingDimensionError("Provider returned a different number of vectors.")
        for vec in vectors:
            if len(vec) != self.dimension:
                raise EmbeddingDimensionError(
                    f"Expected {self.dimension}-dim vectors from '{self.model_name}', got {len(vec)}."
                )
        return vectors


class MockEmbeddingProvider(BaseEmbeddingProvider):
    """Deterministic hashed bag-of-words embedding for development and tests.

    Stable across processes (sha256, not ``hash()``). Texts sharing words get a positive
    cosine similarity, unrelated texts get ~0, so retrieval behaves sensibly without a model.
    """

    provider_name = "mock"

    def __init__(self, dimension: int = 1024):
        self._dim = dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_name(self) -> str:
        return settings.embedding_model

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for tok in tokenize(text):
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0.0:
            vec[0] = 1.0  # empty text: arbitrary but valid unit vector
            return vec
        return [x / norm for x in vec]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    provider_name = "ollama"

    def __init__(self, base_url: str | None = None, model: str | None = None, dimension: int | None = None):
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self._model = model or settings.embedding_model
        self._dim = dimension or settings.embedding_dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_name(self) -> str:
        return self._model

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for text in texts:
                resp = await client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self._model, "prompt": text},
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"Ollama embedding error {resp.status_code}: {resp.text}")
                vectors.append(resp.json().get("embedding", []))
        return vectors


def get_embedding_provider() -> BaseEmbeddingProvider:
    name = settings.embedding_provider
    if name == "ollama":
        return OllamaEmbeddingProvider()
    if name == "mock":
        return MockEmbeddingProvider(dimension=settings.embedding_dimension)
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER '{name}'. Use 'ollama' or 'mock'.")
