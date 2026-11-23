"""Suggested questions built from what this tenant actually has (no model, no fixed list).

Every suggestion has a route that can answer it: "summarise" goes to the per-file summary, counts and
totals go to the exact-SQL path over committed records, and the lookup and document questions go to
hybrid search. Names, fields and key values come from the tenant's own files and schemas, so the chips
change when the data changes.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.storage.models import DocumentChunk, DocumentFile, Entity, SchemaDefinition

MAX_SUGGESTIONS = 6
MAX_DOCS = 2
MAX_SCHEMAS = 2
NUMERIC = {"NUMERIC", "INTEGER"}


def _t(arabic: bool, ar: str, en: str) -> str:
    return ar if arabic else en


async def build_suggestions(db: AsyncSession, tenant_id: str, *, arabic: bool) -> list[str]:
    tenant = uuid.UUID(tenant_id)

    docs = (
        await db.execute(
            select(DocumentFile)
            .where(
                DocumentFile.tenant_id == tenant,
                DocumentFile.id.in_(
                    select(DocumentChunk.file_id).where(
                        DocumentChunk.tenant_id == tenant, DocumentChunk.is_published.is_(True)
                    )
                ),
            )
            .order_by(DocumentFile.created_at.desc())
            .limit(MAX_DOCS)
        )
    ).scalars().all()

    schemas = (
        await db.execute(
            select(SchemaDefinition)
            .options(selectinload(SchemaDefinition.fields))
            .where(
                SchemaDefinition.tenant_id == tenant,
                SchemaDefinition.is_active.is_(True),
                SchemaDefinition.id.in_(
                    select(Entity.schema_id).where(Entity.tenant_id == tenant, Entity.is_current.is_(True))
                ),
            )
            .order_by(SchemaDefinition.name.asc())
            .limit(MAX_SCHEMAS)
        )
    ).scalars().all()

    if not docs and not schemas:
        return []

    out: list[str] = [_t(arabic, "لخّص لي محتوى كل الملفات", "Summarise each of my files")]

    for s in schemas:
        count = (
            await db.execute(
                select(func.count(Entity.id)).where(
                    Entity.tenant_id == tenant, Entity.schema_id == s.id, Entity.is_current.is_(True)
                )
            )
        ).scalar_one()
        if count:
            out.append(_t(arabic, f"كم عدد سجلات {s.name}؟", f"How many {s.name} records are there?"))
        numeric = next((f for f in s.fields if f.data_type in NUMERIC and not f.is_key), None)
        if numeric is not None and count:
            out.append(
                _t(arabic, f"ما إجمالي {numeric.field_name} في {s.name}؟", f"What is the total {numeric.field_name} in {s.name}?")
            )
            out.append(
                _t(arabic, f"ما أعلى قيمة لـ {numeric.field_name}؟", f"What is the highest {numeric.field_name}?")
            )

    for d in docs:
        out.append(_t(arabic, f"ما أهم النقاط في {d.file_name}؟", f"What are the key points of {d.file_name}?"))

    key_schema = next((s for s in schemas if any(f.is_key for f in s.fields)), None)
    if key_schema is not None:
        key_field = next(f.field_name for f in key_schema.fields if f.is_key)
        value = (
            await db.execute(
                select(Entity.attributes[key_field].astext)
                .where(
                    Entity.tenant_id == tenant,
                    Entity.schema_id == key_schema.id,
                    Entity.is_current.is_(True),
                    Entity.attributes[key_field].astext.is_not(None),
                )
                .order_by(Entity.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if value:
            out.append(_t(arabic, f"ما بيانات {key_field} {value}؟", f"Show the record with {key_field} {value}"))

    # keep the order, drop repeats, cap
    unique = list(dict.fromkeys(out))
    return unique[:MAX_SUGGESTIONS]
