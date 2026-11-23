"""Staging Records Management and Human Approval State Machine.

Job lifecycle relevant here:  STAGING --(approve)--> COMMITTED.
Corrections are only accepted while a job is in STAGING. Approval is idempotent: a second
call on a COMMITTED job creates nothing and reports the original result.
"""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.schemas.registry import schema_registry
from src.storage.models import DocumentChunk, Entity, EntityCorrection, ImportJob, StagingRecord
from src.storage.versioning import commit_records
from src.validation.deterministic import deterministic_validator, json_safe, status_from_errors

EDITABLE_JOB_STATUS = "STAGING"


class RecordNotFoundError(ValueError):
    """Job or staging record does not exist for this tenant."""


class JobStateError(ValueError):
    """Job is not in a state that allows the requested action."""


class InvalidCorrectionError(ValueError):
    """The corrected value failed deterministic validation."""


@dataclass
class CommitResult:
    committed: int
    already_committed: bool
    warning_records: int
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    retired: int = 0


class ApprovalWorkflowService:
    async def _get_job(
        self, db: AsyncSession, tenant_uuid: uuid.UUID, job_uuid: uuid.UUID, lock: bool
    ) -> ImportJob:
        stmt = select(ImportJob).where(
            ImportJob.id == job_uuid, ImportJob.tenant_id == tenant_uuid
        )
        if lock:
            stmt = stmt.with_for_update()
        job = (await db.execute(stmt)).scalar_one_or_none()
        if not job:
            raise RecordNotFoundError("Import job not found.")
        return job

    async def correct_staging_field(
        self,
        tenant_id: str,
        job_id: str,
        record_id: str,
        field_name: str,
        corrected_value: Any,
        reviewer_user_id: str,
        reason: str | None,
        db: AsyncSession,
    ) -> StagingRecord:
        """Re-validate a human correction deterministically before accepting it."""
        tenant_uuid = uuid.UUID(tenant_id)
        job_uuid = uuid.UUID(job_id)
        rec_uuid = uuid.UUID(record_id)
        user_uuid = uuid.UUID(reviewer_user_id)

        job = await self._get_job(db, tenant_uuid, job_uuid, lock=True)
        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(
                f"Job is '{job.status}'; corrections are only allowed while it is in STAGING."
            )

        res = await db.execute(
            select(StagingRecord)
            .where(
                StagingRecord.id == rec_uuid,
                StagingRecord.import_job_id == job_uuid,
                StagingRecord.tenant_id == tenant_uuid,
            )
            .with_for_update()
        )
        record = res.scalar_one_or_none()
        if not record:
            raise RecordNotFoundError("Staging record not found.")

        fields = await schema_registry.get_field_dtos(record.schema_id, db)
        field_def = next((f for f in fields if f.field_name == field_name), None)
        if field_def is None:
            raise InvalidCorrectionError(f"Field '{field_name}' is not part of the schema.")

        normalized, field_errors = deterministic_validator.validate_field(
            record.row_index, field_def, corrected_value
        )
        critical = [e for e in field_errors if e.severity == "CRITICAL"]
        if critical:
            # Invalid edits are rejected outright; the record keeps its previous state.
            raise InvalidCorrectionError("; ".join(e.message for e in critical))

        old_val = record.normalized_payload.get(field_name)
        db.add(
            EntityCorrection(
                tenant_id=tenant_uuid,
                staging_record_id=record.id,
                field_name=field_name,
                original_extracted_value=None if old_val is None else str(old_val),
                corrected_value=str(corrected_value),
                reviewer_user_id=user_uuid,
                reason=reason,
            )
        )

        payload = dict(record.normalized_payload)
        payload[field_name] = json_safe(normalized)
        record.normalized_payload = payload

        remaining = [
            e for e in (record.validation_errors or []) if e.get("field_name") != field_name
        ]
        remaining.extend(e.model_dump(mode="json") for e in field_errors)
        record.validation_errors = remaining or None
        record.validation_status = status_from_errors(remaining)

        await db.commit()
        await db.refresh(record)
        return record

    async def set_record_excluded(
        self,
        tenant_id: str,
        job_id: str,
        record_id: str,
        reviewer_user_id: str,
        excluded: bool,
        reason: str,
        db: AsyncSession,
    ) -> StagingRecord:
        """Exclude a staging record from the commit (or restore it). Always audited with a reason."""
        tenant_uuid = uuid.UUID(tenant_id)
        job = await self._get_job(db, tenant_uuid, uuid.UUID(job_id), lock=True)
        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(
                f"Job is '{job.status}'; records can only be excluded while it is in STAGING."
            )
        record = (
            await db.execute(
                select(StagingRecord)
                .where(
                    StagingRecord.id == uuid.UUID(record_id),
                    StagingRecord.import_job_id == job.id,
                    StagingRecord.tenant_id == tenant_uuid,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if record is None:
            raise RecordNotFoundError("Staging record not found.")

        previous = record.validation_status
        if excluded:
            if previous == "EXCLUDED":
                return record
            record.validation_status = "EXCLUDED"
        else:
            if previous != "EXCLUDED":
                return record
            record.validation_status = status_from_errors(record.validation_errors or [])
        db.add(
            EntityCorrection(
                tenant_id=tenant_uuid,
                staging_record_id=record.id,
                field_name="__excluded__" if excluded else "__restored__",
                original_extracted_value=previous,
                corrected_value=record.validation_status,
                reviewer_user_id=uuid.UUID(reviewer_user_id),
                reason=reason,
            )
        )
        await db.commit()
        await db.refresh(record)
        return record

    async def bulk_set_excluded(
        self,
        tenant_id: str,
        job_id: str,
        reviewer_user_id: str,
        status_filter: str,
        excluded: bool,
        reason: str,
        db: AsyncSession,
    ) -> int:
        """Exclude every record of one status (or restore every excluded one) in a single SQL statement.

        Each affected record still gets its own audit row (who, why, previous and new status), written by
        the same statement, so a reviewer can leave out 100,000 blocking rows without a per-row loop.
        """
        tenant_uuid = uuid.UUID(tenant_id)
        job = await self._get_job(db, tenant_uuid, uuid.UUID(job_id), lock=True)
        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(
                f"Job is '{job.status}'; records can only be excluded while it is in STAGING."
            )
        params = {
            "t": tenant_uuid,
            "j": job.id,
            "u": uuid.UUID(reviewer_user_id),
            "reason": reason,
        }
        if excluded:
            result = await db.execute(
                text(
                    """
                    WITH changed AS (
                        UPDATE staging_records SET validation_status = 'EXCLUDED'
                        WHERE tenant_id = :t AND import_job_id = :j AND validation_status = :from_status
                        RETURNING id
                    )
                    INSERT INTO entity_corrections
                        (id, tenant_id, staging_record_id, field_name, original_extracted_value,
                         corrected_value, reviewer_user_id, reason, created_at)
                    SELECT gen_random_uuid(), :t, id, '__excluded__', :from_status, 'EXCLUDED', :u, :reason, now()
                    FROM changed
                    """
                ),
                {**params, "from_status": status_filter},
            )
        else:
            result = await db.execute(
                text(
                    """
                    WITH changed AS (
                        UPDATE staging_records s SET validation_status = CASE
                            WHEN EXISTS (
                                SELECT 1 FROM jsonb_array_elements((CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END)) e
                                WHERE e->>'severity' = 'CRITICAL'
                            ) THEN 'CRITICAL_ERROR'
                            WHEN jsonb_array_length((CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END)) > 0 THEN 'WARNING'
                            ELSE 'VALID' END
                        WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.validation_status = 'EXCLUDED'
                        RETURNING s.id, s.validation_status
                    )
                    INSERT INTO entity_corrections
                        (id, tenant_id, staging_record_id, field_name, original_extracted_value,
                         corrected_value, reviewer_user_id, reason, created_at)
                    SELECT gen_random_uuid(), :t, id, '__restored__', 'EXCLUDED', validation_status, :u, :reason, now()
                    FROM changed
                    """
                ),
                params,
            )
        await db.commit()
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    async def commit_approved_job(
        self,
        tenant_id: str,
        job_id: str,
        authorizer_user_id: str,
        db: AsyncSession,
        confirm_deletions: bool = False,
    ) -> CommitResult:
        """Human gate: write validated staging records into production entities, exactly once."""
        tenant_uuid = uuid.UUID(tenant_id)
        job_uuid = uuid.UUID(job_id)

        job = await self._get_job(db, tenant_uuid, job_uuid, lock=True)

        if job.status == "COMMITTED":
            existing = await db.execute(
                select(func.count())
                .select_from(Entity)
                .where(
                    Entity.tenant_id == tenant_uuid,
                    Entity.provenance_summary["import_job_id"].astext == str(job.id),
                )
            )
            return CommitResult(
                committed=int(existing.scalar_one()), already_committed=True, warning_records=0
            )

        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(
                f"Job is '{job.status}'; only jobs in STAGING can be approved."
            )

        res_staging = await db.execute(
            select(StagingRecord)
            .where(
                StagingRecord.import_job_id == job_uuid,
                StagingRecord.tenant_id == tenant_uuid,
            )
            .order_by(StagingRecord.row_index.asc())
        )
        all_records = list(res_staging.scalars().all())
        records = [r for r in all_records if r.validation_status != "EXCLUDED"]

        if not records:
            raise JobStateError("Cannot approve an import job with no staging records.")

        blocking = [r for r in records if r.validation_status == "CRITICAL_ERROR"]
        if blocking:
            raise JobStateError(
                f"Cannot approve import job: {len(blocking)} records contain critical blocking errors."
            )

        key_fields: dict[uuid.UUID, list[str]] = {}
        for schema_id in {r.schema_id for r in records}:
            dtos = await schema_registry.get_field_dtos(schema_id, db)
            key_fields[schema_id] = [f.field_name for f in dtos if f.is_key]

        stats = await commit_records(
            db, tenant_uuid, job, records, key_fields, confirm_deletions=confirm_deletions
        )

        job.status = "COMMITTED"
        # Remember exactly what this commit touched so it can be rolled back precisely
        job.config = {
            **(job.config or {}),
            "commit": {
                "created_entity_ids": [str(i) for i in stats.entity_ids],
                "superseded_entity_ids": [str(i) for i in stats.superseded_ids],
                "retired_entity_ids": [str(i) for i in stats.retired_ids],
            },
        }
        await db.commit()
        return CommitResult(
            committed=stats.written,
            already_committed=False,
            warning_records=sum(1 for r in records if r.validation_status == "WARNING"),
            created=stats.created,
            updated=stats.updated,
            unchanged=stats.unchanged,
            retired=stats.retired,
        )


    async def rollback_job(
        self, tenant_id: str, job_id: str, db: AsyncSession
    ) -> "RollbackResult":
        """Undo a committed import: remove what it created, restore what it superseded/retired."""
        tenant_uuid = uuid.UUID(tenant_id)
        job = await self._get_job(db, tenant_uuid, uuid.UUID(job_id), lock=True)
        if job.status != "COMMITTED":
            raise JobStateError(f"Job is '{job.status}'; only COMMITTED jobs can be rolled back.")

        commit_info = (job.config or {}).get("commit")
        if commit_info is None:
            raise JobStateError("This job has no rollback information (committed before rollback support).")

        created_ids = [uuid.UUID(i) for i in commit_info["created_entity_ids"]]
        restore_ids = [
            uuid.UUID(i) for i in commit_info["superseded_entity_ids"] + commit_info["retired_entity_ids"]
        ]

        created = list(
            (
                await db.execute(
                    select(Entity).where(Entity.id.in_(created_ids), Entity.tenant_id == tenant_uuid).with_for_update()
                )
            ).scalars()
        )
        # A later import that built on these entities must be rolled back first
        for ent in created:
            if ent.external_key is None:
                continue
            newer = (
                await db.execute(
                    select(func.count())
                    .select_from(Entity)
                    .where(
                        Entity.tenant_id == tenant_uuid,
                        Entity.schema_id == ent.schema_id,
                        Entity.external_key == ent.external_key,
                        Entity.version > ent.version,
                    )
                )
            ).scalar_one()
            if newer:
                raise JobStateError(
                    "A later import changed records created by this job. Roll that import back first."
                )

        # Keep the audit trail of human corrections, but detach it from the entities being removed
        await db.execute(
            update(EntityCorrection)
            .where(EntityCorrection.entity_id.in_(created_ids))
            .values(entity_id=None)
        )
        chunk_ids = [str(e.id) for e in created]
        if chunk_ids:
            await db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id == tenant_uuid,
                    DocumentChunk.provenance["entity_id"].astext.in_(chunk_ids),
                )
            )
        for ent in created:
            await db.delete(ent)
        await db.flush()

        restored = 0
        if restore_ids:
            res = await db.execute(
                update(Entity)
                .where(Entity.id.in_(restore_ids), Entity.tenant_id == tenant_uuid)
                .values(is_current=True)
            )
            restored = int(res.rowcount or 0)  # type: ignore[attr-defined]

        job.status = "ROLLED_BACK"
        await db.commit()
        return RollbackResult(removed=len(created), restored=restored, restored_ids=[str(i) for i in restore_ids])


@dataclass
class RollbackResult:
    removed: int
    restored: int
    restored_ids: list[str]


approval_service = ApprovalWorkflowService()
