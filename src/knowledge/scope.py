"""Which data a question runs over: chosen files, imports, import batches, or a file named in the question.

With thousands of files, "what is the total amount?" must be answerable for one file. A scope is resolved
once per question into the import jobs (for approved records) and the file ids (for document chunks), and
every answer path filters by it: exact SQL, identifier lookup, summaries and retrieval. The answer says
which scope was used, so a wrong guess is visible.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import PurePath

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.storage.models import DocumentFile, ImportJob

MAX_SCOPE_ITEMS = 200


class ScopeRequest(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=MAX_SCOPE_ITEMS)
    job_ids: list[str] = Field(default_factory=list, max_length=MAX_SCOPE_ITEMS)
    batch_ids: list[str] = Field(default_factory=list, max_length=MAX_SCOPE_ITEMS)

    def is_empty(self) -> bool:
        return not (self.file_ids or self.job_ids or self.batch_ids)


@dataclass
class ResolvedScope:
    job_ids: list[uuid.UUID] = field(default_factory=list)
    file_ids: list[uuid.UUID] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    auto: bool = False  # taken from a file name in the question

    def label(self, arabic: bool) -> str:
        shown = ", ".join(self.names[:5]) + (f" (+{len(self.names) - 5})" if len(self.names) > 5 else "")
        if arabic:
            return ("النطاق (من اسم الملف في السؤال): " if self.auto else "النطاق: ") + shown
        return ("Scope (file named in the question): " if self.auto else "Scope: ") + shown


def _uuids(values: list[str]) -> list[uuid.UUID]:
    out = []
    for v in values:
        try:
            out.append(uuid.UUID(v))
        except ValueError:
            continue
    return out


def _stem(name: str) -> str:
    return PurePath(name).stem.casefold()


async def _expand(db: AsyncSession, tenant: uuid.UUID, jobs: set[uuid.UUID], files: set[uuid.UUID]) -> ResolvedScope:
    """Files and their import jobs, both ways, so records and document chunks follow the same choice."""
    if files:
        rows = (
            await db.execute(
                select(DocumentFile.id, DocumentFile.import_job_id).where(
                    DocumentFile.tenant_id == tenant, DocumentFile.id.in_(files)
                )
            )
        ).all()
        jobs |= {j for _, j in rows if j is not None}
    names: list[str] = []
    if jobs:
        job_files = (
            await db.execute(
                select(DocumentFile.id).where(DocumentFile.tenant_id == tenant, DocumentFile.import_job_id.in_(jobs))
            )
        ).scalars()
        files |= set(job_files)
    if files:
        names = sorted(
            {
                n
                for (n,) in (
                    await db.execute(
                        select(DocumentFile.file_name).where(DocumentFile.tenant_id == tenant, DocumentFile.id.in_(files))
                    )
                ).all()
            }
        )
    return ResolvedScope(job_ids=sorted(jobs), file_ids=sorted(files), names=names)


async def resolve_scope(
    db: AsyncSession, tenant_id: str, request: ScopeRequest | None, question: str
) -> ResolvedScope | None:
    """The scope chosen in the UI, else a file the question names by its name, else None (all data)."""
    tenant = uuid.UUID(tenant_id)
    if request is not None and not request.is_empty():
        jobs = set(_uuids(request.job_ids))
        batch_ids = [b for b in request.batch_ids if b]
        if batch_ids:
            batch_jobs = (
                await db.execute(
                    select(ImportJob.id).where(
                        ImportJob.tenant_id == tenant, ImportJob.config["batch_id"].astext.in_(batch_ids)
                    )
                )
            ).scalars()
            jobs |= set(batch_jobs)
        resolved = await _expand(db, tenant, jobs, set(_uuids(request.file_ids)))
        return resolved if (resolved.job_ids or resolved.file_ids) else ResolvedScope(names=["(nothing matched)"])

    # "in loans_march.xlsx, what is the total" / "في ملف قروض مارس": match file names in the question
    low = question.casefold()
    if not re.search(r"\.(xlsx|csv|pdf|docx)\b|ملف|file|sheet|شيت", low):
        return None
    rows = (
        await db.execute(select(DocumentFile.id, DocumentFile.file_name).where(DocumentFile.tenant_id == tenant))
    ).all()
    hits: set[uuid.UUID] = set()
    for row in rows:
        file_id, file_name = row[0], str(row[1])
        stem = _stem(file_name)
        if len(stem) >= 4 and (file_name.casefold() in low or re.search(re.escape(stem), low)):
            hits.add(file_id)
    if not hits:
        return None
    resolved = await _expand(db, tenant, set(), hits)
    resolved.auto = True
    return resolved
