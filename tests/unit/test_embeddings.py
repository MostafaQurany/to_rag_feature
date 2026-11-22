import subprocess
import sys

import pytest

from src.knowledge.embeddings import (
    BaseEmbeddingProvider,
    EmbeddingDimensionError,
    MockEmbeddingProvider,
    tokenize,
)
from src.knowledge.hybrid_retriever import build_tsquery


@pytest.mark.asyncio
async def test_mock_embedding_is_stable_across_processes():
    here = (await MockEmbeddingProvider(64).embed_texts(["السداد المبكر"]))[0]
    code = (
        "import asyncio;from src.knowledge.embeddings import MockEmbeddingProvider as M;"
        "print(asyncio.run(M(64).embed_texts(['السداد المبكر']))[0][:5])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == str(here[:5])


@pytest.mark.asyncio
async def test_related_texts_are_closer_than_unrelated():
    p = MockEmbeddingProvider(256)
    a, b, c = await p.embed_texts(["early repayment fee", "fee for early repayment", "satellite orbit"])
    def dot(x: list[float], y: list[float]) -> float:
        return sum(i * j for i, j in zip(x, y, strict=True))

    assert dot(a, b) > 0.5 > dot(a, c)


@pytest.mark.asyncio
async def test_wrong_dimension_is_rejected():
    class Bad(BaseEmbeddingProvider):
        dimension = 8  # type: ignore[assignment]
        model_name = "bad"  # type: ignore[assignment]

        async def embed_texts(self, texts):
            return [[0.0] * 3 for _ in texts]

    with pytest.raises(EmbeddingDimensionError):
        await Bad().embed_checked(["x"])


def test_unknown_provider_raises(monkeypatch):
    from src.core.config import settings
    from src.knowledge.embeddings import get_embedding_provider

    monkeypatch.setattr(settings, "embedding_provider", "local_fastembed")
    with pytest.raises(ValueError):
        get_embedding_provider()


def test_tokenize_and_tsquery():
    assert tokenize("السداد المبكر") == ["سداد", "مبكر"]
    q = build_tsquery("ما هي شروط السداد؟")
    assert "سداد" in q and "|" in q and "هي" not in q.split(" | ")
    assert build_tsquery("?!") == ""
