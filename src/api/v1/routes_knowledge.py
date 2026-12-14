"""AI Knowledge Search and pgvector Retrieval Router."""

import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.v1.utils import parse_uuid
from src.core.api_errors import CodedHTTPException, error_code_for_model_error
from src.core.config import settings
from src.core.database import get_db_session
from src.core.gemini_client import GeminiQuotaError
from src.core.rate_limit import request_rate_limiter
from src.core.security import TokenData, get_current_user, require_roles
from src.knowledge.chunker import chunker
from src.knowledge.embeddings import EmbeddingDimensionError
from src.knowledge.entity_lookup import identifiers_in, lookup_entities
from src.knowledge.hybrid_retriever import retriever
from src.knowledge.indexing import insert_chunks
from src.knowledge.scope import ScopeRequest, resolve_scope
from src.knowledge.structured_query import is_arabic, looks_analytical, try_structured_answer
from src.knowledge.suggestions import build_suggestions
from src.knowledge.summarize import looks_like_summary, summarize_documents
from src.knowledge.synthesis import CitedAnswer, synthesizer
from src.parsers import get_parser_for_file
from src.storage.file_store import file_store
from src.storage.models import DocumentChunk, DocumentFile, ImportJob

router = APIRouter(prefix="/knowledge", tags=["AI Knowledge Search & pgvector RAG"])

REVIEW_ROLES = ("ADMIN", "REVIEWER")


class KnowledgeQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=settings.retrieval_max_top_k)
    scope: ScopeRequest | None = None  # files / imports / batches the question runs over (default: all)


class IndexTextRequest(BaseModel):
    file_id: str
    text_content: str = Field(min_length=1, max_length=20000)
    section_title: str = "Clause"
    page_number: int | None = Field(default=None, ge=1)


class IndexResponse(BaseModel):
    status: str
    chunks: int
    published: bool


def publication_result(chunks: int) -> IndexResponse:
    if chunks == 0:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT,
            "No chunks exist for this file; index the file before publishing.",
            "search_unavailable",
        )
    return IndexResponse(status="published", chunks=chunks, published=True)


async def _enforce_knowledge_rate_limit(tenant_id: str) -> None:
    result = await request_rate_limiter.hit(
        f"rate:knowledge:{tenant_id}", settings.knowledge_rate_limit, settings.rate_limit_window_seconds
    )
    if not result.allowed:
        raise CodedHTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many knowledge queries. Try again later.",
            "rate_limited",
            headers={"Retry-After": str(result.retry_after)},
        )


async def _reserve_daily_question(tenant_id: str) -> None:
    if settings.ai_daily_question_limit <= 0:
        return
    from datetime import UTC, datetime

    day = datetime.now(UTC).date().isoformat()
    result = await request_rate_limiter.hit(
        f"rate:ai-daily:{tenant_id}:{day}", settings.ai_daily_question_limit, 86400
    )
    if not result.allowed:
        raise CodedHTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "The tenant daily AI question limit has been reached.",
            "daily_limit",
            headers={"Retry-After": str(result.retry_after)},
        )


async def _get_file(db: AsyncSession, current_user: TokenData, file_id: str) -> DocumentFile:
    res = await db.execute(
        select(DocumentFile).where(
            DocumentFile.id == parse_uuid(file_id, "file_id"),
            DocumentFile.tenant_id == uuid.UUID(current_user.tenant_id),
        )
    )
    file_row = res.scalar_one_or_none()
    if not file_row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return file_row


class FileSummary(BaseModel):
    id: str
    file_name: str
    file_size_bytes: int
    chunks: int
    published_chunks: int


@router.get("/files", response_model=list[FileSummary])
async def list_document_files(
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Uploaded documents (not spreadsheets) with their indexing and publication state."""
    published = func.coalesce(func.sum(case((DocumentChunk.is_published.is_(True), 1), else_=0)), 0)
    rows = (
        await db.execute(
            select(DocumentFile, func.count(DocumentChunk.id), published)
            .outerjoin(DocumentChunk, DocumentChunk.file_id == DocumentFile.id)
            .where(
                DocumentFile.tenant_id == uuid.UUID(current_user.tenant_id),
                DocumentFile.detected_type != "SPREADSHEET",
            )
            .group_by(DocumentFile.id)
            .order_by(DocumentFile.created_at.desc())
        )
    ).all()
    return [
        FileSummary(
            id=str(f.id),
            file_name=f.file_name,
            file_size_bytes=f.file_size_bytes,
            chunks=int(chunks),
            published_chunks=int(pub),
        )
        for f, chunks, pub in rows
    ]


@router.post("/query", response_model=CitedAnswer)
async def query_knowledge_base(
    req: KnowledgeQueryRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Exact SQL for counts/sums/extremes/filters; otherwise hybrid search answered with citations.

    A scope (chosen files, imports or batches, or a file named in the question) limits every path.
    """
    await _enforce_knowledge_rate_limit(current_user.tenant_id)
    model_reserved = False

    async def reserve_model_request() -> None:
        nonlocal model_reserved
        if not model_reserved:
            await _reserve_daily_question(current_user.tenant_id)
            model_reserved = True

    arabic = is_arabic(req.query)
    scope = await resolve_scope(db, current_user.tenant_id, req.scope, req.query)
    jobs = scope.job_ids if scope is not None else None
    files = scope.file_ids if scope is not None else None
    scope_label = scope.label(arabic) if scope is not None else None

    def scoped(answer: CitedAnswer) -> CitedAnswer:
        answer.scope = scope_label
        return answer

    if looks_like_summary(req.query):
        try:
            summary = await summarize_documents(
                db,
                current_user.tenant_id,
                arabic=arabic,
                file_ids=files,
                job_ids=jobs,
                before_model_call=reserve_model_request,
            )
        except GeminiQuotaError as exc:
            raise CodedHTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The language model daily quota is exhausted. Try again later.",
                "llm_quota",
            ) from exc
        if summary is not None:
            return scoped(
                CitedAnswer(
                    query=req.query,
                    answer=summary.answer,
                    citations=summary.citations,
                    is_grounded=True,
                    method="document_summary",
                    note=summary.note,
                )
            )
    # "show contract LN-00000007": an identifier and no count/total wording is a direct lookup (milliseconds);
    # asking the query planner first costs a model call for nothing
    if identifiers_in(req.query) and not looks_analytical(req.query):
        early = await lookup_entities(db, current_user.tenant_id, req.query, arabic=arabic, job_ids=jobs)
        if early is not None:
            return scoped(
                CitedAnswer(
                    query=req.query,
                    answer=early.answer,
                    citations=early.citations,
                    is_grounded=True,
                    method="entity_lookup",
                    note=early.note,
                )
            )
    try:
        exact = await try_structured_answer(
            db,
            current_user.tenant_id,
            req.query,
            job_ids=jobs,
            before_model_call=reserve_model_request,
        )
    except GeminiQuotaError as exc:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The language model daily quota is exhausted. Try again later.",
            "llm_quota",
        ) from exc
    if exact is not None:
        return scoped(
            CitedAnswer(
                query=req.query,
                answer=exact.answer,
                citations=exact.citations,
                is_grounded=True,
                method="structured_sql",
                note=exact.note,
            )
        )
    record = await lookup_entities(db, current_user.tenant_id, req.query, arabic=arabic, job_ids=jobs)
    if record is not None:
        return scoped(
            CitedAnswer(
                query=req.query,
                answer=record.answer,
                citations=record.citations,
                is_grounded=True,
                method="entity_lookup",
                note=record.note,
            )
        )
    await reserve_model_request()
    try:
        chunks = await retriever.search(
            query=req.query,
            tenant_id=current_user.tenant_id,
            db=db,
            top_k=req.top_k,
            only_published=True,
            file_ids=files,
        )
    except (EmbeddingDimensionError, ValueError, RuntimeError) as exc:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Search backend unavailable: {exc}",
            error_code_for_model_error(exc),
        ) from exc
    try:
        answer = await synthesizer.answer_question(query=req.query, context_chunks=chunks)
    except (RuntimeError, httpx.HTTPError) as exc:
        # the language model is busy, out of quota or unreachable: say so instead of failing with a 500
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            (
                "نموذج اللغة غير متاح الآن (ضغط أو انتهاء الحصة). حاول مرة أخرى بعد قليل."
                if arabic
                else "The language model is unavailable right now (busy or out of quota). Try again shortly."
            ),
            error_code_for_model_error(exc),
        ) from exc
    # Only warn when the question needs the whole table (counts, "all rows", ...) and exact SQL declined:
    # a plain lookup of one record is fully answered by its top matches and needs no caveat.
    if answer.is_grounded and looks_analytical(req.query) and any("sheet" in c.provenance for c in chunks):
        n = len(chunks)
        answer.note = (
            f"هذه الإجابة من أقرب {n} صفوف فقط وقد لا تشمل كل السجلات. لحصر كل السجلات اسأل مثلاً: «كم عدد ...؟» أو «اعرض كل ...»."
            if is_arabic(req.query)
            else f"Based on the {n} closest rows only; it may not cover every record. To cover all records ask e.g. 'how many ...' or 'list all ...'."
        )
    return scoped(answer)


class ScopeOption(BaseModel):
    kind: str  # file | batch
    id: str
    label: str
    detail: str


@router.get("/scope-options", response_model=list[ScopeOption])
async def scope_options(
    q: str = "",
    limit: int = 20,
    offset: int = 0,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Files and import batches matching a search, paged on the server (works with thousands of files)."""
    tenant = uuid.UUID(current_user.tenant_id)
    limit = max(1, min(limit, 50))
    like = f"%{q.strip()}%"
    files = (
        await db.execute(
            select(DocumentFile.id, DocumentFile.file_name, DocumentFile.detected_type, DocumentFile.created_at)
            .where(DocumentFile.tenant_id == tenant, DocumentFile.file_name.ilike(like))
            .order_by(DocumentFile.created_at.desc())
            .offset(max(offset, 0))
            .limit(limit)
        )
    ).all()
    out = [
        ScopeOption(
            kind="file",
            id=str(fid),
            label=name,
            detail=f"{'spreadsheet' if kind == 'SPREADSHEET' else 'document'} · {created.date().isoformat()}",
        )
        for fid, name, kind, created in files
    ]
    if offset == 0:
        batch = ImportJob.config["batch_id"].astext
        batches = (
            await db.execute(
                select(batch, func.min(ImportJob.title), func.count())
                .where(ImportJob.tenant_id == tenant, batch.isnot(None), ImportJob.title.ilike(like))
                .group_by(batch)
                .limit(10)
            )
        ).all()
        out += [
            ScopeOption(kind="batch", id=str(b), label=title, detail=f"workbook batch · {n} imports")
            for b, title, n in batches
        ]
    return out


@router.get("/suggestions", response_model=list[str])
async def suggested_questions(
    lang: str = "ar",
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Questions built from this tenant's own documents, schemas and records (empty when it has none)."""
    return await build_suggestions(db, current_user.tenant_id, arabic=lang != "en")


@router.post("/index-text", response_model=IndexResponse, status_code=status.HTTP_201_CREATED)
async def index_raw_text(
    req: IndexTextRequest,
    current_user: TokenData = Depends(require_roles(*REVIEW_ROLES)),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Index a text snippet for an existing file. Unpublished until explicitly published."""
    file_row = await _get_file(db, current_user, req.file_id)
    try:
        count = await insert_chunks(
            db,
            uuid.UUID(current_user.tenant_id),
            file_row.id,
            [
                (
                    req.text_content,
                    {
                        "file_id": str(file_row.id),
                        "file_name": file_row.file_name,
                        "page_no": req.page_number,
                        "section_title": req.section_title,
                    },
                )
            ],
            publish=False,
        )
    except (EmbeddingDimensionError, ValueError, RuntimeError) as exc:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            str(exc),
            error_code_for_model_error(exc),
        ) from exc
    return IndexResponse(status="indexed", chunks=count, published=False)


@router.post("/files/{file_id}/index", response_model=IndexResponse, status_code=status.HTTP_201_CREATED)
async def index_document_file(
    file_id: str,
    current_user: TokenData = Depends(require_roles(*REVIEW_ROLES)),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Parse an uploaded PDF/DOCX (Docling), chunk it with real page numbers, embed it."""
    file_row = await _get_file(db, current_user, file_id)
    if file_row.detected_type == "SPREADSHEET":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Spreadsheets are imported through the import wizard, not indexed as text.",
        )
    already = (
        await db.execute(select(DocumentChunk.id).where(DocumentChunk.file_id == file_row.id).limit(1))
    ).first()
    if already:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="File is already indexed; delete it first."
        )

    try:
        parser = get_parser_for_file(file_row.file_name)
        parsed = await parser.parse(
            await file_store.materialize(file_row.storage_path), str(file_row.id), file_row.file_name
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not parse document: {type(exc).__name__}",
        ) from exc

    text_chunks = chunker.chunk_document(parsed)
    if not text_chunks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No text found in document."
        )
    try:
        count = await insert_chunks(
            db,
            uuid.UUID(current_user.tenant_id),
            file_row.id,
            [(c.content, c.provenance) for c in text_chunks],
            publish=False,
        )
    except (EmbeddingDimensionError, ValueError, RuntimeError) as exc:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            str(exc),
            error_code_for_model_error(exc),
        ) from exc
    return IndexResponse(status="indexed", chunks=count, published=False)


@router.post("/files/{file_id}/publish", response_model=IndexResponse)
async def publish_file_chunks(
    file_id: str,
    current_user: TokenData = Depends(require_roles(*REVIEW_ROLES)),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Publication gate: make a file's chunks visible to search."""
    file_row = await _get_file(db, current_user, file_id)
    res = await db.execute(
        update(DocumentChunk)
        .where(
            DocumentChunk.file_id == file_row.id,
            DocumentChunk.tenant_id == uuid.UUID(current_user.tenant_id),
        )
        .values(is_published=True)
    )
    return publication_result(int(res.rowcount or 0))  # type: ignore[attr-defined]


@router.post("/files/{file_id}/unpublish", response_model=IndexResponse)
async def unpublish_file_chunks(
    file_id: str,
    current_user: TokenData = Depends(require_roles(*REVIEW_ROLES)),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Revoke a file: its chunks stop being returned by search but are kept."""
    file_row = await _get_file(db, current_user, file_id)
    res = await db.execute(
        update(DocumentChunk)
        .where(
            DocumentChunk.file_id == file_row.id,
            DocumentChunk.tenant_id == uuid.UUID(current_user.tenant_id),
        )
        .values(is_published=False)
    )
    return IndexResponse(status="unpublished", chunks=int(res.rowcount or 0), published=False)  # type: ignore[attr-defined]


@router.delete("/files/{file_id}", status_code=status.HTTP_200_OK)
async def delete_file_and_chunks(
    file_id: str,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Hard-delete a file's chunks, its database record and the stored binary."""
    file_row = await _get_file(db, current_user, file_id)
    chunks = await db.execute(
        delete(DocumentChunk).where(
            DocumentChunk.file_id == file_row.id,
            DocumentChunk.tenant_id == uuid.UUID(current_user.tenant_id),
        )
    )
    storage_path = file_row.storage_path
    await db.delete(file_row)
    await db.commit()
    # a workbook split into one import per table stores its binary once: keep it while another uses it
    still_used = (
        await db.execute(select(DocumentFile.id).where(DocumentFile.storage_path == storage_path).limit(1))
    ).first()
    if still_used is None:
        await file_store.delete(storage_path)
    return {"status": "deleted", "chunks_removed": int(chunks.rowcount or 0)}  # type: ignore[attr-defined]
