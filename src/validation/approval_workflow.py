"""Staging Records Management and Human Approval State Machine."""

import uuid
from typing import Any
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.storage.models import (
    Entity,
    EntityCorrection,
    ImportJob,
    StagingRecord,
)


class ApprovalWorkflowService:
    async def correct_staging_field(
        self,
        tenant_id: str,
        record_id: str,
        field_name: str,
        corrected_value: Any,
        reviewer_user_id: str,
        reason: str | None,
        db: AsyncSession,
    ) -> StagingRecord:
        """Record human reviewer correction and update staging normalized payload."""
        tenant_uuid = uuid.UUID(tenant_id)
        rec_uuid = uuid.UUID(record_id)
        user_uuid = uuid.UUID(reviewer_user_id)

        res = await db.execute(
            select(StagingRecord).where(
                StagingRecord.id == rec_uuid, StagingRecord.tenant_id == tenant_uuid
            )
        )
        record = res.scalar_one_or_none()
        if not record:
            raise ValueError("Staging record not found.")

        old_val = record.normalized_payload.get(field_name)

        # Audit human correction
        correction = EntityCorrection(
            tenant_id=tenant_uuid,
            staging_record_id=record.id,
            field_name=field_name,
            original_extracted_value=str(old_val),
            corrected_value=str(corrected_value),
            reviewer_user_id=user_uuid,
            reason=reason,
        )
        db.add(correction)

        # Update normalized payload
        updated_payload = dict(record.normalized_payload)
        updated_payload[field_name] = corrected_value
        record.normalized_payload = updated_payload

        # Re-evaluate validation status
        if record.validation_errors:
            remaining_errors = [
                e for e in record.validation_errors if e.get("field_name") != field_name
            ]
            record.validation_errors = remaining_errors
            if not remaining_errors:
                record.validation_status = "VALID"

        await db.commit()
        await db.refresh(record)
        return record

    async def commit_approved_job(
        self,
        tenant_id: str,
        job_id: str,
        authorizer_user_id: str,
        db: AsyncSession,
    ) -> int:
        """Human Gate: Commit all valid staging records for a job into production entities."""
        tenant_uuid = uuid.UUID(tenant_id)
        job_uuid = uuid.UUID(job_id)

        # Verify job
        res_job = await db.execute(
            select(ImportJob).where(ImportJob.id == job_uuid, ImportJob.tenant_id == tenant_uuid)
        )
        job = res_job.scalar_one_or_none()
        if not job:
            raise ValueError("Import job not found.")

        # Fetch staging records
        res_staging = await db.execute(
            select(StagingRecord).where(
                StagingRecord.import_job_id == job_uuid,
                StagingRecord.tenant_id == tenant_uuid,
            )
        )
        records = list(res_staging.scalars().all())

        # Check blocking critical errors
        blocking = [r for r in records if r.validation_status == "CRITICAL_ERROR"]
        if blocking:
            raise ValueError(
                f"Cannot approve import job: {len(blocking)} records contain critical blocking errors."
            )

        committed_count = 0
        for r in records:
            entity = Entity(
                tenant_id=tenant_uuid,
                schema_id=r.schema_id,
                attributes=r.normalized_payload,
                raw_source_values=r.raw_payload,
                provenance_summary=r.provenance_pointer,
                version=1,
                is_current=True,
            )
            db.add(entity)
            committed_count += 1

        # Update Job Status
        job.status = "COMMITTED"
        await db.commit()
        return committed_count


approval_service = ApprovalWorkflowService()
