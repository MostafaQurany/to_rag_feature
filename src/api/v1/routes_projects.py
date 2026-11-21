"""Import Projects and Quarantined File Upload Router."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.storage.file_store import file_store
from src.storage.models import DocumentFile, ImportJob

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


@router.post("/jobs", response_model=ImportJobResponse, status_code=status.HTTP_201_CREATED)
async def create_import_job(
    req: CreateJobRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Create a new Import Job for the authenticated tenant."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    user_uuid = uuid.UUID(current_user.user_id)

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


@router.get("/jobs/{job_id}", response_model=ImportJobResponse)
async def get_import_job(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Retrieve detailed status and files for a specific job."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    job_uuid = parse_uuid(job_id, "job_id")

    res = await db.execute(
        select(ImportJob)
        .options(selectinload(ImportJob.files))
        .where(ImportJob.id == job_uuid, ImportJob.tenant_id == tenant_uuid)
    )
    job = res.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found")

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
    )


@router.post("/jobs/{job_id}/upload", response_model=DocumentFileResponse, status_code=status.HTTP_201_CREATED)
async def upload_file_to_quarantine(
    job_id: str,
    file: UploadFile,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Validate magic bytes and store file into tenant quarantine storage."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    job_uuid = parse_uuid(job_id, "job_id")

    # Verify job belongs to tenant
    res = await db.execute(
        select(ImportJob).where(ImportJob.id == job_uuid, ImportJob.tenant_id == tenant_uuid)
    )
    job = res.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found")

    # Save to quarantine
    storage_path, sha256_hash, file_size, mime_type = await file_store.save_quarantined_file(
        tenant_id=current_user.tenant_id, upload_file=file
    )

    doc_file = DocumentFile(
        tenant_id=tenant_uuid,
        import_job_id=job_uuid,
        file_name=file.filename or "unnamed_file",
        file_size_bytes=file_size,
        mime_type=mime_type,
        storage_path=storage_path,
        sha256_hash=sha256_hash,
        quarantine_status="CLEAN",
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
