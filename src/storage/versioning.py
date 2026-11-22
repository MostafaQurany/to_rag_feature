"""Entity versioning for full-snapshot and delta imports.

Rules:
* Records with a business key (schema fields flagged ``is_key``) are matched against the
  current entity of the same key. Unchanged rows create nothing; changed rows supersede the
  current version (``is_current`` -> False) and insert ``version + 1``.
* Records without a key can never be matched, so they are always inserted as version 1.
* DELTA never touches entities missing from the file.
* FULL_SNAPSHOT reports current entities that are missing from the file. They are only
  retired (soft, ``is_current = False``, row kept) when the reviewer explicitly confirms.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.storage.models import Entity, EntityCorrection, ImportJob, StagingRecord
from src.validation.dedup import entity_deduplicator


class DuplicateKeyError(ValueError):
    """Two staging records in one job share the same business key."""


class DeletionsNotConfirmedError(ValueError):
    """A full snapshot would retire existing entities and the reviewer has not confirmed."""

    def __init__(self, missing_count: int) -> None:
        super().__init__(
            f"{missing_count} existing records are absent from this full snapshot. "
            "Re-submit with confirm_deletions=true to retire them."
        )
        self.missing_count = missing_count


@dataclass
class CommitStats:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    retired: int = 0
    missing_from_snapshot: int = 0
    entity_ids: list[uuid.UUID] = field(default_factory=list)  # created by this commit
    superseded_ids: list[uuid.UUID] = field(default_factory=list)  # older versions made non-current
    retired_ids: list[uuid.UUID] = field(default_factory=list)  # retired by a full snapshot

    @property
    def written(self) -> int:
        return self.created + self.updated


def _same_attributes(old: dict[str, object], new: dict[str, object]) -> bool:
    keys = set(old) | set(new)
    return all(str(old.get(k)) == str(new.get(k)) for k in keys)


async def commit_records(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    job: ImportJob,
    records: list[StagingRecord],
    key_fields_by_schema: dict[uuid.UUID, list[str]],
    confirm_deletions: bool = False,
) -> CommitStats:
    """Write staging records into ``entities`` honouring the job's import mode."""
    stats = CommitStats()
    keyed: dict[tuple[uuid.UUID, str], StagingRecord] = {}
    unkeyed: list[StagingRecord] = []

    for rec in records:
        key_fields = key_fields_by_schema.get(rec.schema_id, [])
        if not key_fields:
            unkeyed.append(rec)
            continue
        ext_key = entity_deduplicator.compute_composite_key(rec.normalized_payload, key_fields)
        marker = (rec.schema_id, ext_key)
        if marker in keyed:
            raise DuplicateKeyError(
                f"Rows {keyed[marker].row_index} and {rec.row_index} share the same business key."
            )
        keyed[marker] = rec

    # Current entities for the affected schemas (one query per schema)
    current: dict[tuple[uuid.UUID, str], Entity] = {}
    for schema_id in {sid for sid, _ in keyed}:
        res = await db.execute(
            select(Entity)
            .where(
                Entity.tenant_id == tenant_id,
                Entity.schema_id == schema_id,
                Entity.is_current.is_(True),
                Entity.external_key.is_not(None),
            )
            .with_for_update()
        )
        for ent in res.scalars().all():
            assert ent.external_key is not None
            current[(ent.schema_id, ent.external_key)] = ent

    if job.import_mode == "FULL_SNAPSHOT":
        incoming_schemas = {sid for sid, _ in keyed}
        missing = [
            ent
            for (sid, ext_key), ent in current.items()
            if sid in incoming_schemas and (sid, ext_key) not in keyed
        ]
        stats.missing_from_snapshot = len(missing)
        if missing and not confirm_deletions:
            raise DeletionsNotConfirmedError(len(missing))
        for ent in missing:
            ent.is_current = False
            stats.retired += 1
            stats.retired_ids.append(ent.id)

    new_entities: list[tuple[StagingRecord, Entity]] = []

    def _provenance(rec: StagingRecord) -> dict[str, object]:
        return {**rec.provenance_pointer, "import_job_id": str(job.id)}

    for (schema_id, ext_key), rec in keyed.items():
        existing = current.get((schema_id, ext_key))
        if existing is None:
            entity = Entity(
                tenant_id=tenant_id,
                schema_id=schema_id,
                external_key=ext_key,
                attributes=rec.normalized_payload,
                raw_source_values=rec.raw_payload,
                provenance_summary=_provenance(rec),
                version=1,
                is_current=True,
            )
            stats.created += 1
        elif _same_attributes(existing.attributes, rec.normalized_payload):
            stats.unchanged += 1
            continue
        else:
            existing.is_current = False
            stats.superseded_ids.append(existing.id)
            entity = Entity(
                tenant_id=tenant_id,
                schema_id=schema_id,
                external_key=ext_key,
                attributes=rec.normalized_payload,
                raw_source_values=rec.raw_payload,
                provenance_summary=_provenance(rec),
                version=existing.version + 1,
                is_current=True,
            )
            stats.updated += 1
        db.add(entity)
        new_entities.append((rec, entity))

    for rec in unkeyed:
        entity = Entity(
            tenant_id=tenant_id,
            schema_id=rec.schema_id,
            external_key=None,
            attributes=rec.normalized_payload,
            raw_source_values=rec.raw_payload,
            provenance_summary=_provenance(rec),
            version=1,
            is_current=True,
        )
        db.add(entity)
        new_entities.append((rec, entity))
        stats.created += 1

    await db.flush()

    # Link audit corrections made in staging to the entity they produced
    for rec, entity in new_entities:
        stats.entity_ids.append(entity.id)
        corr_res = await db.execute(
            select(EntityCorrection).where(
                EntityCorrection.staging_record_id == rec.id,
                EntityCorrection.tenant_id == tenant_id,
            )
        )
        for corr in corr_res.scalars().all():
            corr.entity_id = entity.id

    return stats
