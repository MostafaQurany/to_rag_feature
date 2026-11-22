"""Staging review and Human Approval Router."""

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.v1.utils import parse_uuid as _parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user, require_roles
from src.integrations.dispatcher import notify_event
from src.knowledge.indexing import index_committed_job, reindex_entities
from src.storage.models import StagingRecord
from src.storage.versioning import DeletionsNotConfirmedError, DuplicateKeyError
from src.validation.approval_workflow import (
    InvalidCorrectionError,
    JobStateError,
    RecordNotFoundError,
    approval_service,
)
from src.workers.dispatch import enqueue

router = APIRouter(prefix="/staging", tags=["Staging & Human Approval Studio"])


class StagingRecordResponse(BaseModel):
    id: str
    row_index: int
    raw_payload: dict[str, Any]
    normalized_payload: dict[str, Any]
    provenance_pointer: dict[str, Any]
    validation_status: str
    validation_errors: list[Any] | None


class EditStagingCellRequest(BaseModel):
    field_name: str
    corrected_value: Any
    reason: str | None = None


class ApprovalResponse(BaseModel):
    job_id: str
    status: str
    committed_entities_count: int
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    retired: int = 0
    warning_records: int = 0
    already_committed: bool = False
    indexing_scheduled: bool = False
    message: str


@router.get("/{job_id}/records", response_model=list[StagingRecordResponse])
async def list_staging_records(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Retrieve staging records for an import job."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    job_uuid = _parse_uuid(job_id, "job_id")

    res = await db.execute(
        select(StagingRecord)
        .where(StagingRecord.import_job_id == job_uuid, StagingRecord.tenant_id == tenant_uuid)
        .order_by(StagingRecord.row_index.asc())
    )
    records = res.scalars().all()

    return [
        StagingRecordResponse(
            id=str(r.id),
            row_index=r.row_index,
            raw_payload=r.raw_payload,
            normalized_payload=r.normalized_payload,
            provenance_pointer=r.provenance_pointer,
            validation_status=r.validation_status,
            validation_errors=r.validation_errors,
        )
        for r in records
    ]


@router.patch("/{job_id}/records/{record_id}", response_model=StagingRecordResponse)
async def correct_staging_cell(
    job_id: str,
    record_id: str,
    req: EditStagingCellRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Inline cell editing by human reviewer with audit logging."""
    _parse_uuid(job_id, "job_id")
    _parse_uuid(record_id, "record_id")
    try:
        updated = await approval_service.correct_staging_field(
            tenant_id=current_user.tenant_id,
            job_id=job_id,
            record_id=record_id,
            field_name=req.field_name,
            corrected_value=req.corrected_value,
            reviewer_user_id=current_user.user_id,
            reason=req.reason,
            db=db,
        )
        return StagingRecordResponse(
            id=str(updated.id),
            row_index=updated.row_index,
            raw_payload=updated.raw_payload,
            normalized_payload=updated.normalized_payload,
            provenance_pointer=updated.provenance_pointer,
            validation_status=updated.validation_status,
            validation_errors=updated.validation_errors,
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except InvalidCorrectionError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e


@router.post("/{job_id}/approve", response_model=ApprovalResponse)
async def approve_import_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    confirm_deletions: bool = False,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Human Authorization Gate: Commit valid staging records into production tables."""
    _parse_uuid(job_id, "job_id")
    try:
        result = await approval_service.commit_approved_job(
            tenant_id=current_user.tenant_id,
            job_id=job_id,
            authorizer_user_id=current_user.user_id,
            db=db,
            confirm_deletions=confirm_deletions,
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except (JobStateError, DuplicateKeyError, DeletionsNotConfirmedError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e

    schedule_indexing = not result.already_committed and result.committed > 0
    if schedule_indexing:
        # Only approved data is embedded and published for search
        enqueue(background_tasks, index_committed_job, current_user.tenant_id, job_id)
    if not result.already_committed:
        enqueue(
            background_tasks,
            notify_event,
            current_user.tenant_id,
            "import_job.approved",
            {
                "job_id": job_id,
                "created": result.created,
                "updated": result.updated,
                "unchanged": result.unchanged,
                "retired": result.retired,
            },
            job_id,
        )

    if result.already_committed:
        message = f"Job was already committed ({result.committed} entities). Nothing changed."
    else:
        message = (
            f"Committed {result.created} new and {result.updated} updated records "
            f"({result.unchanged} unchanged, {result.retired} retired)."
        )
    return ApprovalResponse(
        job_id=job_id,
        status="COMMITTED",
        committed_entities_count=result.committed,
        created=result.created,
        updated=result.updated,
        unchanged=result.unchanged,
        retired=result.retired,
        warning_records=result.warning_records,
        already_committed=result.already_committed,
        indexing_scheduled=schedule_indexing,
        message=message,
    )


class RollbackResponse(BaseModel):
    job_id: str
    status: str
    removed: int
    restored: int
    message: str


@router.post("/{job_id}/rollback", response_model=RollbackResponse)
async def rollback_import_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Undo a committed import (administrators only)."""
    _parse_uuid(job_id, "job_id")
    try:
        result = await approval_service.rollback_job(current_user.tenant_id, job_id, db)
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    enqueue(
        background_tasks,
        notify_event,
        current_user.tenant_id,
        "import_job.rolled_back",
        {"job_id": job_id, "removed": result.removed, "restored": result.restored},
        job_id,
    )
    if result.restored_ids:
        enqueue(background_tasks, reindex_entities, current_user.tenant_id, result.restored_ids)
    return RollbackResponse(
        job_id=job_id,
        status="ROLLED_BACK",
        removed=result.removed,
        restored=result.restored,
        message=f"Removed {result.removed} records and restored {result.restored} earlier versions.",
    )


class ExcludeRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


async def _set_excluded(
    job_id: str, record_id: str, excluded: bool, reason: str, current_user: TokenData, db: AsyncSession
) -> StagingRecordResponse:
    _parse_uuid(job_id, "job_id")
    _parse_uuid(record_id, "record_id")
    try:
        rec = await approval_service.set_record_excluded(
            current_user.tenant_id, job_id, record_id, current_user.user_id, excluded, reason, db
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return StagingRecordResponse(
        id=str(rec.id),
        row_index=rec.row_index,
        raw_payload=rec.raw_payload,
        normalized_payload=rec.normalized_payload,
        provenance_pointer=rec.provenance_pointer,
        validation_status=rec.validation_status,
        validation_errors=rec.validation_errors,
    )


@router.post("/{job_id}/records/{record_id}/exclude", response_model=StagingRecordResponse)
async def exclude_record(
    job_id: str,
    record_id: str,
    req: ExcludeRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Leave a record out of the commit (for example a confirmed duplicate). Audited."""
    return await _set_excluded(job_id, record_id, True, req.reason, current_user, db)


@router.post("/{job_id}/records/{record_id}/restore", response_model=StagingRecordResponse)
async def restore_record(
    job_id: str,
    record_id: str,
    req: ExcludeRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Undo an exclusion; the record returns to the status its validation results imply."""
    return await _set_excluded(job_id, record_id, False, req.reason, current_user, db)
