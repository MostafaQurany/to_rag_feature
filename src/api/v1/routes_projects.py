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
from src.parsers.tables import is_table_file, table_parser
from src.pipeline.dry_run import check_mapping, sample_rows
from src.pipeline.import_pipeline import SPREADSHEET_TYPE, run_import_pipeline
from src.schemas.mapping_memory import remember as remember_mapping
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
            detail="Upload an .xlsx or .csv spreadsheet to this job first.",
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
        detected_type=SPREADSHEET_TYPE if is_table_file(name) else "DOCUMENT",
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
    # tables split into their own imports share the stored file: delete it only when nothing uses it
    still_used = (
        await db.execute(select(DocumentFile.id).where(DocumentFile.storage_path == storage_path).limit(1))
    ).first()
    if still_used is None:
        await file_store.delete(storage_path)
    return {"status": "removed"}


class SheetAnalysis(BaseModel):
    """One table found in the workbook (a sheet can hold several)."""

    sheet_name: str
    headers: list[str]
    total_rows: int
    preview_rows: list[dict[str, Any]]
    table_id: str = ""
    label: str = ""
    kind: str = "records"  # records | document | ignored
    selected: bool = True
    hidden: bool = False
    reasons: list[str] = []
    skipped: list[dict[str, Any]] = []
    region: dict[str, Any] | None = None
    column_samples: dict[str, list[str]] = {}  # up to 300 values per column, spread over the whole table


class JobAnalysis(BaseModel):
    file_id: str
    file_name: str
    sheets: list[SheetAnalysis]
    has_formulas: bool = False
    formulas: list[dict[str, Any]] = []  # {cell, expression, cached_value}; never evaluated
    preset_table_id: str | None = None  # this import was split from a workbook for one table
    batch_id: str | None = None
    split_table_ids: list[str] = []  # tables of this workbook that already have their own import


async def _split_table_ids(db: AsyncSession, job: ImportJob) -> set[str]:
    batch_id = (job.config or {}).get("batch_id")
    if not batch_id:
        return set()
    configs = (
        await db.execute(
            select(ImportJob.config).where(
                ImportJob.tenant_id == job.tenant_id,
                ImportJob.id != job.id,
                ImportJob.config["batch_id"].astext == str(batch_id),
            )
        )
    ).scalars()
    return {str(((c or {}).get("region") or {}).get("table_id")) for c in configs if (c or {}).get("region")}


def _col_name(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def _table_label(region: dict[str, Any] | None, sheet: str, multi: bool) -> str:
    if not region or not multi:
        return sheet
    first = region.get("header_rows") or [region.get("data_start")]
    return f"{sheet} - table at {_col_name(int(region.get('first_col', 0)))}{first[0]}"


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
    parser = table_parser(file_row.file_name)
    doc = await asyncio.to_thread(parser.parse_sync, local_file, str(file_row.id), file_row.file_name)
    has_formulas = await asyncio.to_thread(parser.has_formulas, local_file)
    formulas: list[dict[str, Any]] = []
    if has_formulas:
        formulas = await asyncio.to_thread(parser.read_formulas, local_file, None, 50)
    per_sheet: dict[str, int] = {}
    for t in doc.tables:
        per_sheet[t.sheet_name or ""] = per_sheet.get(t.sheet_name or "", 0) + 1
    sheets: list[SheetAnalysis] = []
    for t in doc.tables:
        r = t.region or {}
        name = t.sheet_name or ""
        sheets.append(
            SheetAnalysis(
                sheet_name=name,
                headers=t.headers,
                total_rows=t.total_rows,
                preview_rows=[json_safe(row) for row in t.rows[:5]],
                table_id=str(r.get("table_id") or name),
                label=_table_label(t.region, name, per_sheet[name] > 1),
                kind=str(r.get("kind") or ("records" if t.headers else "ignored")),
                selected=bool(r.get("selected", bool(t.headers))),
                hidden=bool(r.get("hidden", False)),
                reasons=list(r.get("reasons") or []),
                skipped=list(r.get("skipped") or []),
                region=json_safe(t.region) if t.region else None,
                column_samples=t.column_samples,
            )
        )
    preset = ((job.config or {}).get("region") or {}).get("table_id")
    return JobAnalysis(
        has_formulas=has_formulas,
        formulas=formulas,
        file_id=str(file_row.id),
        file_name=file_row.file_name,
        sheets=sheets,
        preset_table_id=preset,
        batch_id=(job.config or {}).get("batch_id"),
        split_table_ids=sorted(await _split_table_ids(db, job)),
    )


class SplitTablesRequest(BaseModel):
    table_ids: list[str]  # the other tables of this workbook, each imported on its own


class SplitTablesResponse(BaseModel):
    batch_id: str
    jobs: list[dict[str, str]]  # {id, title, table_id}


@router.post("/jobs/{job_id}/split-tables", response_model=SplitTablesResponse)
async def split_tables(
    job_id: str,
    req: SplitTablesRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Create one import per extra table of the workbook, grouped with this one by a batch id.

    Each new import reads the same stored file but only its own table, and then goes through the same
    mapping, review, approval and rollback as any import.
    """
    job = await _load_job(db, current_user, job_id)
    file_row = _spreadsheet_of(job)
    local_file = await file_store.materialize(file_row.storage_path)
    doc = await asyncio.to_thread(table_parser(file_row.file_name).parse_sync, local_file, str(file_row.id), file_row.file_name)
    by_id = {str((t.region or {}).get("table_id")): t for t in doc.tables if t.region}
    unknown = [t for t in req.table_ids if t not in by_id]
    if unknown:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Unknown tables {unknown}.")
    config = dict(job.config or {})
    batch_id = str(config.get("batch_id") or uuid.uuid4())
    config["batch_id"] = batch_id
    job.config = config
    per_sheet: dict[str, int] = {}
    for t in doc.tables:
        per_sheet[t.sheet_name or ""] = per_sheet.get(t.sheet_name or "", 0) + 1
    created: list[dict[str, str]] = []
    already = await _split_table_ids(db, job)  # clicking twice must not import a table twice
    own = ((job.config or {}).get("region") or {}).get("table_id")
    for table_id in dict.fromkeys(req.table_ids):
        if table_id in already or table_id == own:
            continue
        t = by_id[table_id]
        label = _table_label(t.region, t.sheet_name or "", per_sheet[t.sheet_name or ""] > 1)
        new_job = ImportJob(
            tenant_id=job.tenant_id,
            title=f"{job.title} - {label}",
            import_mode=job.import_mode,
            status="QUEUED",
            created_by_user_id=uuid.UUID(current_user.user_id),
            config={"batch_id": batch_id, "sheet_name": t.sheet_name, "region": json_safe(t.region)},
        )
        db.add(new_job)
        await db.flush()
        db.add(
            DocumentFile(
                tenant_id=file_row.tenant_id,
                import_job_id=new_job.id,
                file_name=file_row.file_name,
                file_size_bytes=file_row.file_size_bytes,
                mime_type=file_row.mime_type,
                storage_path=file_row.storage_path,
                sha256_hash=file_row.sha256_hash,
                quarantine_status=file_row.quarantine_status,
                detected_type=file_row.detected_type,
            )
        )
        created.append({"id": str(new_job.id), "title": new_job.title, "table_id": table_id})
    await db.commit()
    return SplitTablesResponse(batch_id=batch_id, jobs=created)


class ProcessJobRequest(BaseModel):
    schema_id: str
    mapping: dict[str, str]  # source column header -> target schema field
    sheet_name: str | None = None
    region: dict[str, Any] | None = None  # the table chosen in the analysis step (sheet_profiler output)


class DryRunFieldOut(BaseModel):
    source_column: str
    field_name: str
    failed: int
    share: float
    examples: list[dict[str, Any]]


class DryRunResponse(BaseModel):
    rows_checked: int
    fields: list[DryRunFieldOut]
    warnings: list[str]  # columns that would block more than 20% of the sampled rows


@router.post("/jobs/{job_id}/dry-run", response_model=DryRunResponse)
async def dry_run_job(
    job_id: str,
    req: ProcessJobRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Validate the mapping on ~1,000 sampled rows before processing; nothing is stored."""
    job = await _load_job(db, current_user, job_id)
    file_row = _spreadsheet_of(job)
    schema_uuid = parse_uuid(req.schema_id, "schema_id")
    owned = await db.execute(
        select(SchemaDefinition.id).where(
            SchemaDefinition.id == schema_uuid, SchemaDefinition.tenant_id == uuid.UUID(current_user.tenant_id)
        )
    )
    if owned.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema not found.")
    fields = await schema_registry.get_field_dtos(schema_uuid, db)
    region = req.region or (job.config or {}).get("region")
    local_file = await file_store.materialize(file_row.storage_path)
    rows = await asyncio.to_thread(sample_rows, local_file, req.sheet_name, region, file_row.file_name)
    result = await check_mapping(db, current_user.tenant_id, rows, req.mapping, fields)
    return DryRunResponse(
        rows_checked=result.rows_checked,
        fields=[DryRunFieldOut(**vars(c)) for c in result.fields],
        warnings=result.warnings,
    )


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

    region = req.region or (job.config or {}).get("region")
    headers = await asyncio.to_thread(
        table_parser(file_row.file_name).read_headers, await file_store.materialize(file_row.storage_path), req.sheet_name, region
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
        "sheet_name": (region or {}).get("sheet") or req.sheet_name,
        "mapping": req.mapping,
        **({"region": region} if region else {}),
        **({"batch_id": (job.config or {})["batch_id"]} if (job.config or {}).get("batch_id") else {}),
    }
    job.error_message = None
    # the confirmed mapping is remembered: the next file with these columns maps itself
    await remember_mapping(db, current_user.tenant_id, schema_uuid, headers, req.mapping)
    await db.commit()
    await db.refresh(job, attribute_names=["files"])

    enqueue(background_tasks, run_import_pipeline, current_user.tenant_id, str(job.id))
    return _job_response(job)
