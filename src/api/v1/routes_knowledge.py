"""AI Knowledge Search and pgvector Retrieval Router."""

import uuid
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.knowledge.chunker import chunker
from src.knowledge.embeddings import get_embedding_provider
from src.knowledge.hybrid_retriever import retriever
from src.knowledge.synthesis import CitedAnswer, synthesizer
from src.storage.models import DocumentChunk, DocumentFile

router = APIRouter(prefix="/knowledge", tags=["AI Knowledge Search & pgvector RAG"])


class KnowledgeQueryRequest(BaseModel):
    query: str
    top_k: int = 5


class IndexDocumentRequest(BaseModel):
    file_id: str
    auto_publish: bool = True


@router.post("/query", response_model=CitedAnswer)
async def query_knowledge_base(
    req: KnowledgeQueryRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Execute hybrid search on pgvector and synthesize answer with source citations."""
    chunks = await retriever.search(
        query=req.query,
        tenant_id=current_user.tenant_id,
        db=db,
        top_k=req.top_k,
        only_published=True,
    )
    answer = await synthesizer.answer_question(query=req.query, context_chunks=chunks)
    return answer


@router.post("/index-text", status_code=status.HTTP_201_CREATED)
async def index_raw_text(
    file_id: str,
    text_content: str,
    section_title: str = "Policy Clause",
    page_number: int = 1,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Directly index text snippet into pgvector for testing and immediate availability."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    file_uuid = parse_uuid(file_id, "file_id")
    embedder = get_embedding_provider()

    vectors = await embedder.embed_texts([text_content])
    vec = vectors[0]

    chunk = DocumentChunk(
        tenant_id=tenant_uuid,
        file_id=file_uuid,
        chunk_index=1,
        content=text_content,
        token_count=len(text_content.split()),
        provenance={"file_name": "policy.pdf", "page_no": page_number, "section_title": section_title},
        embedding_provider="local",
        embedding_model=embedder.model_name,
        embedding_dimension=embedder.dimension,
        embedding=vec,
        is_published=True,
    )
    db.add(chunk)
    await db.commit()
    await db.refresh(chunk)

    return {"status": "indexed", "chunk_id": str(chunk.id), "dimension": len(vec)}
