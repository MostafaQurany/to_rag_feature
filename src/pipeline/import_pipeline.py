"""Background import pipeline for spreadsheets.

    QUEUED --process--> PARSING --> STAGING   (or FAILED with error_message)

The column mapping is chosen/confirmed by a human beforehand (stored in ``job.config``).
Nothing here invents values: unmapped or empty cells stay null and required fields that are
missing become CRITICAL validation errors for the reviewer to fix.
"""

import asyncio
import json
import logging
import uuid
from typing import Any

from openpyxl.utils import get_column_letter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import tenant_context
from src.parsers.excel_streamer import ExcelStreamParser
from src.schemas.registry import SchemaFieldDTO, schema_registry
from src.storage.file_store import file_store
from src.storage.models import DocumentFile, Entity, ImportJob, SchemaDefinition, StagingRecord
from src.validation.dedup import entity_deduplicator
from src.validation.deterministic import (
    ValidationErrorDetail,
    deterministic_validator,
    json_safe,
    status_from_errors,
)

logger = logging.getLogger(__name__)

BATCH_SIZE = 500
SPREADSHEET_TYPE = "SPREADSHEET"


async def _load_reference_values(
    db: AsyncSession, tenant_uuid: uuid.UUID, fields: list[SchemaFieldDTO]
) -> dict[tuple[str, str], set[str]]:
    """Current attribute values of every (schema name, attribute) the schema references."""
    wanted = {
        (f.references_schema, f.references_field)
        for f in fields
        if f.references_schema and f.references_field
    }
    out: dict[tuple[str, str], set[str]] = {}
    for schema_name, attribute in wanted:
        rows = await db.execute(
            select(Entity.attributes[attribute].astext)
            .join(SchemaDefinition, SchemaDefinition.id == Entity.schema_id)
            .where(
                Entity.tenant_id == tenant_uuid,
                Entity.is_current.is_(True),
                SchemaDefinition.name == schema_name,
            )
        )
        out[(schema_name, attribute)] = {v for v in rows.scalars() if v is not None}
    return out


class PipelineError(ValueError):
    """Expected, user-explainable failure (message is shown in the UI)."""


async def run_import_pipeline(tenant_id: str, job_id: str) -> None:
    """Entry point used by FastAPI background tasks (and later a Celery worker)."""
    try:
        await _process(tenant_id, uuid.UUID(job_id))
    except Exception as exc:
        logger.exception("Import pipeline failed for job %s", job_id)
        message = (
            str(exc)[:500]
            if isinstance(exc, PipelineError)
            else "Processing failed unexpectedly. Check the server logs and retry."
        )
        await _mark_failed(tenant_id, uuid.UUID(job_id), message)


async def _mark_failed(tenant_id: str, job_uuid: uuid.UUID, message: str) -> None:
    async with tenant_context(tenant_id) as db:
        job = await db.get(ImportJob, job_uuid)
        if job is not None:
            job.status = "FAILED"
            job.error_message = message


async def _process(tenant_id: str, job_uuid: uuid.UUID) -> None:
    tenant_uuid = uuid.UUID(tenant_id)

    async with tenant_context(tenant_id) as db:
        job = await db.get(ImportJob, job_uuid)
        if job is None or job.config is None:
            raise PipelineError("Import job has no confirmed configuration.")
        config: dict[str, Any] = dict(job.config)
        schema_id = uuid.UUID(config["schema_id"])
        mapping: dict[str, str] = config["mapping"]
        sheet_name: str | None = config.get("sheet_name")

        job.status = "PARSING"
        job.error_message = None
        await db.commit()

        file_row = (
            await db.execute(
                select(DocumentFile)
                .where(
                    DocumentFile.import_job_id == job_uuid,
                    DocumentFile.detected_type == SPREADSHEET_TYPE,
                )
                .order_by(DocumentFile.created_at.asc())
            )
        ).scalars().first()
        if file_row is None:
            raise PipelineError("No spreadsheet file was uploaded for this job.")

        fields = await schema_registry.get_field_dtos(schema_id, db)
        if not fields:
            raise PipelineError("The selected schema has no fields.")
        key_fields = [f.field_name for f in fields if f.is_key]

        # Re-running a FAILED job must not leave stale rows behind
        await db.execute(delete(StagingRecord).where(StagingRecord.import_job_id == job_uuid))

        ref_values = await _load_reference_values(db, tenant_uuid, fields)

        parser = ExcelStreamParser(batch_size=BATCH_SIZE)
        local_file = await file_store.materialize(file_row.storage_path)
        with_formulas = await asyncio.to_thread(parser.has_formulas, local_file)
        headers = await asyncio.to_thread(parser.read_headers, local_file, sheet_name)
        col_letter = {h: get_column_letter(i + 1) for i, h in enumerate(headers)}
        rows_iter = parser.stream_rows(local_file, sheet_name, with_formulas=with_formulas)

        seen_keys: dict[str, int] = {}
        seen_fingerprints: dict[str, tuple[str, int]] = {}
        counts = {"total": 0, "valid": 0, "warning": 0, "critical": 0}

        while True:
            batch = await asyncio.to_thread(next, rows_iter, None)
            if batch is None:
                break
            for row in batch:
                row_idx = int(row["_row_index"])
                sheet = str(row["_sheet"])
                source_values = {k: v for k, v in row.items() if not k.startswith("_")}
                row_formulas: dict[str, str] = row.get("_formulas") or {}
                mapped_raw = {target: source_values.get(src) for src, target in mapping.items()}

                result = deterministic_validator.validate_row(row_idx, mapped_raw, fields)
                errors: list[ValidationErrorDetail] = list(result.errors)
                normalized = json_safe(result.normalized_row)

                if key_fields and all(normalized.get(k) is not None for k in key_fields):
                    comp = entity_deduplicator.compute_composite_key(normalized, key_fields)
                    first_row = seen_keys.get(comp)
                    if first_row is not None:
                        errors.append(
                            ValidationErrorDetail(
                                row_index=row_idx,
                                field_name=key_fields[0],
                                rejected_value=normalized.get(key_fields[0]),
                                error_type="DUPLICATE_KEY",
                                message=f"Duplicate business key; same as row {first_row}.",
                                severity="CRITICAL",
                            )
                        )
                    else:
                        seen_keys[comp] = row_idx

                # Cross-record rule: values must exist in the referenced schema's entities
                for sf in fields:
                    if sf.references_schema and sf.references_field:
                        value = normalized.get(sf.field_name)
                        known = ref_values.get((sf.references_schema, sf.references_field), set())
                        if value is not None and str(value) not in known:
                            errors.append(
                                ValidationErrorDetail(
                                    row_index=row_idx,
                                    field_name=sf.field_name,
                                    rejected_value=value,
                                    error_type="UNKNOWN_REFERENCE",
                                    message=(
                                        f"No {sf.references_schema} with {sf.references_field} "
                                        f"'{value}' exists."
                                    ),
                                    severity="CRITICAL",
                                )
                            )

                # Same values under a different business key: flag for a human, never merge
                if key_fields:
                    signal = {
                        k: v for k, v in normalized.items() if k not in key_fields and v is not None
                    }
                    if len(signal) >= 2:
                        fingerprint = json.dumps(signal, sort_keys=True, default=str)
                        row_key = "|".join(str(normalized.get(k)) for k in key_fields)
                        earlier = seen_fingerprints.get(fingerprint)
                        if earlier is None:
                            seen_fingerprints[fingerprint] = (row_key, row_idx)
                        elif earlier[0] != row_key:
                            errors.append(
                                ValidationErrorDetail(
                                    row_index=row_idx,
                                    field_name=next(iter(signal)),
                                    rejected_value=None,
                                    error_type="POTENTIAL_DUPLICATE",
                                    message=(
                                        f"All other values match row {earlier[1]} but the key differs; "
                                        "confirm this is not a duplicate."
                                    ),
                                    severity="WARNING",
                                )
                            )

                # Formula cells: flag never-calculated results instead of guessing them
                for header, expression in row_formulas.items():
                    target = mapping.get(header)
                    if target and source_values.get(header) is None:
                        errors.append(
                            ValidationErrorDetail(
                                row_index=row_idx,
                                field_name=target,
                                rejected_value=expression,
                                error_type="FORMULA_NOT_CALCULATED",
                                message=f"Formula {expression} has no calculated value in the file.",
                                severity="CRITICAL",
                            )
                        )

                error_dicts = [e.model_dump(mode="json") for e in errors]
                status = status_from_errors(error_dicts)
                counts["total"] += 1
                counts[
                    {"VALID": "valid", "WARNING": "warning", "CRITICAL_ERROR": "critical"}[status]
                ] += 1

                db.add(
                    StagingRecord(
                        tenant_id=tenant_uuid,
                        import_job_id=job_uuid,
                        schema_id=schema_id,
                        row_index=row_idx,
                        raw_payload=json_safe(source_values),
                        normalized_payload=normalized,
                        provenance_pointer={
                            "file_id": str(file_row.id),
                            "file_name": file_row.file_name,
                            "sheet": sheet,
                            "row": row_idx,
                            "cells": {
                                target: f"{col_letter.get(src, '?')}{row_idx}"
                                for src, target in mapping.items()
                            },
                            **(
                                {"formulas": {mapping[h]: x for h, x in row_formulas.items() if h in mapping}}
                                if row_formulas
                                else {}
                            ),
                        },
                        validation_status=status,
                        validation_errors=error_dicts or None,
                    )
                )
            await db.flush()

        if counts["total"] == 0:
            raise PipelineError("No data rows were found in the selected sheet.")

        job = await db.get(ImportJob, job_uuid)
        assert job is not None
        score = round(100 * (counts["total"] - counts["critical"]) / counts["total"], 2)
        job.config = {
            **config,
            "quality": {**counts, "score_percent": score},
            "columns": [f.field_name for f in fields],  # the review table's columns, O(1) to read later
        }
        job.status = "STAGING"
        job.error_message = None
        await db.commit()
