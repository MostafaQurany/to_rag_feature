"""Check a mapping on a sample of the table before the whole file is processed.

The full import stages every row; finding out at the end that 12,000 rows are blocked because a column was
mapped to the wrong field (or a reference points at an empty schema) wastes the run and confuses the
reviewer. This reads a bounded number of rows (spread by reservoir sampling), validates the mapped values
with the same deterministic validator and the same reference rule as the pipeline, and reports per field
how many sampled rows would fail, with examples. Nothing is stored.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.finance.normalize import build_loose_index, loose_key
from src.parsers.tables import table_parser
from src.schemas.registry import SchemaFieldDTO
from src.storage.models import Entity, SchemaDefinition
from src.validation.deterministic import deterministic_validator, json_safe

SAMPLE_ROWS = 1_000
MAX_ROWS_READ = 20_000  # bounded: a 1M-row file is judged on its first 20k rows, sampled evenly
WARN_SHARE = 0.2


@dataclass
class FieldCheck:
    source_column: str
    field_name: str
    failed: int = 0
    share: float = 0.0
    examples: list[dict[str, Any]] = field(default_factory=list)  # [{row, value, message}]


@dataclass
class DryRunResult:
    rows_checked: int
    fields: list[FieldCheck]
    warnings: list[str]


def sample_rows(
    file_path: str, sheet_name: str | None, region: dict[str, Any] | None, file_name: str = ".xlsx"
) -> list[dict[str, Any]]:
    parser = table_parser(file_name, batch_size=1_000)
    rng = random.Random(0)
    kept: list[dict[str, Any]] = []
    seen = 0
    for batch in parser.stream_rows(file_path, sheet_name, region=region):
        for row in batch:
            seen += 1
            if len(kept) < SAMPLE_ROWS:
                kept.append(row)
            else:
                j = rng.randrange(seen)
                if j < SAMPLE_ROWS:
                    kept[j] = row
            if seen >= MAX_ROWS_READ:
                return kept
    return kept


async def _known_references(
    db: AsyncSession, tenant_id: str, f: SchemaFieldDTO, values: set[str]
) -> set[str]:
    if not values or not f.references_schema or not f.references_field:
        return set()
    attr = Entity.attributes[f.references_field].astext
    res = await db.execute(
        select(attr)
        .join(SchemaDefinition, SchemaDefinition.id == Entity.schema_id)
        .where(
            Entity.tenant_id == uuid.UUID(tenant_id),
            Entity.is_current.is_(True),
            SchemaDefinition.name == f.references_schema,
            attr.in_(list(values)),
        )
    )
    return {v for v in res.scalars() if v is not None}


async def _all_references(db: AsyncSession, tenant_id: str, f: SchemaFieldDTO) -> set[str]:
    if not f.references_schema or not f.references_field:
        return set()
    attr = Entity.attributes[f.references_field].astext
    res = await db.execute(
        select(attr)
        .join(SchemaDefinition, SchemaDefinition.id == Entity.schema_id)
        .where(
            Entity.tenant_id == uuid.UUID(tenant_id),
            Entity.is_current.is_(True),
            SchemaDefinition.name == f.references_schema,
        )
    )
    return {v for v in res.scalars() if v is not None}


async def check_mapping(
    db: AsyncSession,
    tenant_id: str,
    rows: list[dict[str, Any]],
    mapping: dict[str, str],
    fields: list[SchemaFieldDTO],
) -> DryRunResult:
    by_name = {f.field_name: f for f in fields}
    checks: list[FieldCheck] = []
    for source, target in mapping.items():
        f = by_name.get(target)
        if f is None:
            continue
        check = FieldCheck(source_column=source, field_name=target)
        normalized: list[tuple[int, Any, Any]] = []
        for row in rows:
            raw = row.get(source)
            value, errors = deterministic_validator.validate_field(int(row["_row_index"]), f, raw)
            critical = [e for e in errors if e.severity == "CRITICAL"]
            if critical:
                check.failed += 1
                if len(check.examples) < 5:
                    check.examples.append(
                        {"row": row["_row_index"], "value": json_safe(raw), "message": critical[0].message}
                    )
            else:
                normalized.append((int(row["_row_index"]), raw, json_safe(value)))
        if f.references_schema and f.references_field:
            values = {str(v) for _, _, v in normalized if v is not None}
            known = await _known_references(db, tenant_id, f, values)
            loose: dict[str, list[str]] | None = None
            for row_idx, raw, value in normalized:
                if value is not None and str(value) not in known:
                    if loose is None:  # same rule as the import: one stored ID written differently is linked
                        loose = build_loose_index(await _all_references(db, tenant_id, f))
                    if len(loose.get(loose_key(value), [])) == 1:
                        continue
                    check.failed += 1
                    if len(check.examples) < 5:
                        check.examples.append(
                            {
                                "row": row_idx,
                                "value": json_safe(raw),
                                "message": f"No {f.references_schema} with {f.references_field} '{value}' exists.",
                            }
                        )
        check.share = round(check.failed / len(rows), 3) if rows else 0.0
        checks.append(check)
    warnings = [
        f"'{c.source_column}' -> {c.field_name}: {c.failed} of {len(rows)} sampled rows would be blocked "
        f"({round(c.share * 100)}%), e.g. row {c.examples[0]['row']}: {c.examples[0]['message']} "
        "Probably the wrong field, type or reference."
        for c in checks
        if c.share > WARN_SHARE and c.examples
    ]
    return DryRunResult(rows_checked=len(rows), fields=checks, warnings=warnings)
