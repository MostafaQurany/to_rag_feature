"""Import Projects and Quarantined File Upload Router."""

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.parsers.excel_streamer import ExcelStreamParser
from src.pipeline.import_pipeline import SPREADSHEET_TYPE, run_import_pipeline
from src.schemas.registry import schema_registry
from src.storage.file_store import file_store
from src.storage.models import DocumentFile, ImportJob, SchemaDefinition
from src.validation.deterministic import json_safe
from src.workers.dispatch import enqueue

router = APIRouter(prefix="/projects", tags=["Import Projects & File Intake"])


class CreateJobRequest(BaseModel):
    title: str
    import_mode: str = "DELTA"  # DELTA or FULL_SNAPSHOT


class DocumentFileResponse(BaseModel):
    id: str
    file_name: str
    file_size_bytes: int
    mime_type: str
    quarantine_status: str
    sha256_hash: str


class ImportJobResponse(BaseModel):
    id: str
    tenant_id: str
    title: str
    import_mode: str
    status: str
    error_message: str | None
    files: list[DocumentFileResponse]
    quality: dict[str, Any] | None = None
    # progress and result of long steps (read by the wizard while it polls)
    rows_processed: int | None = None
    commit_included: int | None = None
    commit_progress: dict[str, Any] | None = None
    commit: dict[str, Any] | None = None


@router.post("/jobs", response_model=ImportJobResponse, status_code=status.HTTP_201_CREATED)
async def create_import_job(
    req: CreateJobRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Create a new Import Job for the authenticated tenant."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    user_uuid = uuid.UUID(current_user.user_id)

    if req.import_mode not in ("DELTA", "FULL_SNAPSHOT"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="import_mode must be DELTA or FULL_SNAPSHOT",
        )
    job = ImportJob(
        tenant_id=tenant_uuid,
        title=req.title,
        import_mode=req.import_mode,
        status="QUEUED",
        created_by_user_id=user_uuid,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    return ImportJobResponse(
        id=str(job.id),
        tenant_id=str(job.tenant_id),
        title=job.title,
        import_mode=job.import_mode,
        status=job.status,
        error_message=job.error_message,
        files=[],
    )


@router.get("/jobs", response_model=list[ImportJobResponse])
async def list_import_jobs(
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """List all import jobs for the authenticated tenant."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    res = await db.execute(
        select(ImportJob)
        .options(selectinload(ImportJob.files))
        .where(ImportJob.tenant_id == tenant_uuid)
        .order_by(ImportJob.created_at.desc())
    )
    jobs = res.scalars().all()

    return [
        ImportJobResponse(
            id=str(j.id),
            tenant_id=str(j.tenant_id),
            title=j.title,
            import_mode=j.import_mode,
            status=j.status,
            error_message=j.error_message,
            files=[
                DocumentFileResponse(
                    id=str(f.id),
                    file_name=f.file_name,
                    file_size_bytes=f.file_size_bytes,
                    mime_type=f.mime_type,
                    quarantine_status=f.quarantine_status,
                    sha256_hash=f.sha256_hash,
                )
                for f in j.files
            ],
        )
        for j in jobs
    ]


async def _load_job(db: AsyncSession, current_user: TokenData, job_id: str) -> ImportJob:
    res = await db.execute(
        select(ImportJob)
        .options(selectinload(ImportJob.files))
        .where(
            ImportJob.id == parse_uuid(job_id, "job_id"),
            ImportJob.tenant_id == uuid.UUID(current_user.tenant_id),
        )
    )
    job = res.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found")
    return job


def _job_response(job: ImportJob) -> ImportJobResponse:
    return ImportJobResponse(
        id=str(job.id),
        tenant_id=str(job.tenant_id),
        title=job.title,
        import_mode=job.import_mode,
        status=job.status,
        error_message=job.error_message,
        files=[
            DocumentFileResponse(
                id=str(f.id),
                file_name=f.file_name,
                file_size_bytes=f.file_size_bytes,
                mime_type=f.mime_type,
                quarantine_status=f.quarantine_status,
                sha256_hash=f.sha256_hash,
            )
            for f in job.files
        ],
        quality=(job.config or {}).get("quality"),
        rows_processed=(job.config or {}).get("rows_processed"),
        commit_included=((job.config or {}).get("commit_options") or {}).get("included"),
        commit_progress=(job.config or {}).get("commit_progress"),
        commit=(job.config or {}).get("commit"),
    )


def _spreadsheet_of(job: ImportJob) -> DocumentFile:
    sheets = [f for f in job.files if f.detected_type == SPREADSHEET_TYPE]
    if not sheets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload an .xlsx spreadsheet to this job first.",
        )
    return sheets[0]


@router.get("/jobs/{job_id}", response_model=ImportJobResponse)
async def get_import_job(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Retrieve detailed status and files for a specific job."""
    return _job_response(await _load_job(db, current_user, job_id))


@router.post("/jobs/{job_id}/upload", response_model=DocumentFileResponse, status_code=status.HTTP_201_CREATED)
async def upload_file_to_quarantine(
    job_id: str,
    file: UploadFile,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Verify (magic bytes, structure, size) and store a file in tenant quarantine."""
    job = await _load_job(db, current_user, job_id)
    if job.status not in ("QUEUED", "FAILED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job is '{job.status}'; files can only be added before processing.",
        )

    storage_path, sha256_hash, file_size, mime_type = await file_store.save_quarantined_file(
        tenant_id=current_user.tenant_id, upload_file=file
    )

    name = file.filename or "unnamed_file"
    doc_file = DocumentFile(
        tenant_id=uuid.UUID(current_user.tenant_id),
        import_job_id=job.id,
        file_name=name,
        file_size_bytes=file_size,
        mime_type=mime_type,
        storage_path=storage_path,
        sha256_hash=sha256_hash,
        quarantine_status="CLEAN",  # all intake checks passed in save_quarantined_file
        detected_type=SPREADSHEET_TYPE if name.lower().endswith(".xlsx") else "DOCUMENT",
    )
    db.add(doc_file)
    await db.commit()
    await db.refresh(doc_file)

    return DocumentFileResponse(
        id=str(doc_file.id),
        file_name=doc_file.file_name,
        file_size_bytes=doc_file.file_size_bytes,
        mime_type=doc_file.mime_type,
        quarantine_status=doc_file.quarantine_status,
        sha256_hash=doc_file.sha256_hash,
    )


@router.delete("/jobs/{job_id}/files/{file_id}", status_code=status.HTTP_200_OK)
async def remove_file_from_job(
    job_id: str,
    file_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Remove an uploaded file from a job that has not been processed yet (wrong file picked)."""
    job = await _load_job(db, current_user, job_id)
    if job.status not in ("QUEUED", "FAILED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job is '{job.status}'; files can only be removed before processing.",
        )
    target = next((f for f in job.files if str(f.id) == file_id), None)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found in this job.")
    storage_path = target.storage_path
    await db.delete(target)
    await db.commit()
    await file_store.delete(storage_path)
    return {"status": "removed"}


class SheetAnalysis(BaseModel):
    sheet_name: str
    headers: list[str]
    total_rows: int
    preview_rows: list[dict[str, Any]]


class JobAnalysis(BaseModel):
    file_id: str
    file_name: str
    sheets: list[SheetAnalysis]
    has_formulas: bool = False
    formulas: list[dict[str, Any]] = []  # {cell, expression, cached_value}; never evaluated


@router.get("/jobs/{job_id}/analysis", response_model=JobAnalysis)
async def analyze_job_file(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Read sheet names, headers, row counts and a short preview of the uploaded spreadsheet."""
    job = await _load_job(db, current_user, job_id)
    file_row = _spreadsheet_of(job)
    local_file = await file_store.materialize(file_row.storage_path)
    doc = await asyncio.to_thread(
        ExcelStreamParser().parse_sync, local_file, str(file_row.id), file_row.file_name
    )
    parser = ExcelStreamParser()
    has_formulas = await asyncio.to_thread(parser.has_formulas, local_file)
    formulas: list[dict[str, Any]] = []
    if has_formulas:
        formulas = await asyncio.to_thread(parser.read_formulas, local_file, None, 50)
    return JobAnalysis(
        has_formulas=has_formulas,
        formulas=formulas,
        file_id=str(file_row.id),
        file_name=file_row.file_name,
        sheets=[
            SheetAnalysis(
                sheet_name=t.sheet_name or "",
                headers=t.headers,
                total_rows=t.total_rows,
                preview_rows=[json_safe(r) for r in t.rows[:5]],
            )
            for t in doc.tables
        ],
    )


class ProcessJobRequest(BaseModel):
    schema_id: str
    mapping: dict[str, str]  # source column header -> target schema field
    sheet_name: str | None = None


@router.post("/jobs/{job_id}/process", response_model=ImportJobResponse, status_code=status.HTTP_202_ACCEPTED)
async def process_job(
    job_id: str,
    req: ProcessJobRequest,
    background_tasks: BackgroundTasks,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Confirm the column mapping and start parsing + validation into staging."""
    job = await _load_job(db, current_user, job_id)
    if job.status not in ("QUEUED", "FAILED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job is '{job.status}' and cannot be processed again.",
        )
    file_row = _spreadsheet_of(job)

    schema_uuid = parse_uuid(req.schema_id, "schema_id")
    schema_res = await db.execute(
        select(SchemaDefinition).where(
            SchemaDefinition.id == schema_uuid,
            SchemaDefinition.tenant_id == uuid.UUID(current_user.tenant_id),
        )
    )
    if schema_res.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema not found.")
    fields = await schema_registry.get_field_dtos(schema_uuid, db)
    field_names = {f.field_name for f in fields}

    headers = await asyncio.to_thread(
        ExcelStreamParser().read_headers, await file_store.materialize(file_row.storage_path), req.sheet_name
    )
    unknown_sources = [src for src in req.mapping if src not in headers]
    unknown_targets = [t for t in req.mapping.values() if t not in field_names]
    if unknown_sources or unknown_targets:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown source columns {unknown_sources} or target fields {unknown_targets}.",
        )
    if len(set(req.mapping.values())) != len(req.mapping):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Two source columns are mapped to the same target field.",
        )
    unmapped_required = sorted(
        f.field_name for f in fields if f.is_required and f.field_name not in req.mapping.values()
    )
    if unmapped_required:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Required fields are not mapped: {unmapped_required}.",
        )

    job.config = {
        "schema_id": str(schema_uuid),
        "sheet_name": req.sheet_name,
        "mapping": req.mapping,
    }
    job.error_message = None
    await db.commit()
    await db.refresh(job, attribute_names=["files"])

    enqueue(background_tasks, run_import_pipeline, current_user.tenant_id, str(job.id))
    return _job_response(job)
