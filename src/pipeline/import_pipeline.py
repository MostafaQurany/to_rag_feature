"""Background import pipeline for spreadsheets.

    QUEUED --process--> PARSING --> STAGING   (or FAILED with error_message)

The column mapping is chosen/confirmed by a human beforehand (stored in ``job.config``).
Nothing here invents values: unmapped or empty cells stay null and required fields that are
missing become CRITICAL validation errors for the reviewer to fix.
"""

import asyncio
import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from openpyxl.utils import get_column_letter
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import tenant_context
from src.finance.checks import CHECKS_BY_SCHEMA, run_finance_checks
from src.finance.normalize import build_loose_index, loose_key
from src.parsers.tables import table_parser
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

BATCH_SIZE = 2000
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
        await db.commit()

        ref_values = await _load_reference_values(db, tenant_uuid, fields)
        loose_index: dict[tuple[str, str], dict[str, list[str]]] = {}  # built on the first unmatched value

        parser = table_parser(file_row.file_name, batch_size=BATCH_SIZE)  # .xlsx or .csv / .tsv
        local_file = await file_store.materialize(file_row.storage_path)
        with_formulas = await asyncio.to_thread(parser.has_formulas, local_file)
        # Column letters come from the first streamed row: opening the workbook a second time just to read
        # the header cost a full shared-string-table load.
        col_letter: dict[str, str] = {}
        skipped_rows: list[dict[str, Any]] = []  # totals / note rows inside the table, with their reason
        rows_iter = parser.stream_rows(
            local_file, sheet_name, with_formulas=with_formulas, region=config.get("region"), skipped=skipped_rows
        )

        processed = 0
        spent = {"parse": 0.0, "prepare": 0.0, "insert": 0.0}
        pending = asyncio.create_task(asyncio.to_thread(next, rows_iter, None))
        try:
            while True:
                t_a = time.perf_counter()
                batch = await pending  # parse time not hidden behind the previous batch's work
                spent["parse"] += time.perf_counter() - t_a
                if batch is None:
                    break
                pending = asyncio.create_task(asyncio.to_thread(next, rows_iter, None))  # next batch parses meanwhile
                t_b = time.perf_counter()
                staged: list[dict[str, Any]] = []
                if not col_letter and batch:
                    names = [k for k in batch[0] if not k.startswith("_")]
                    offset = parser.last_region.first_col if parser.last_region else 0  # table may start at column C
                    col_letter = {h: get_column_letter(offset + i + 1) for i, h in enumerate(names)}
                for row in batch:
                    row_idx = int(row["_row_index"])
                    sheet = str(row["_sheet"])
                    source_values = {k: v for k, v in row.items() if not k.startswith("_")}
                    row_formulas: dict[str, str] = row.get("_formulas") or {}
                    mapped_raw = {target: source_values.get(src) for src, target in mapping.items()}

                    result = deterministic_validator.validate_row(row_idx, mapped_raw, fields)
                    errors: list[ValidationErrorDetail] = list(result.errors)
                    normalized = json_safe(result.normalized_row)

                    # Cross-record rule: values must exist in the referenced schema's entities
                    for sf in fields:
                        if sf.references_schema and sf.references_field:
                            value = normalized.get(sf.field_name)
                            ref = (sf.references_schema, sf.references_field)
                            known = ref_values.get(ref, set())
                            if value is not None and str(value) not in known:
                                # CUST001 against a stored CUST-001: linked to the one stored ID it can only
                                # mean, and said so; two candidates (or none) stay an error
                                if ref not in loose_index:
                                    loose_index[ref] = build_loose_index(known)
                                candidates = loose_index[ref].get(loose_key(value), [])
                                if len(candidates) == 1:
                                    normalized[sf.field_name] = candidates[0]
                                    errors.append(
                                        ValidationErrorDetail(
                                            row_index=row_idx,
                                            field_name=sf.field_name,
                                            rejected_value=value,
                                            error_type="REFERENCE_NORMALISED",
                                            message=(
                                                f"'{value}' was linked to {sf.references_schema} "
                                                f"'{candidates[0]}' (same ID written differently). "
                                                "Correct it if that is not the same record."
                                            ),
                                            severity="WARNING",
                                        )
                                    )
                                    continue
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

                    # Hashes for the duplicate passes that run in SQL once the rows are stored
                    key_hash: str | None = None
                    fingerprint: str | None = None
                    if key_fields and all(normalized.get(k) is not None for k in key_fields):
                        key_hash = entity_deduplicator.compute_composite_key(normalized, key_fields)
                    if key_fields:
                        signal = {k: v for k, v in normalized.items() if k not in key_fields and v is not None}
                        if len(signal) >= 2:
                            fingerprint = hashlib.blake2b(
                                json.dumps(signal, sort_keys=True, default=str).encode("utf-8"), digest_size=16
                            ).hexdigest()

                    error_dicts = [e.model_dump(mode="json") for e in errors]
                    staged.append(
                        {
                            "tenant_id": tenant_uuid,
                            "import_job_id": job_uuid,
                            "schema_id": schema_id,
                            "row_index": row_idx,
                            "raw_payload": json_safe(source_values),
                            "normalized_payload": normalized,
                            "provenance_pointer": {
                                "file_id": str(file_row.id),
                                "file_name": file_row.file_name,
                                "sheet": sheet,
                                "row": row_idx,
                                "cells": {
                                    target: f"{col_letter.get(src, '?')}{row_idx}" for src, target in mapping.items()
                                },
                                **(
                                    {"formulas": {mapping[h]: x for h, x in row_formulas.items() if h in mapping}}
                                    if row_formulas
                                    else {}
                                ),
                            },
                            "validation_status": status_from_errors(error_dicts),
                            "validation_errors": error_dicts or None,
                            "business_key_hash": key_hash,
                            "fingerprint_hash": fingerprint,
                        }
                    )

                spent["prepare"] += time.perf_counter() - t_b
                t_c = time.perf_counter()
                # One statement per batch (no ORM objects kept), then a checkpoint with progress
                await _insert_staged(db, staged)
                processed += len(staged)
                await db.execute(
                    text(
                        "UPDATE import_jobs SET config = COALESCE(config, '{}'::jsonb) "
                        "|| jsonb_build_object('rows_processed', CAST(:n AS integer)) WHERE id = :j"
                    ),
                    {"n": processed, "j": job_uuid},
                )
                await db.commit()
                spent["insert"] += time.perf_counter() - t_c
        finally:
            if not pending.done():
                pending.cancel()  # a failure mid-file must not leave a parse running in the background

        logger.info(
            "Import job %s: %d rows; seconds spent parsing %.1f, validating/preparing %.1f, inserting %.1f",
            job_uuid, processed, spent["parse"], spent["prepare"], spent["insert"],
        )
        if processed == 0:
            raise PipelineError("No data rows were found in the selected sheet.")

        if key_fields:
            await _flag_duplicates(db, tenant_uuid, job_uuid, key_fields[0], fields, key_fields)
            await db.commit()
            identity = [f.field_name for f in fields if f.semantic_type == "eg_national_id" and not f.is_key]
            # only for a table of people: a row that links to another table (a guarantee of a contract)
            # legitimately repeats the same person under several keys
            is_person_table = not any(f.references_schema for f in fields)
            if identity and is_person_table:
                await _flag_identity_conflicts(db, tenant_uuid, job_uuid, schema_id, identity[0])
                await db.commit()
        # finance pack: money checks against approved contracts, schedules and cheques
        schema_name = (await db.execute(select(SchemaDefinition.name).where(SchemaDefinition.id == schema_id))).scalar_one()
        if schema_name in CHECKS_BY_SCHEMA:
            await run_finance_checks(db, tenant_uuid, job_uuid, schema_name)
            await db.commit()

        by_status = {
            st: int(n)
            for st, n in (
                await db.execute(
                    select(StagingRecord.validation_status, func.count())
                    .where(StagingRecord.import_job_id == job_uuid, StagingRecord.tenant_id == tenant_uuid)
                    .group_by(StagingRecord.validation_status)
                )
            ).all()
        }
        counts = {
            "total": processed,
            "valid": by_status.get("VALID", 0),
            "warning": by_status.get("WARNING", 0),
            "critical": by_status.get("CRITICAL_ERROR", 0),
        }

        job = await db.get(ImportJob, job_uuid)
        assert job is not None
        score = round(100 * (counts["total"] - counts["critical"]) / counts["total"], 2)
        job.config = {
            **config,
            "quality": {**counts, "score_percent": score},
            "columns": [f.field_name for f in fields],  # the review table's columns, O(1) to read later
            "rows_processed": processed,
            "timing_seconds": {k: round(v, 1) for k, v in spent.items()},  # where the time went
            # nothing is dropped silently: rows read but not imported, and the table that was read
            "skipped_rows": {"count": len(skipped_rows), "rows": skipped_rows[:200]},
            **({"region": parser.last_region.to_dict()} if parser.last_region and not config.get("region") else {}),
        }
        job.status = "STAGING"
        job.error_message = None
        await db.commit()


_STAGING_INSERT = """
    INSERT INTO staging_records
        (id, tenant_id, import_job_id, schema_id, row_index, raw_payload, normalized_payload,
         provenance_pointer, validation_status, validation_errors, business_key_hash, fingerprint_hash,
         created_at)
    SELECT id, tenant_id, import_job_id, schema_id, row_index, raw_payload, normalized_payload,
           provenance_pointer, validation_status, validation_errors, business_key_hash, fingerprint_hash,
           created_at
    FROM jsonb_to_recordset(CAST(:batch AS jsonb)) AS t(
        id uuid, tenant_id uuid, import_job_id uuid, schema_id uuid, row_index integer,
        raw_payload jsonb, normalized_payload jsonb, provenance_pointer jsonb, validation_status text,
        validation_errors jsonb, business_key_hash text, fingerprint_hash text, created_at timestamptz)
"""


async def _insert_staged(db: AsyncSession, staged: list[dict[str, Any]]) -> None:
    """Store a batch with one statement: the rows travel as a single JSON parameter.

    PostgreSQL refuses COPY into tables with row-level security (the tenant-isolation design), and a
    multi-row INSERT of JSONB values is slow; expanding one JSON array server side is the fast path that
    still runs through the session's own transaction, so RLS and the checkpoint commit are unchanged.
    """
    now = datetime.now(UTC).isoformat()
    payload = []
    for r in staged:
        row = {
            "id": str(uuid.uuid4()),
            "tenant_id": str(r["tenant_id"]),
            "import_job_id": str(r["import_job_id"]),
            "schema_id": str(r["schema_id"]),
            "row_index": r["row_index"],
            "raw_payload": r["raw_payload"],
            "normalized_payload": r["normalized_payload"],
            "provenance_pointer": r["provenance_pointer"],
            "validation_status": r["validation_status"],
            "business_key_hash": r["business_key_hash"],
            "fingerprint_hash": r["fingerprint_hash"],
            "created_at": now,
        }
        if r["validation_errors"]:
            row["validation_errors"] = r["validation_errors"]  # absent key = SQL NULL for a clean row
        payload.append(row)
    await db.execute(text(_STAGING_INSERT), {"batch": json.dumps(payload, ensure_ascii=False, default=str)})


_APPEND_ERROR = (
    "(CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END)"
)


async def _flag_identity_conflicts(
    db: AsyncSession, tenant_uuid: uuid.UUID, job_uuid: uuid.UUID, schema_id: uuid.UUID, id_field: str
) -> None:
    """Keys that collide with a different person, and people who appear under two keys.

    - A row whose key is already used by a stored record with a *different* national ID is not an update
      of that person: committing it would overwrite one customer with another (an ID reused, a typo, another
      branch's numbering). It is blocked (IDENTITY_CONFLICT) until a reviewer gives it a new ID or excludes it.
    - A row whose national ID already belongs to a record (stored or earlier in this file) under another key
      is probably the same customer twice: a warning, never merged automatically.
    Only the last 4 digits of a national ID appear in the messages.
    """
    p = {"t": tenant_uuid, "j": job_uuid, "sid": schema_id, "f": id_field}
    nid = "s.normalized_payload ->> CAST(:f AS text)"
    await db.execute(
        text(
            f"""
            UPDATE staging_records s SET
                validation_status = 'CRITICAL_ERROR',
                validation_errors = {_APPEND_ERROR} || jsonb_build_array(jsonb_build_object(
                    'row_index', s.row_index, 'field_name', CAST(:f AS text),
                    'rejected_value', '…' || right({nid}, 4),
                    'error_type', 'IDENTITY_CONFLICT',
                    'message', 'This ID already belongs to a different person (national ID ending '
                        || right(e.attributes ->> CAST(:f AS text), 4) || ', version ' || e.version
                        || '); this row has one ending ' || right({nid}, 4)
                        || '. Give the row a new ID, or exclude it to keep the stored record.',
                    'severity', 'CRITICAL'))
            FROM entities e
            WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.business_key_hash IS NOT NULL
              AND e.tenant_id = :t AND e.schema_id = :sid AND e.is_current AND e.external_key = s.business_key_hash
              AND {nid} IS NOT NULL AND e.attributes ->> CAST(:f AS text) IS NOT NULL
              AND {nid} <> e.attributes ->> CAST(:f AS text)
            """
        ),
        p,
    )
    await db.execute(
        text(
            f"""
            WITH stored AS (
                SELECT DISTINCT ON (s.id) s.id, e.attributes AS other_attrs, e.version
                FROM staging_records s
                JOIN entities e ON e.tenant_id = :t AND e.schema_id = :sid AND e.is_current
                     AND e.attributes ->> CAST(:f AS text) = {nid}
                     AND e.external_key IS DISTINCT FROM s.business_key_hash
                WHERE s.tenant_id = :t AND s.import_job_id = :j AND {nid} IS NOT NULL
            ), in_file AS (
                SELECT id, first_value(row_index) OVER w AS first_row,
                       first_value(business_key_hash) OVER w AS first_key, business_key_hash
                FROM staging_records s
                WHERE s.tenant_id = :t AND s.import_job_id = :j AND {nid} IS NOT NULL
                WINDOW w AS (PARTITION BY {nid} ORDER BY row_index)
            ), hits AS (
                SELECT id, 'a stored customer under another ID' AS what FROM stored
                UNION
                SELECT id, 'row ' || first_row || ' under another ID' FROM in_file
                WHERE business_key_hash IS DISTINCT FROM first_key
            )
            UPDATE staging_records s SET
                validation_status = CASE WHEN s.validation_status = 'CRITICAL_ERROR'
                                         THEN s.validation_status ELSE 'WARNING' END,
                validation_errors = {_APPEND_ERROR} || jsonb_build_array(jsonb_build_object(
                    'row_index', s.row_index, 'field_name', CAST(:f AS text),
                    'rejected_value', '…' || right({nid}, 4),
                    'error_type', 'POSSIBLE_SAME_PERSON',
                    'message', 'Same national ID as ' || h.what || '; probably the same customer twice. '
                        || 'Check before approving (records are never merged automatically).',
                    'severity', 'WARNING'))
            FROM (SELECT DISTINCT ON (id) id, what FROM hits) h
            WHERE s.id = h.id
            """
        ),
        p,
    )


async def _flag_duplicates(
    db: AsyncSession,
    tenant_uuid: uuid.UUID,
    job_uuid: uuid.UUID,
    key_field: str,
    fields: list[SchemaFieldDTO],
    key_fields: list[str],
) -> None:
    """Mark repeated business keys (blocking) and identical-but-differently-keyed rows (warning).

    Runs as two set-based statements over the stored hashes, so memory does not grow with the file.
    The first row with a key stays clean; every later row with the same key is flagged and names the
    first row, exactly as the old in-memory pass did.
    """
    params = {"t": tenant_uuid, "j": job_uuid, "kf": key_field}
    await db.execute(
        text(
            """
            WITH ranked AS (
                SELECT id, row_index,
                       min(row_index) OVER (PARTITION BY business_key_hash) AS first_row,
                       row_number() OVER (PARTITION BY business_key_hash ORDER BY row_index) AS rn
                FROM staging_records
                WHERE tenant_id = :t AND import_job_id = :j AND business_key_hash IS NOT NULL
            )
            UPDATE staging_records s SET
                validation_status = 'CRITICAL_ERROR',
                validation_errors = (CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END) || jsonb_build_array(
                    jsonb_build_object(
                        'row_index', r.row_index,
                        'field_name', CAST(:kf AS text),
                        'rejected_value', s.normalized_payload -> CAST(:kf AS text),
                        'error_type', 'DUPLICATE_KEY',
                        'message', 'Duplicate business key; same as row ' || r.first_row || '.',
                        'severity', 'CRITICAL'))
            FROM ranked r WHERE s.id = r.id AND r.rn > 1
            """
        ),
        params,
    )
    non_key = [f.field_name for f in fields if f.field_name not in key_fields]
    await db.execute(
        text(
            """
            WITH ranked AS (
                SELECT id, row_index, business_key_hash,
                       first_value(row_index) OVER w AS first_row,
                       first_value(business_key_hash) OVER w AS first_key,
                       row_number() OVER w AS rn
                FROM staging_records
                WHERE tenant_id = :t AND import_job_id = :j AND fingerprint_hash IS NOT NULL
                WINDOW w AS (PARTITION BY fingerprint_hash ORDER BY row_index)
            )
            UPDATE staging_records s SET
                validation_status = CASE WHEN s.validation_status = 'CRITICAL_ERROR'
                                         THEN s.validation_status ELSE 'WARNING' END,
                validation_errors = (CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END) || jsonb_build_array(
                    jsonb_build_object(
                        'row_index', r.row_index,
                        'field_name', CAST(:fp AS text),
                        'rejected_value', NULL,
                        'error_type', 'POTENTIAL_DUPLICATE',
                        'message', 'All other values match row ' || r.first_row
                                   || ' but the key differs; confirm this is not a duplicate.',
                        'severity', 'WARNING'))
            FROM ranked r
            WHERE s.id = r.id AND r.rn > 1 AND r.business_key_hash IS DISTINCT FROM r.first_key
            """
        ),
        {**params, "fp": non_key[0] if non_key else key_field},
    )
