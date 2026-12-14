"""Hybrid retrieval: pgvector cosine search + Postgres full-text search, fused with RRF.

Only chunks produced by the *active* embedding model/dimension are searched, so vectors from
different models are never compared with each other.
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.knowledge.embeddings import BaseEmbeddingProvider, get_embedding_provider, tokenize

RRF_K = 60


class RetrievedChunk(BaseModel):
    chunk_id: str
    content: str
    similarity_score: float  # vector cosine similarity (0 when only a keyword hit)
    file_id: str
    provenance: dict[str, Any]  # {file_name, page_no, section_title}
    fused_score: float = 0.0
    keyword_hit: bool = False


def build_tsquery(query: str) -> str:
    """OR-query over word tokens (original and article-stripped form). '' when no tokens."""
    terms: set[str] = set()
    for raw in re.findall(r"\w+", query.lower(), flags=re.UNICODE):
        terms.add(raw)
    terms.update(tokenize(query))
    safe = sorted(t for t in terms if len(t) > 2 and re.fullmatch(r"\w+", t, flags=re.UNICODE))
    return " | ".join(safe)


class HybridRetriever:
    def __init__(self, embedding_provider: BaseEmbeddingProvider | None = None):
        self._embedder = embedding_provider

    @property
    def embedder(self) -> BaseEmbeddingProvider:
        # Resolved lazily so configuration errors surface per request, not at import time
        return self._embedder or get_embedding_provider()

    async def search(
        self,
        query: str,
        tenant_id: str,
        db: AsyncSession,
        top_k: int = 5,
        only_published: bool = True,
        file_ids: list[uuid.UUID] | None = None,
    ) -> list[RetrievedChunk]:
        """Search chunks of the active embedding model for one tenant (optionally only these files)."""
        tenant_uuid = uuid.UUID(tenant_id)
        top_k = max(1, min(top_k, settings.retrieval_max_top_k))
        candidates = max(top_k * 4, 20)

        embedder = self.embedder
        query_vector = await embedder.embed_query(query)  # question-side task type where the model has one
        vec_literal = "[" + ",".join(repr(float(x)) for x in query_vector) + "]"

        # Filtered HNSW search needs a larger candidate scan. pgvector >= 0.8 also supports iterative
        # scans, which prevents tenant/publication filters from silently discarding nearest neighbours.
        await db.execute(text(f"SET LOCAL hnsw.ef_search = {max(100, candidates * 4)}"))
        vector_version = (
            await db.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        ).scalar_one_or_none()
        if vector_version:
            version = tuple(int(part) for part in re.findall(r"\d+", str(vector_version))[:2])
            if version >= (0, 8):
                await db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))

        base_params: dict[str, Any] = {
            "tenant_id": tenant_uuid,
            "only_published": only_published,
            "model": embedder.model_name,
            "dim": embedder.dimension,
            "limit": candidates,
        }
        in_scope = ""
        if file_ids is not None:
            base_params["file_ids"] = file_ids
            in_scope = "AND file_id = ANY(:file_ids)"

        vector_rows = (
            await db.execute(
                text("""
                    SELECT id, content, file_id, provenance,
                           1 - (embedding <=> CAST(:query_vec AS vector)) AS similarity
                    FROM document_chunks
                    WHERE tenant_id = :tenant_id
                      AND (:only_published = FALSE OR is_published = TRUE)
                      AND embedding IS NOT NULL
                      AND embedding_model = :model
                      AND embedding_dimension = :dim
                      """ + in_scope + """
                    ORDER BY embedding <=> CAST(:query_vec AS vector)
                    LIMIT :limit
                """),
                {**base_params, "query_vec": vec_literal},
            )
        ).fetchall()

        keyword_rows: Sequence[Any] = []
        tsquery = build_tsquery(query)
        if tsquery:
            keyword_rows = (
                await db.execute(
                    text("""
                        SELECT id, content, file_id, provenance,
                               ts_rank(to_tsvector('simple', translate(content, '-_/.:|', '      ')),
                                       to_tsquery('simple', :tsquery)) AS rank
                        FROM document_chunks
                        WHERE tenant_id = :tenant_id
                          AND (:only_published = FALSE OR is_published = TRUE)
                          AND embedding_model = :model
                          AND embedding_dimension = :dim
                          AND to_tsvector('simple', translate(content, '-_/.:|', '      ')) @@ to_tsquery('simple', :tsquery)
                          """ + in_scope + """
                        ORDER BY rank DESC
                        LIMIT :limit
                    """),
                    {**base_params, "tsquery": tsquery},
                )
            ).fetchall()

        merged: dict[str, RetrievedChunk] = {}
        for rank, row in enumerate(vector_rows, start=1):
            similarity = float(row[4])
            if similarity < settings.retrieval_min_similarity:
                continue
            chunk = RetrievedChunk(
                chunk_id=str(row[0]),
                content=row[1],
                file_id=str(row[2]),
                provenance=row[3] or {},
                similarity_score=round(similarity, 4),
            )
            chunk.fused_score += 1.0 / (RRF_K + rank)
            merged[chunk.chunk_id] = chunk

        for rank, row in enumerate(keyword_rows, start=1):
            chunk_id = str(row[0])
            hit = merged.get(chunk_id)
            if hit is None:
                hit = RetrievedChunk(
                    chunk_id=chunk_id,
                    content=row[1],
                    file_id=str(row[2]),
                    provenance=row[3] or {},
                    similarity_score=0.0,
                )
                merged[chunk_id] = hit
            hit.keyword_hit = True
            hit.fused_score += 1.0 / (RRF_K + rank)

        ranked = sorted(merged.values(), key=lambda c: c.fused_score, reverse=True)
        return ranked[:top_k]


retriever = HybridRetriever()
