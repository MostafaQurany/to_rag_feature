"""Detect foreign keys from data: a column whose values all exist as a key in another schema.

Example: a loans sheet's "Borrower Key" holding CUST-001, CUST-002 matches the key `customer_id` of the
Customer schema, so it can reference it instead of being guessed as a name field. Only values already
committed (current entities) count. At least MIN_MATCH_RATIO of the sampled values must be found (a few
orphans are expected, and the reference rule then flags exactly those rows); a column whose values
mostly are not keys is never linked.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.storage.models import Entity, SchemaDefinition

MIN_SAMPLES = 2
MIN_MATCH_RATIO = 0.8


@dataclass(frozen=True)
class DetectedReference:
    schema_name: str
    field_name: str


async def detect_references(
    db: AsyncSession,
    tenant_id: str,
    target_schema: SchemaDefinition,
    samples: dict[str, list[str]],
) -> dict[str, DetectedReference]:
    """column -> the other schema key it points at (only when every sampled value matches)."""
    tenant_uuid = uuid.UUID(tenant_id)
    schemas = (
        await db.execute(
            select(SchemaDefinition)
            .options(selectinload(SchemaDefinition.fields))
            .where(SchemaDefinition.tenant_id == tenant_uuid)
        )
    ).scalars().all()

    ids_by_name: dict[str, list[uuid.UUID]] = {}
    keys: list[tuple[str, str]] = []  # (schema name, key field) of schemas other than the target
    for s in schemas:
        ids_by_name.setdefault(s.name, []).append(s.id)
        if s.name == target_schema.name:
            continue
        for f in s.fields:
            if f.is_key and (s.name, f.field_name) not in keys:
                keys.append((s.name, f.field_name))

    found: dict[str, DetectedReference] = {}
    for column, values in samples.items():
        wanted = {v.strip() for v in values if v and v.strip()}
        if len(wanted) < MIN_SAMPLES:
            continue
        for schema_name, key_field in keys:
            value = Entity.attributes[key_field].astext
            present = set(
                (
                    await db.execute(
                        select(value).where(
                            Entity.tenant_id == tenant_uuid,
                            Entity.schema_id.in_(ids_by_name[schema_name]),
                            Entity.is_current.is_(True),
                            value.in_(wanted),
                        )
                    )
                ).scalars().all()
            )
            if len(present) >= MIN_SAMPLES and len(present) / len(wanted) >= MIN_MATCH_RATIO:
                found[column] = DetectedReference(schema_name, key_field)
                break
    return found
