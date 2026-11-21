"""Hybrid Search & pgvector Cosine Retrieval Engine."""

import uuid
from typing import Any
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.knowledge.embeddings import BaseEmbeddingProvider, get_embedding_provider
from src.storage.models import DocumentChunk


class RetrievedChunk(BaseModel):
    chunk_id: str
    content: str
    similarity_score: float
    file_id: str
    provenance: dict[str, Any]  # {file_name, page_no, section_title}


class HybridRetriever:
    def __init__(self, embedding_provider: BaseEmbeddingProvider | None = None):
        self.embedder = embedding_provider or get_embedding_provider()

    async def search(
        self,
        query: str,
        tenant_id: str,
        db: AsyncSession,
        top_k: int = 5,
        only_published: bool = True,
    ) -> list[RetrievedChunk]:
        """Search published document chunks using pgvector cosine distance filtered by tenant."""
        tenant_uuid = uuid.UUID(tenant_id)

        # 1. Compute query vector
        query_vectors = await self.embedder.embed_texts([query])
        if not query_vectors or not query_vectors[0]:
            return []
        query_vec = query_vectors[0]

        # 2. Convert vector to string representation for SQL
        vec_literal = "[" + ",".join(str(f) for f in query_vec) + "]"

        # 3. Execute pgvector cosine similarity search (<=> operator)
        stmt = text("""
            SELECT 
                id, 
                content, 
                file_id, 
                provenance,
                1 - (embedding <=> CAST(:query_vec AS vector)) AS similarity
            FROM document_chunks
            WHERE tenant_id = :tenant_id
              AND (:only_published = FALSE OR is_published = TRUE)
              AND embedding IS NOT NULL
            ORDER BY embedding <=> CAST(:query_vec AS vector)
            LIMIT :top_k;
        """)

        res = await db.execute(
            stmt,
            {
                "query_vec": vec_literal,
                "tenant_id": tenant_uuid,
                "only_published": only_published,
                "top_k": top_k,
            },
        )
        rows = res.fetchall()

        results: list[RetrievedChunk] = []
        for r in rows:
            results.append(
                RetrievedChunk(
                    chunk_id=str(r[0]),
                    content=r[1],
                    file_id=str(r[2]),
                    provenance=r[3] or {},
                    similarity_score=round(float(r[4]), 4),
                )
            )

        return results


retriever = HybridRetriever()
