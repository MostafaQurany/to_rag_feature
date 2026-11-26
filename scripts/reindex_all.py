"""Re-embed every stored chunk with the active embedding model (after switching, e.g. Ollama -> Gemini).

    python scripts/reindex_all.py            # all companies
    python scripts/reindex_all.py --dry-run  # only count what would change

Search reads only chunks made by the active model (EMBEDDING_PROVIDER / EMBEDDING_MODEL), so chunks made
by the previous model stay invisible until re-embedded. The chunk text, its source (file, page, row) and
its published state are kept; only the vector and the model tag change. Nothing is re-parsed, and each
company is processed inside its own tenant context (row-level security stays on). Safe to re-run: it only
touches chunks whose model differs from the active one.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text  # noqa: E402

from src.core.database import tenant_context  # noqa: E402
from src.knowledge.embeddings import get_embedding_provider  # noqa: E402
from src.knowledge.indexing import CHUNK_VECTOR_DIM  # noqa: E402
from src.storage.init_db import admin_engine  # noqa: E402
from src.storage.models import DocumentChunk  # noqa: E402

BATCH = 64


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    embedder = get_embedding_provider()
    if embedder.dimension != CHUNK_VECTOR_DIM:
        print(f"Active model gives {embedder.dimension}-dim vectors; the store needs {CHUNK_VECTOR_DIM}.")
        return 1
    print(f"active model: {embedder.provider_name} / {embedder.model_name} ({embedder.dimension} dims)")

    async with admin_engine.connect() as conn:
        tenants = [str(t) for t in (await conn.execute(text("SELECT id FROM tenants ORDER BY created_at"))).scalars()]

    total = 0
    start = time.time()
    for tenant in tenants:
        async with tenant_context(tenant) as db:
            stale = select(DocumentChunk).where(
                DocumentChunk.embedding_model != embedder.model_name,
            )
            chunks = list((await db.execute(stale)).scalars())
            if not chunks:
                continue
            print(f"tenant {tenant}: {len(chunks)} chunks to re-embed")
            if args.dry_run:
                total += len(chunks)
                continue
            for i in range(0, len(chunks), BATCH):
                batch = chunks[i : i + BATCH]
                vectors = await embedder.embed_checked([c.content for c in batch])
                for chunk, vector in zip(batch, vectors, strict=True):
                    chunk.embedding = vector
                    chunk.embedding_provider = embedder.provider_name
                    chunk.embedding_model = embedder.model_name
                    chunk.embedding_dimension = embedder.dimension
                await db.flush()
                total += len(batch)
            await db.commit()
    verb = "would re-embed" if args.dry_run else "re-embedded"
    print(f"{verb} {total} chunks in {time.time() - start:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
