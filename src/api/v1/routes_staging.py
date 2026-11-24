"""Staging review and Human Approval Router."""

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.v1.utils import parse_uuid as _parse_uuid
from src.core.config import settings
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user, require_roles
from src.integrations.dispatcher import notify_event
from src.knowledge.indexing import index_committed_job, reindex_entities
from src.storage.models import ImportJob, StagingRecord
from src.storage.versioning import DeletionsNotConfirmedError, DuplicateKeyError
from src.validation.approval_workflow import (
    InvalidCorrectionError,
    JobStateError,
    RecordNotFoundError,
    approval_service,
)
from src.validation.commit_runner import run_commit_job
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


class StagingRecordSlim(BaseModel):
    """A row as the review table needs it (no raw payload or provenance: fetch one record for those)."""

    id: str
    row_index: int
    normalized_payload: dict[str, Any]
    validation_status: str
    validation_errors: list[Any] | None


class StagingPage(BaseModel):
    total: int
    items: list[StagingRecordSlim]
    next_after: int | None  # pass as after_row to get the next page; None on the last page


class StagingSummary(BaseModel):
    total: int
    valid: int
    warning: int
    critical: int
    excluded: int
    columns: list[str]


class BulkExcludeRequest(BaseModel):
    status: str = Field(default="CRITICAL_ERROR", pattern="^(CRITICAL_ERROR|WARNING)$")
    reason: str = Field(min_length=3, max_length=500)


class BulkRestoreRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class BulkResult(BaseModel):
    affected: int


MAX_PAGE = 200
_STATUSES = "^(VALID|WARNING|CRITICAL_ERROR|EXCLUDED)$"


async def _job_or_404(db: AsyncSession, current_user: TokenData, job_id: str) -> ImportJob:
    job = (
        await db.execute(
            select(ImportJob).where(
                ImportJob.id == _parse_uuid(job_id, "job_id"),
                ImportJob.tenant_id == uuid.UUID(current_user.tenant_id),
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found")
    return job


@router.get("/{job_id}/summary", response_model=StagingSummary)
async def staging_summary(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Live counts by status (one GROUP BY on an index) and the table's column names."""
    job = await _job_or_404(db, current_user, job_id)
    rows = (
        await db.execute(
            select(StagingRecord.validation_status, func.count())
            .where(StagingRecord.import_job_id == job.id, StagingRecord.tenant_id == job.tenant_id)
            .group_by(StagingRecord.validation_status)
        )
    ).all()
    counts = {s: int(n) for s, n in rows}
    columns = (job.config or {}).get("columns")
    if not columns:  # jobs staged before columns were recorded: derive from a small sample
        sample = (
            await db.execute(
                text(
                    "SELECT DISTINCT k FROM (SELECT normalized_payload FROM staging_records "
                    "WHERE tenant_id = :t AND import_job_id = :j ORDER BY row_index LIMIT 200) s, "
                    "LATERAL jsonb_object_keys(s.normalized_payload) AS k"
                ),
                {"t": job.tenant_id, "j": job.id},
            )
        ).scalars().all()
        columns = sorted(sample)
    return StagingSummary(
        total=sum(counts.values()),
        valid=counts.get("VALID", 0),
        warning=counts.get("WARNING", 0),
        critical=counts.get("CRITICAL_ERROR", 0),
        excluded=counts.get("EXCLUDED", 0),
        columns=list(columns),
    )


@router.get("/{job_id}/records", response_model=StagingPage)
async def list_staging_records(
    job_id: str,
    row_status: str | None = Query(default=None, alias="status", pattern=_STATUSES),
    limit: int = Query(default=50, ge=1, le=MAX_PAGE),
    after_row: int | None = Query(default=None, ge=0),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """One page of staging records, oldest row first. Keyset paginated: pass next_after as after_row."""
    job = await _job_or_404(db, current_user, job_id)
    base = [StagingRecord.import_job_id == job.id, StagingRecord.tenant_id == job.tenant_id]
    if row_status:
        base.append(StagingRecord.validation_status == row_status)
    total = int((await db.execute(select(func.count()).select_from(StagingRecord).where(*base))).scalar_one())
    page_filter = [*base, StagingRecord.row_index > after_row] if after_row is not None else base
    rows = (
        await db.execute(
            select(
                StagingRecord.id,
                StagingRecord.row_index,
                StagingRecord.normalized_payload,
                StagingRecord.validation_status,
                StagingRecord.validation_errors,
            )
            .where(*page_filter)
            .order_by(StagingRecord.row_index.asc())
            .limit(limit + 1)
        )
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return StagingPage(
        total=total,
        items=[
            StagingRecordSlim(
                id=str(r.id),
                row_index=r.row_index,
                normalized_payload=r.normalized_payload,
                validation_status=r.validation_status,
                validation_errors=r.validation_errors,
            )
            for r in rows
        ],
        next_after=rows[-1].row_index if more and rows else None,
    )


@router.get("/{job_id}/records/{record_id}", response_model=StagingRecordResponse)
async def get_staging_record(
    job_id: str,
    record_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """The full record (raw values and provenance) for the reviewer who opened it."""
    job = await _job_or_404(db, current_user, job_id)
    r = (
        await db.execute(
            select(StagingRecord).where(
                StagingRecord.id == _parse_uuid(record_id, "record_id"),
                StagingRecord.import_job_id == job.id,
                StagingRecord.tenant_id == job.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if r is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Staging record not found.")
    return StagingRecordResponse(
        id=str(r.id),
        row_index=r.row_index,
        raw_payload=r.raw_payload,
        normalized_payload=r.normalized_payload,
        provenance_pointer=r.provenance_pointer,
        validation_status=r.validation_status,
        validation_errors=r.validation_errors,
    )


@router.post("/{job_id}/bulk-exclude", response_model=BulkResult)
async def bulk_exclude(
    job_id: str,
    req: BulkExcludeRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Leave out every record of one status (default: all blocking rows). One audit row per record."""
    _parse_uuid(job_id, "job_id")
    try:
        n = await approval_service.bulk_set_excluded(
            current_user.tenant_id, job_id, current_user.user_id, req.status, True, req.reason, db
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return BulkResult(affected=n)


class DuplicateReport(BaseModel):
    groups: int
    extra_rows: int
    identical_groups: int
    identical_extra_rows: int
    conflicting_groups: int
    suggestion: str


class ResolveDuplicatesRequest(BaseModel):
    keep: str = Field(default="first", pattern="^(first|last)$")
    scope: str = Field(default="identical", pattern="^(identical|all)$")
    reason: str = Field(min_length=3, max_length=500)


@router.get("/{job_id}/duplicates", response_model=DuplicateReport)
async def duplicates(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Duplicate business keys in this import and the safest way to resolve them (a proposal, not an action)."""
    _parse_uuid(job_id, "job_id")
    try:
        rep = await approval_service.duplicate_report(current_user.tenant_id, job_id, db)
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    if rep["groups"] == 0:
        hint = "No duplicate keys."
    elif rep["conflicting_groups"] == 0:
        hint = "Every duplicate is an exact copy: keeping the first of each loses nothing."
    elif rep["identical_groups"] > 0:
        hint = (
            "Drop the exact copies automatically; review the conflicting groups, where the copies "
            "carry different values, before choosing which row to keep."
        )
    else:
        hint = "The copies carry different values: decide which occurrence is right (first or latest)."
    return DuplicateReport(**rep, suggestion=hint)


@router.post("/{job_id}/resolve-duplicates", response_model=BulkResult)
async def resolve_duplicates(
    job_id: str,
    req: ResolveDuplicatesRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Keep the first (or last) row per duplicated key and exclude the rest. Audited per row."""
    _parse_uuid(job_id, "job_id")
    try:
        n = await approval_service.resolve_duplicates(
            current_user.tenant_id, job_id, current_user.user_id, req.keep, req.scope, req.reason, db
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return BulkResult(affected=n)


@router.post("/{job_id}/bulk-restore", response_model=BulkResult)
async def bulk_restore(
    job_id: str,
    req: BulkRestoreRequest,
    current_user: TokenData = Depends(require_roles("ADMIN", "REVIEWER")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Return every excluded record to the status its validation results imply."""
    _parse_uuid(job_id, "job_id")
    try:
        n = await approval_service.bulk_set_excluded(
            current_user.tenant_id, job_id, current_user.user_id, "EXCLUDED", False, req.reason, db
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except JobStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return BulkResult(affected=n)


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
            defer_above=settings.inline_commit_max_rows,
        )
    except RecordNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except (JobStateError, DuplicateKeyError, DeletionsNotConfirmedError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e

    if result.status == "COMMITTING":
        # Large import: validated now, written in the background; the wizard polls the job until COMMITTED
        enqueue(background_tasks, run_commit_job, current_user.tenant_id, job_id)
        return ApprovalResponse(
            job_id=job_id,
            status="COMMITTING",
            committed_entities_count=0,
            warning_records=result.warning_records,
            message="Approved. This is a large import, so it is being committed in the background.",
        )

    # Embedding every row of a big import would take hours: only small results are indexed for semantic
    # search (larger ones are answered by exact SQL and identifier lookup).
    schedule_indexing = (
        not result.already_committed and 0 < result.committed <= settings.auto_index_max_rows
    )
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


@router.post("/{job_id}/records/{record_id}/accept-identity", response_model=StagingRecordResponse)
async def accept_identity_replacement(
    job_id: str,
    record_id: str,
    req: ExcludeRequest,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """An admin confirms that this row really replaces the stored person under the same ID. Audited."""
    _parse_uuid(job_id, "job_id")
    _parse_uuid(record_id, "record_id")
    try:
        rec = await approval_service.accept_identity_replacement(
            current_user.tenant_id, job_id, record_id, current_user.user_id, req.reason, db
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
