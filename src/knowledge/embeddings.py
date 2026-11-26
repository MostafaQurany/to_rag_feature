"""Pluggable Embedding Generation Service with strict dimension verification."""

import hashlib
import math
import re
from abc import ABC, abstractmethod

from src.core.config import settings
from src.core.gemini_client import gemini_call
from src.core.ollama_client import ollama_post, unload_model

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

    async def embed_query(self, text: str) -> list[float]:
        """Vector for a search question (providers that embed questions differently override this)."""
        return (await self.embed_checked([text]))[0]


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
        # Sequential lifecycle: free the LLM before the embedding model is loaded
        if settings.llm_provider == "ollama":
            await unload_model(settings.llm_model)
        vectors: list[list[float]] = []
        for text in texts:
            data = await ollama_post("/api/embeddings", {"model": self._model, "prompt": text})
            vectors.append(data.get("embedding", []))
        return vectors


class GeminiEmbeddingProvider(BaseEmbeddingProvider):
    """Google Gemini embeddings (``batchEmbedContents``), cut to the configured size.

    ``outputDimensionality`` makes the model return EMBEDDING_DIMENSION values (1024 by default), so the
    existing vector column and indexes are used unchanged. Documents and questions are embedded with
    their own task types (RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY), which is how the model is meant to be
    used for search. Cosine distance does not depend on vector length, so no re-normalisation is needed.
    """

    provider_name = "gemini"

    def __init__(self, model: str | None = None, dimension: int | None = None):
        self._model = model or settings.embedding_model
        self._dim = dimension or settings.embedding_dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_name(self) -> str:
        return self._model

    async def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        vectors: list[list[float]] = []
        size = max(1, settings.gemini_embed_batch)
        for start in range(0, len(texts), size):
            batch = texts[start : start + size]
            data = await gemini_call(
                "POST",
                f"models/{self._model}:batchEmbedContents",
                {
                    "requests": [
                        {
                            "model": f"models/{self._model}",
                            "content": {"parts": [{"text": t}]},
                            "taskType": task,
                            "outputDimensionality": self._dim,
                        }
                        for t in batch
                    ]
                },
            )
            vectors.extend([float(x) for x in e.get("values", [])] for e in data.get("embeddings", []))
        return vectors

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, "RETRIEVAL_DOCUMENT")

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self._embed([text], "RETRIEVAL_QUERY")
        if len(vectors) != 1 or len(vectors[0]) != self._dim:
            raise EmbeddingDimensionError(f"Expected one {self._dim}-dim vector from '{self._model}'.")
        return vectors[0]


def get_embedding_provider() -> BaseEmbeddingProvider:
    name = settings.embedding_provider
    if name == "ollama":
        return OllamaEmbeddingProvider()
    if name == "gemini":
        return GeminiEmbeddingProvider()
    if name == "mock":
        return MockEmbeddingProvider(dimension=settings.embedding_dimension)
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER '{name}'. Use 'ollama', 'gemini' or 'mock'.")
