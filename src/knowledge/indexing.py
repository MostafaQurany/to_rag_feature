"""Chunk indexing: text/documents/committed entities -> embedded, model-tagged chunks."""

import logging
import uuid
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import tenant_context
from src.knowledge.embeddings import EmbeddingDimensionError, get_embedding_provider
from src.storage.models import DocumentChunk, DocumentFile, Entity, SchemaDefinition

logger = logging.getLogger(__name__)

CHUNK_VECTOR_DIM = 1024  # width of document_chunks.embedding
EMBED_BATCH = 64


async def insert_chunks(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
    items: list[tuple[str, dict[str, Any]]],
    publish: bool,
) -> int:
    """Embed ``(content, provenance)`` items and store them tagged with the embedding model."""
    if not items:
        return 0
    embedder = get_embedding_provider()
    if embedder.dimension != CHUNK_VECTOR_DIM:
        raise EmbeddingDimensionError(
            f"Active model produces {embedder.dimension}-dim vectors; the store requires "
            f"{CHUNK_VECTOR_DIM}."
        )

    last_index = (
        await db.execute(
            select(func.max(DocumentChunk.chunk_index)).where(DocumentChunk.file_id == file_id)
        )
    ).scalar_one_or_none() or 0

    written = 0
    for start in range(0, len(items), EMBED_BATCH):
        batch = items[start : start + EMBED_BATCH]
        vectors = await embedder.embed_checked([content for content, _ in batch])
        for offset, ((content, provenance), vector) in enumerate(zip(batch, vectors, strict=True), 1):
            db.add(
                DocumentChunk(
                    tenant_id=tenant_id,
                    file_id=file_id,
                    chunk_index=last_index + start + offset,
                    content=content,
                    token_count=max(1, len(content.split())),
                    provenance=provenance,
                    embedding_provider=embedder.provider_name,
                    embedding_model=embedder.model_name,
                    embedding_version="1.0",
                    embedding_dimension=embedder.dimension,
                    embedding=vector,
                    is_published=publish,
                )
            )
            written += 1
        await db.flush()
    return written


def entity_to_text(schema_name: str, attributes: dict[str, Any]) -> str:
    parts = [f"{k}: {v}" for k, v in attributes.items() if v is not None and v != ""]
    return f"{schema_name} | " + "; ".join(parts)


async def _index_entities(db: AsyncSession, tenant_uuid: uuid.UUID, entities: list[Entity]) -> int:
    """Embed and publish chunks for already-approved entities (replacing older chunks per key)."""
    if not entities:
        return 0
    schema_names = {
        s.id: s.name
        for s in (
            await db.execute(
                select(SchemaDefinition).where(SchemaDefinition.id.in_({e.schema_id for e in entities}))
            )
        ).scalars()
    }
    file_ids = {
        uuid.UUID(str(e.provenance_summary["file_id"]))
        for e in entities
        if e.provenance_summary.get("file_id")
    }
    existing_files = set(
        (await db.execute(select(DocumentFile.id).where(DocumentFile.id.in_(file_ids)))).scalars()
    )

    by_file: dict[uuid.UUID, list[tuple[str, dict[str, Any]]]] = {}
    for e in entities:
        raw_fid = e.provenance_summary.get("file_id")
        if not raw_fid or uuid.UUID(str(raw_fid)) not in existing_files:
            continue
        if e.external_key:  # a newer version replaces the older chunk
            await db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id == tenant_uuid,
                    DocumentChunk.provenance["external_key"].astext == e.external_key,
                    DocumentChunk.provenance["schema_id"].astext == str(e.schema_id),
                )
            )
        name = schema_names.get(e.schema_id, "Record")
        by_file.setdefault(uuid.UUID(str(raw_fid)), []).append(
            (
                entity_to_text(name, e.attributes),
                {
                    "file_name": e.provenance_summary.get("file_name", "import"),
                    "page_no": None,
                    "sheet": e.provenance_summary.get("sheet"),
                    "row": e.provenance_summary.get("row"),
                    "section_title": name,
                    "entity_id": str(e.id),
                    "external_key": e.external_key,
                    "schema_id": str(e.schema_id),
                },
            )
        )

    total = 0
    for file_id, items in by_file.items():
        total += await insert_chunks(db, tenant_uuid, file_id, items, publish=True)
    return total


async def index_committed_job(tenant_id: str, job_id: str) -> int:
    """Index entities written by an approved job. Runs only after human approval."""
    tenant_uuid = uuid.UUID(tenant_id)
    try:
        async with tenant_context(tenant_id) as db:
            entities = list(
                (
                    await db.execute(
                        select(Entity).where(
                            Entity.tenant_id == tenant_uuid,
                            Entity.provenance_summary["import_job_id"].astext == job_id,
                        )
                    )
                ).scalars()
            )
            return await _index_entities(db, tenant_uuid, entities)
    except Exception:
        logger.exception("Indexing of committed job %s failed", job_id)
        return 0


async def reindex_entities(tenant_id: str, entity_ids: list[str]) -> int:
    """Re-index specific entities (used after a rollback restores older versions)."""
    tenant_uuid = uuid.UUID(tenant_id)
    try:
        async with tenant_context(tenant_id) as db:
            entities = list(
                (
                    await db.execute(
                        select(Entity).where(
                            Entity.tenant_id == tenant_uuid,
                            Entity.id.in_([uuid.UUID(i) for i in entity_ids]),
                            Entity.is_current.is_(True),
                        )
                    )
                ).scalars()
            )
            return await _index_entities(db, tenant_uuid, entities)
    except Exception:
        logger.exception("Re-indexing after rollback failed")
        return 0
