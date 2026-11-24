"""Staging Records Management and Human Approval State Machine.

Job lifecycle relevant here:  STAGING --(approve)--> COMMITTED.
Corrections are only accepted while a job is in STAGING. Approval is idempotent: a second
call on a COMMITTED job creates nothing and reports the original result.
"""

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import tenant_context
from src.schemas.registry import schema_registry
from src.storage.models import DocumentChunk, Entity, EntityCorrection, ImportJob, StagingRecord
from src.storage.versioning import (
    COMMIT_WINDOW,
    DeletionsNotConfirmedError,
    apply_window,
    check_duplicate_keys,
    count_missing_from_snapshot,
    retire_missing,
)
from src.validation.dedup import entity_deduplicator
from src.validation.deterministic import deterministic_validator, json_safe, status_from_errors

logger = logging.getLogger(__name__)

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
    status: str = "COMMITTED"  # COMMITTING when a large job continues in the background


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

    @staticmethod
    async def _identity_conflict(
        db: AsyncSession, tenant_uuid: uuid.UUID, record: StagingRecord, fields: list[Any]
    ) -> dict[str, Any] | None:
        """Same rule as the import's identity pass, for one record whose key was just corrected."""
        if any(f.references_schema for f in fields):
            return None  # a link table (guarantees ...) repeats people by design; see the import's identity pass
        id_field = next((f.field_name for f in fields if f.semantic_type == "eg_national_id" and not f.is_key), None)
        mine = (record.normalized_payload or {}).get(id_field) if id_field else None
        if not id_field or not mine or not record.business_key_hash:
            return None
        stored = (
            await db.execute(
                select(Entity.attributes, Entity.version).where(
                    Entity.tenant_id == tenant_uuid,
                    Entity.schema_id == record.schema_id,
                    Entity.is_current.is_(True),
                    Entity.external_key == record.business_key_hash,
                )
            )
        ).first()
        if stored is None:
            return None
        theirs = (stored[0] or {}).get(id_field)
        if not theirs or str(theirs) == str(mine):
            return None
        return {
            "row_index": record.row_index,
            "field_name": id_field,
            "rejected_value": "…" + str(mine)[-4:],
            "error_type": "IDENTITY_CONFLICT",
            "message": (
                f"This ID already belongs to a different person (national ID ending {str(theirs)[-4:]}, "
                f"version {stored[1]}); this row has one ending {str(mine)[-4:]}. "
                "Give the row a new ID, or exclude it to keep the stored record."
            ),
            "severity": "CRITICAL",
        }

    async def accept_identity_replacement(
        self, tenant_id: str, job_id: str, record_id: str, reviewer_user_id: str, reason: str, db: AsyncSession
    ) -> StagingRecord:
        """Lift an IDENTITY_CONFLICT after a person confirmed the row replaces the stored record.

        The decision and its reason are written to the correction log; the commit then versions the record
        like any update (the old person stays in the history and the rollback restores it).
        """
        tenant_uuid = uuid.UUID(tenant_id)
        job = await self._get_job(db, tenant_uuid, uuid.UUID(job_id), lock=True)
        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(f"Job is '{job.status}'; decisions are only allowed while it is in STAGING.")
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
        errors = list(record.validation_errors or [])
        conflict = [e for e in errors if e.get("error_type") == "IDENTITY_CONFLICT"]
        if not conflict:
            raise RecordNotFoundError("This record has no identity conflict to accept.")
        db.add(
            EntityCorrection(
                tenant_id=tenant_uuid,
                staging_record_id=record.id,
                field_name=str(conflict[0].get("field_name") or "identity"),
                original_extracted_value="IDENTITY_CONFLICT",
                corrected_value="replacement accepted",
                reviewer_user_id=uuid.UUID(reviewer_user_id),
                reason=reason,
            )
        )
        remaining = [e for e in errors if e.get("error_type") != "IDENTITY_CONFLICT"]
        record.validation_errors = remaining or None
        if record.validation_status != "EXCLUDED":
            record.validation_status = status_from_errors(remaining)
        await db.commit()
        await db.refresh(record)
        return record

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
        if field_def.is_key:
            # the business-key hash used by commit matching must follow a corrected key value
            key_names = [f.field_name for f in fields if f.is_key]
            record.business_key_hash = (
                entity_deduplicator.compute_composite_key(payload, key_names)
                if all(payload.get(k) is not None for k in key_names)
                else None
            )

        remaining = [
            e for e in (record.validation_errors or []) if e.get("field_name") != field_name
        ]
        remaining.extend(e.model_dump(mode="json") for e in field_errors)
        if field_def.is_key:
            # a new ID settles an identity conflict, unless the new ID collides with another person too
            remaining = [e for e in remaining if e.get("error_type") != "IDENTITY_CONFLICT"]
            conflict = await self._identity_conflict(db, tenant_uuid, record, fields)
            if conflict:
                remaining.append(conflict)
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

    async def duplicate_report(self, tenant_id: str, job_id: str, db: AsyncSession) -> dict[str, int]:
        """Groups of rows sharing a business key, split into identical copies and conflicting ones.

        "Identical" means every normalized value matches, so dropping the extra copies loses nothing.
        """
        job = await self._get_job(db, uuid.UUID(tenant_id), uuid.UUID(job_id), lock=False)
        row = (
            await db.execute(
                text(
                    """
                    WITH g AS (
                        SELECT business_key_hash, count(*) AS n,
                               count(DISTINCT md5(normalized_payload::text)) AS variants
                        FROM staging_records
                        WHERE tenant_id = :t AND import_job_id = :j AND business_key_hash IS NOT NULL
                              AND validation_status <> 'EXCLUDED'
                        GROUP BY business_key_hash HAVING count(*) > 1
                    )
                    SELECT count(*) AS groups,
                           COALESCE(sum(n - 1), 0) AS extra_rows,
                           count(*) FILTER (WHERE variants = 1) AS identical_groups,
                           COALESCE(sum(n - 1) FILTER (WHERE variants = 1), 0) AS identical_extra
                    FROM g
                    """
                ),
                {"t": job.tenant_id, "j": job.id},
            )
        ).one()
        return {
            "groups": int(row.groups),
            "extra_rows": int(row.extra_rows),
            "identical_groups": int(row.identical_groups),
            "identical_extra_rows": int(row.identical_extra),
            "conflicting_groups": int(row.groups) - int(row.identical_groups),
        }

    async def resolve_duplicates(
        self,
        tenant_id: str,
        job_id: str,
        reviewer_user_id: str,
        keep: str,
        scope: str,
        reason: str,
        db: AsyncSession,
    ) -> int:
        """Keep one row per duplicated business key and exclude the others, in two SQL statements.

        keep = "first" or "last" occurrence; scope = "identical" (only groups whose copies are all
        equal) or "all". The kept row loses its DUPLICATE_KEY error and its status is re-derived; each
        excluded row gets its own audit entry with the reviewer's reason. Nothing is deleted.
        """
        tenant_uuid = uuid.UUID(tenant_id)
        job = await self._get_job(db, tenant_uuid, uuid.UUID(job_id), lock=True)
        if job.status != EDITABLE_JOB_STATUS:
            raise JobStateError(f"Job is '{job.status}'; duplicates can only be resolved while it is in STAGING.")
        params = {
            "t": tenant_uuid, "j": job.id, "u": uuid.UUID(reviewer_user_id), "reason": reason,
            "keep_last": keep == "last", "only_identical": scope == "identical",
        }
        result = await db.execute(
            text(
                """
                WITH g AS (
                    SELECT business_key_hash AS h,
                           CASE WHEN :keep_last THEN max(row_index) ELSE min(row_index) END AS keeper,
                           count(DISTINCT md5(normalized_payload::text)) AS variants
                    FROM staging_records
                    WHERE tenant_id = :t AND import_job_id = :j AND business_key_hash IS NOT NULL
                          AND validation_status <> 'EXCLUDED'
                    GROUP BY business_key_hash HAVING count(*) > 1
                ), victims AS (
                    SELECT s.id, s.validation_status AS prev
                    FROM staging_records s JOIN g ON s.business_key_hash = g.h
                    WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.row_index <> g.keeper
                          AND s.validation_status <> 'EXCLUDED'
                          AND (NOT :only_identical OR g.variants = 1)
                ), upd AS (
                    UPDATE staging_records s SET validation_status = 'EXCLUDED'
                    FROM victims v WHERE s.id = v.id RETURNING s.id, v.prev
                )
                INSERT INTO entity_corrections
                    (id, tenant_id, staging_record_id, field_name, original_extracted_value,
                     corrected_value, reviewer_user_id, reason, created_at)
                SELECT gen_random_uuid(), :t, id, '__duplicate_excluded__', prev, 'EXCLUDED', :u, :reason, now()
                FROM upd
                """
            ),
            params,
        )
        excluded = int(result.rowcount or 0)  # type: ignore[attr-defined]
        # A kept row no longer has an earlier live twin: drop its duplicate error and re-derive its status.
        await db.execute(
            text(
                """
                WITH cleaned AS (
                    SELECT s.id,
                           COALESCE((SELECT jsonb_agg(e) FROM jsonb_array_elements(s.validation_errors) e
                                     WHERE e->>'error_type' <> 'DUPLICATE_KEY'), '[]'::jsonb) AS errs
                    FROM staging_records s
                    WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.validation_status <> 'EXCLUDED'
                          AND jsonb_typeof(s.validation_errors) = 'array'
                          AND EXISTS (SELECT 1 FROM jsonb_array_elements(s.validation_errors) e
                                      WHERE e->>'error_type' = 'DUPLICATE_KEY')
                          AND NOT EXISTS (SELECT 1 FROM staging_records o
                                          WHERE o.tenant_id = :t AND o.import_job_id = :j
                                                AND o.business_key_hash = s.business_key_hash
                                                AND o.validation_status <> 'EXCLUDED'
                                                AND o.row_index < s.row_index)
                )
                UPDATE staging_records s SET
                    validation_errors = CASE WHEN jsonb_array_length(c.errs) = 0 THEN NULL ELSE c.errs END,
                    validation_status = CASE
                        WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(c.errs) e WHERE e->>'severity' = 'CRITICAL')
                            THEN 'CRITICAL_ERROR'
                        WHEN jsonb_array_length(c.errs) > 0 THEN 'WARNING' ELSE 'VALID' END
                FROM cleaned c WHERE s.id = c.id
                """
            ),
            params,
        )
        await db.commit()
        return excluded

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
        defer_above: int | None = None,
    ) -> CommitResult:
        """Human gate: write validated staging records into production entities, exactly once.

        Validation (nothing blocking, no duplicate keys, deletions confirmed) always happens here, up
        front. The writing then runs window by window; with ``defer_above`` set, a job with more included
        rows than that is only marked COMMITTING and the caller runs :func:`execute_commit_job` in the
        background (a large commit must not be tied to one HTTP request).
        """
        tenant_uuid = uuid.UUID(tenant_id)
        job_uuid = uuid.UUID(job_id)

        job = await self._get_job(db, tenant_uuid, job_uuid, lock=True)

        if job.status == "COMMITTED":
            existing = await db.execute(
                select(func.count())
                .select_from(Entity)
                .where(Entity.tenant_id == tenant_uuid, Entity.import_job_id == job.id)
            )
            return CommitResult(
                committed=int(existing.scalar_one()), already_committed=True, warning_records=0
            )

        resuming = job.status == "COMMITTING" and job.error_message is not None  # an interrupted commit
        if job.status == "COMMITTING" and not resuming:
            raise JobStateError("This job is already being committed.")
        if job.status != EDITABLE_JOB_STATUS and not resuming:
            raise JobStateError(
                f"Job is '{job.status}'; only jobs in STAGING can be approved."
            )

        counts = {
            status: int(n)
            for status, n in (
                await db.execute(
                    select(StagingRecord.validation_status, func.count())
                    .where(StagingRecord.import_job_id == job_uuid, StagingRecord.tenant_id == tenant_uuid)
                    .group_by(StagingRecord.validation_status)
                )
            ).all()
        }
        included = sum(n for st, n in counts.items() if st != "EXCLUDED")
        if included == 0:
            raise JobStateError("Cannot approve an import job with no staging records.")
        blocking = counts.get("CRITICAL_ERROR", 0)
        if blocking:
            raise JobStateError(
                f"Cannot approve import job: {blocking} records contain critical blocking errors."
            )

        schema_ids = list(
            (
                await db.execute(
                    select(StagingRecord.schema_id)
                    .where(
                        StagingRecord.import_job_id == job_uuid,
                        StagingRecord.tenant_id == tenant_uuid,
                        StagingRecord.validation_status != "EXCLUDED",
                    )
                    .distinct()
                )
            ).scalars()
        )
        keyed_schemas: list[uuid.UUID] = []
        for schema_id in schema_ids:
            dtos = await schema_registry.get_field_dtos(schema_id, db)
            key_names = [f.field_name for f in dtos if f.is_key]
            if key_names:
                keyed_schemas.append(schema_id)
                await ensure_key_hashes(db, tenant_uuid, job_uuid, schema_id, key_names)

        await check_duplicate_keys(db, tenant_uuid, job_uuid)
        if job.import_mode == "FULL_SNAPSHOT":
            missing = 0
            for schema_id in keyed_schemas:
                missing += await count_missing_from_snapshot(db, tenant_uuid, job_uuid, schema_id)
            if missing and not confirm_deletions:
                raise DeletionsNotConfirmedError(missing)

        job.status = "COMMITTING"
        job.error_message = None
        job.config = {
            **(job.config or {}),
            "commit_options": {
                "confirm_deletions": confirm_deletions,
                "warning_records": counts.get("WARNING", 0),
                "included": included,
            },
        }
        await db.commit()

        if defer_above is not None and included > defer_above:
            return CommitResult(
                committed=0, already_committed=False, warning_records=counts.get("WARNING", 0),
                status="COMMITTING",
            )
        return await run_commit(db, tenant_uuid, job_uuid)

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
        if "created_entity_ids" in commit_info:
            return await self._rollback_by_id_lists(db, tenant_uuid, job, commit_info)

        params = {"t": tenant_uuid, "j": job.id}
        # A later import that built on these entities must be rolled back first. A later import that
        # updated (superseded) or retired a record this job created left it non-current, so one probe on the
        # job's own rows answers it. (The earlier self-join on key + version depended on fresh statistics:
        # with stale ones the planner chose a nested loop over the whole table, 36 minutes at 300k rows.)
        newer = (
            await db.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM entities WHERE tenant_id = :t AND import_job_id = :j "
                    "AND NOT is_current)"
                ),
                params,
            )
        ).scalar_one()
        if newer:
            raise JobStateError(
                "A later import changed records created by this job. Roll that import back first."
            )

        # Keep the audit trail of human corrections, but detach it from the entities being removed
        await db.execute(
            text(
                "UPDATE entity_corrections SET entity_id = NULL WHERE tenant_id = :t "
                "AND entity_id IN (SELECT id FROM entities WHERE tenant_id = :t AND import_job_id = :j)"
            ),
            params,
        )
        await db.execute(
            text(
                "DELETE FROM document_chunks WHERE tenant_id = :t AND provenance->>'entity_id' IN "
                "(SELECT id::text FROM entities WHERE tenant_id = :t AND import_job_id = :j)"
            ),
            params,
        )
        removed = (
            await db.execute(
                text("DELETE FROM entities WHERE tenant_id = :t AND import_job_id = :j RETURNING 1"), params
            )
        ).all()
        restored_rows = (
            await db.execute(
                text(
                    """
                    UPDATE entities SET is_current = true, superseded_by_job_id = NULL,
                                        retired_by_job_id = NULL, updated_at = now()
                    WHERE tenant_id = :t AND (superseded_by_job_id = :j OR retired_by_job_id = :j)
                    RETURNING id
                    """
                ),
                params,
            )
        ).scalars().all()

        job.status = "ROLLED_BACK"
        await db.commit()
        restored_ids = [str(i) for i in restored_rows] if len(restored_rows) <= settings.auto_index_max_rows else []
        return RollbackResult(
            removed=len(removed), restored=len(restored_rows), restored_ids=restored_ids
        )

    async def _rollback_by_id_lists(
        self, db: AsyncSession, tenant_uuid: uuid.UUID, job: ImportJob, commit_info: dict[str, Any]
    ) -> "RollbackResult":
        """Rollback of a job committed before entities carried their job id (ids stored in config)."""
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


async def ensure_key_hashes(
    db: AsyncSession, tenant_uuid: uuid.UUID, job_uuid: uuid.UUID, schema_id: uuid.UUID, key_fields: list[str]
) -> int:
    """Fill business_key_hash for staged rows that lack it (rows staged before the column existed).

    The pipeline writes the hash while streaming, so normally nothing is selected here. Without this a
    row with no hash would be skipped by the key-matching commit instead of being written.
    """
    filled = 0
    last_row = 0
    while True:
        rows = (
            await db.execute(
                select(StagingRecord.id, StagingRecord.row_index, StagingRecord.normalized_payload)
                .where(
                    StagingRecord.tenant_id == tenant_uuid,
                    StagingRecord.import_job_id == job_uuid,
                    StagingRecord.schema_id == schema_id,
                    StagingRecord.business_key_hash.is_(None),
                    StagingRecord.validation_status != "EXCLUDED",
                    StagingRecord.row_index > last_row,
                )
                .order_by(StagingRecord.row_index)
                .limit(5000)
            )
        ).all()
        if not rows:
            return filled
        updates = [
            {"rid": r.id, "h": entity_deduplicator.compute_composite_key(r.normalized_payload, key_fields)}
            for r in rows
            if all(r.normalized_payload.get(k) is not None for k in key_fields)
        ]
        if updates:
            await db.execute(
                text("UPDATE staging_records SET business_key_hash = :h WHERE id = :rid"), updates
            )
            filled += len(updates)
        last_row = rows[-1].row_index


async def run_commit(db: AsyncSession, tenant_uuid: uuid.UUID, job_uuid: uuid.UUID) -> CommitResult:
    """Apply a job's staged rows window by window, then mark it COMMITTED. Safe to run again.

    Progress is stored in the same transaction as each window, so an interrupted commit resumes at the
    first window that did not finish; rows already written compare equal and count as unchanged.
    """
    job = await db.get(ImportJob, job_uuid)
    assert job is not None
    cfg = dict(job.config or {})
    options = cfg.get("commit_options", {})
    progress = dict(cfg.get("commit_progress") or {"after_row": 0, "created": 0, "updated": 0, "unchanged": 0})

    schema_rows = (
        await db.execute(
            select(StagingRecord.schema_id)
            .where(
                StagingRecord.import_job_id == job_uuid,
                StagingRecord.tenant_id == tenant_uuid,
                StagingRecord.validation_status != "EXCLUDED",
            )
            .distinct()
        )
    ).scalars().all()
    schemas: list[tuple[uuid.UUID, bool]] = []
    for sid in schema_rows:
        dtos = await schema_registry.get_field_dtos(sid, db)
        schemas.append((sid, any(f.is_key for f in dtos)))

    max_row = int(
        (
            await db.execute(
                select(func.coalesce(func.max(StagingRecord.row_index), 0)).where(
                    StagingRecord.import_job_id == job_uuid, StagingRecord.tenant_id == tenant_uuid
                )
            )
        ).scalar_one()
    )

    after = int(progress["after_row"])
    while after < max_row:
        upto = after + COMMIT_WINDOW
        for sid, keyed in schemas:
            st = await apply_window(db, tenant_uuid, job, sid, keyed, after, upto)
            progress["created"] += st.created
            progress["updated"] += st.updated
            progress["unchanged"] += st.unchanged
        progress["after_row"] = upto
        await db.execute(
            text(
                "UPDATE import_jobs SET config = COALESCE(config, '{}'::jsonb) "
                "|| jsonb_build_object('commit_progress', CAST(:p AS jsonb)) WHERE id = :j"
            ),
            {"p": json.dumps(progress), "j": job_uuid},
        )
        await db.commit()
        after = upto

    retired = 0
    if job.import_mode == "FULL_SNAPSHOT" and options.get("confirm_deletions"):
        for sid, keyed in schemas:
            if keyed:
                retired += await retire_missing(db, tenant_uuid, job_uuid, sid)

    summary = {
        "created": progress["created"],
        "updated": progress["updated"],
        "unchanged": progress["unchanged"],
        "retired": retired,
        "warning_records": int(options.get("warning_records", 0)),
    }
    job = await db.get(ImportJob, job_uuid)
    assert job is not None
    await db.refresh(job)  # progress was written with SQL: reload so the final config keeps it
    job.config = {**(job.config or {}), "commit": summary}
    job.status = "COMMITTED"
    job.error_message = None
    await db.commit()
    return CommitResult(
        committed=progress["created"] + progress["updated"],
        already_committed=False,
        warning_records=summary["warning_records"],
        created=progress["created"],
        updated=progress["updated"],
        unchanged=progress["unchanged"],
        retired=retired,
    )


async def execute_commit_job(tenant_id: str, job_id: str) -> None:
    """Background entry point for a large commit (FastAPI background task or Celery worker)."""
    try:
        async with tenant_context(tenant_id) as db:
            await run_commit(db, uuid.UUID(tenant_id), uuid.UUID(job_id))
    except Exception as exc:
        logger.exception("Commit failed for job %s", job_id)
        async with tenant_context(tenant_id) as db:
            job = await db.get(ImportJob, uuid.UUID(job_id))
            if job is not None:
                # stays COMMITTING with a message: approving again resumes where it stopped
                job.error_message = f"Commit interrupted ({type(exc).__name__}). Approve again to resume."


@dataclass
class RollbackResult:
    removed: int
    restored: int
    restored_ids: list[str]


approval_service = ApprovalWorkflowService()
