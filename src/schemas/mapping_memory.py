"""Remember confirmed column mappings so a file seen before maps itself.

A mapping is stored when a person confirms it (the import is processed), keyed by the tenant, the target
schema and a fingerprint of the file's header set. Next time:
- the same headers get the same mapping back, every column at full confidence;
- headers that mostly overlap (>= 80%) get the remembered mapping for the columns they share; new columns
  go through the normal suggestion, and the reason says which is which.
A remembered target that no longer exists in the schema is dropped, never forced.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.storage.models import MappingMemory

OVERLAP_MIN = 0.8
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize_header(header: str) -> str:
    """Case, spacing, punctuation and Arabic letter variants do not make a different column."""
    text = unicodedata.normalize("NFKC", str(header)).translate(_ARABIC_DIGITS).casefold()
    text = re.sub("[إأآا]", "ا", text).replace("ى", "ي").replace("ة", "ه").replace("ـ", "")
    return re.sub(r"[\W_]+", " ", text).strip()


def fingerprint(headers: list[str]) -> str:
    keys = sorted({normalize_header(h) for h in headers if normalize_header(h)})
    return hashlib.sha256("\x1f".join(keys).encode("utf-8")).hexdigest()


@dataclass
class Recalled:
    schema_id: uuid.UUID
    overlap: float  # share of this file's headers the remembered file also had
    exact: bool
    mapping: dict[str, str | None]  # this file's header -> remembered field (None = left out last time)


async def remember(
    db: AsyncSession, tenant_id: str, schema_id: uuid.UUID, headers: list[str], mapping: dict[str, str]
) -> None:
    fp = fingerprint(headers)
    tenant = uuid.UUID(tenant_id)
    row = (
        await db.execute(
            select(MappingMemory).where(
                MappingMemory.tenant_id == tenant,
                MappingMemory.schema_id == schema_id,
                MappingMemory.fingerprint == fp,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            MappingMemory(
                tenant_id=tenant, schema_id=schema_id, fingerprint=fp, headers=list(headers), mapping=dict(mapping)
            )
        )
    else:
        row.headers = list(headers)
        row.mapping = dict(mapping)
        row.uses = (row.uses or 0) + 1


async def recall(
    db: AsyncSession,
    tenant_id: str,
    headers: list[str],
    schema_id: uuid.UUID | None = None,
    valid_fields: dict[uuid.UUID, set[str]] | None = None,
) -> list[Recalled]:
    """Remembered mappings that fit these headers, best first (exact match, then overlap, then most used)."""
    wanted = {normalize_header(h): h for h in headers if normalize_header(h)}
    if not wanted:
        return []
    fp = fingerprint(headers)
    q = select(MappingMemory).where(MappingMemory.tenant_id == uuid.UUID(tenant_id))
    if schema_id is not None:
        q = q.where(MappingMemory.schema_id == schema_id)
    out: list[tuple[Recalled, int]] = []
    for mem in (await db.execute(q.order_by(MappingMemory.updated_at.desc()).limit(500))).scalars():
        known = {normalize_header(h): h for h in mem.headers}
        shared = set(wanted) & set(known)
        overlap = len(shared) / len(wanted)
        if mem.fingerprint != fp and overlap < OVERLAP_MIN:
            continue
        fields = (valid_fields or {}).get(mem.schema_id)
        mapping: dict[str, str | None] = {}
        for key in shared:
            target = mem.mapping.get(known[key])
            if target is not None and fields is not None and target not in fields:
                continue  # the field was removed from the schema since
            mapping[wanted[key]] = target
        out.append((Recalled(mem.schema_id, round(overlap, 3), mem.fingerprint == fp, mapping), mem.uses or 0))
    out.sort(key=lambda r: (r[0].exact, r[0].overlap, r[1]), reverse=True)
    seen: set[uuid.UUID] = set()
    best: list[Recalled] = []
    for rec, _ in out:
        if rec.schema_id not in seen:
            seen.add(rec.schema_id)
            best.append(rec)
    return best
