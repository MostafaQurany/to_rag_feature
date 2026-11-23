"""Entity versioning for full-snapshot and delta imports, done in set-based SQL.

Rules (unchanged from the in-memory version this replaces):
* Records with a business key (schema fields flagged ``is_key``) are matched against the
  current entity of the same key. Unchanged rows create nothing; changed rows supersede the
  current version (``is_current`` -> False) and insert ``version + 1``.
* Records without a key can never be matched, so they are always inserted as version 1.
* DELTA never touches entities missing from the file.
* FULL_SNAPSHOT reports current entities that are missing from the file. They are only
  retired (soft, ``is_current = False``, row kept) when the reviewer explicitly confirms.

How it scales: nothing is loaded into Python. Each window of staged rows (by ``row_index``) is
applied with one statement that compares it with the current entities and writes the new versions,
and every window is its own transaction. The entities themselves carry ``import_job_id`` /
``superseded_by_job_id`` / ``retired_by_job_id``, so a rollback is one UPDATE/DELETE by job id, not a
list of a million ids. Re-running a window is harmless: rows already written compare equal to their
staged values and count as unchanged, which is also what makes an interrupted commit resumable.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.storage.models import ImportJob

COMMIT_WINDOW = 20_000  # staged rows applied per transaction


class DuplicateKeyError(ValueError):
    """Two staging records in one job share the same business key."""


class DeletionsNotConfirmedError(ValueError):
    """A full snapshot would retire existing entities and the reviewer has not confirmed."""

    def __init__(self, missing_count: int) -> None:
        super().__init__(
            f"{missing_count} existing records are absent from this full snapshot. "
            "Re-submit with confirm_deletions=true to retire them."
        )
        self.missing_count = missing_count


@dataclass
class CommitStats:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    retired: int = 0
    missing_from_snapshot: int = 0

    @property
    def written(self) -> int:
        return self.created + self.updated


_NOT_EXCLUDED = "s.validation_status <> 'EXCLUDED'"


async def check_duplicate_keys(db: AsyncSession, tenant_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Refuse to commit when two included rows share a business key (a reviewer edit can cause this)."""
    row = (
        await db.execute(
            text(
                f"""
                SELECT min(s.row_index), max(s.row_index) FROM staging_records s
                WHERE s.tenant_id = :t AND s.import_job_id = :j AND {_NOT_EXCLUDED}
                  AND s.business_key_hash IS NOT NULL
                GROUP BY s.business_key_hash HAVING count(*) > 1 ORDER BY min(s.row_index) LIMIT 1
                """
            ),
            {"t": tenant_id, "j": job_id},
        )
    ).first()
    if row is not None:
        raise DuplicateKeyError(f"Rows {row[0]} and {row[1]} share the same business key.")


async def count_missing_from_snapshot(
    db: AsyncSession, tenant_id: uuid.UUID, job_id: uuid.UUID, schema_id: uuid.UUID
) -> int:
    """Current entities of this schema whose key does not appear among the job's included rows."""
    return int(
        (
            await db.execute(
                text(
                    f"""
                    SELECT count(*) FROM entities e
                    WHERE e.tenant_id = :t AND e.schema_id = :sid AND e.is_current
                      AND e.external_key IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM staging_records s
                          WHERE s.tenant_id = :t AND s.import_job_id = :j AND {_NOT_EXCLUDED}
                            AND s.business_key_hash = e.external_key)
                    """
                ),
                {"t": tenant_id, "j": job_id, "sid": schema_id},
            )
        ).scalar_one()
    )


async def retire_missing(
    db: AsyncSession, tenant_id: uuid.UUID, job_id: uuid.UUID, schema_id: uuid.UUID
) -> int:
    result = await db.execute(
        text(
            f"""
            UPDATE entities e SET is_current = false, retired_by_job_id = :j, updated_at = now()
            WHERE e.tenant_id = :t AND e.schema_id = :sid AND e.is_current AND e.external_key IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM staging_records s
                  WHERE s.tenant_id = :t AND s.import_job_id = :j AND {_NOT_EXCLUDED}
                    AND s.business_key_hash = e.external_key)
            """
        ),
        {"t": tenant_id, "j": job_id, "sid": schema_id},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


# Keyed rows of one window: new key -> version 1; changed values -> new version, old one superseded;
# identical values -> nothing. The comparison ignores nulls on both sides, like the previous in-memory
# check (a field added to the schema later is null in old rows and must not count as a change).
_KEYED_WINDOW = f"""
WITH src AS MATERIALIZED (
    SELECT s.business_key_hash AS k, s.normalized_payload AS attrs, s.raw_payload AS raw,
           s.provenance_pointer AS prov
    FROM staging_records s
    WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.schema_id = :sid AND {_NOT_EXCLUDED}
      AND s.business_key_hash IS NOT NULL AND s.row_index > :a AND s.row_index <= :b
), changed AS (
    UPDATE entities e SET is_current = false, superseded_by_job_id = :j, updated_at = now()
    FROM src s
    WHERE e.tenant_id = :t AND e.schema_id = :sid AND e.is_current AND e.external_key = s.k
      AND jsonb_strip_nulls(e.attributes) <> jsonb_strip_nulls(s.attrs)
    RETURNING e.external_key AS k, e.version AS old_version
)
INSERT INTO entities (id, tenant_id, schema_id, external_key, attributes, raw_source_values,
                      provenance_summary, version, is_current, import_job_id, created_at, updated_at)
SELECT gen_random_uuid(), :t, :sid, s.k, s.attrs, s.raw,
       s.prov || jsonb_build_object('import_job_id', CAST(:jtxt AS text)),
       COALESCE(ch.old_version, 0) + 1, true, :j, now(), now()
FROM src s
LEFT JOIN entities c ON c.tenant_id = :t AND c.schema_id = :sid AND c.is_current AND c.external_key = s.k
LEFT JOIN changed ch ON ch.k = s.k
WHERE c.id IS NULL OR ch.k IS NOT NULL
RETURNING version
"""

_KEYED_WINDOW_COUNT = f"""
SELECT count(*) FROM staging_records s
WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.schema_id = :sid AND {_NOT_EXCLUDED}
  AND s.business_key_hash IS NOT NULL AND s.row_index > :a AND s.row_index <= :b
"""

# Rows of a schema with no business key can never be matched: always version 1.
_UNKEYED_WINDOW = f"""
INSERT INTO entities (id, tenant_id, schema_id, external_key, attributes, raw_source_values,
                      provenance_summary, version, is_current, import_job_id, created_at, updated_at)
SELECT gen_random_uuid(), :t, :sid, NULL, s.normalized_payload, s.raw_payload,
       s.provenance_pointer || jsonb_build_object('import_job_id', CAST(:jtxt AS text)),
       1, true, :j, now(), now()
FROM staging_records s
WHERE s.tenant_id = :t AND s.import_job_id = :j AND s.schema_id = :sid AND {_NOT_EXCLUDED}
  AND s.row_index > :a AND s.row_index <= :b
  AND NOT EXISTS (SELECT 1 FROM entities x WHERE x.import_job_id = :j AND x.external_key IS NULL
                  AND (x.provenance_summary->>'row')::int = s.row_index
                  AND x.schema_id = :sid AND x.tenant_id = :t)
RETURNING version
"""


async def apply_window(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    job: ImportJob,
    schema_id: uuid.UUID,
    keyed: bool,
    after_row: int,
    up_to_row: int,
) -> CommitStats:
    """Apply staged rows ``after_row < row_index <= up_to_row`` of one schema; caller commits."""
    params = {
        "t": tenant_id,
        "j": job.id,
        "jtxt": str(job.id),
        "sid": schema_id,
        "a": after_row,
        "b": up_to_row,
    }
    stats = CommitStats()
    # CTE results have no statistics, so the planner would pick nested loops over every current entity
    # (quadratic as the table grows); hash joins keyed on external_key are what this statement needs.
    await db.execute(text("SET LOCAL enable_nestloop = off"))
    if keyed:
        total = int((await db.execute(text(_KEYED_WINDOW_COUNT), params)).scalar_one())
        versions = (await db.execute(text(_KEYED_WINDOW), params)).scalars().all()
        stats.created = sum(1 for v in versions if v == 1)
        stats.updated = sum(1 for v in versions if v > 1)
        stats.unchanged = total - len(versions)
    else:
        versions = (await db.execute(text(_UNKEYED_WINDOW), params)).scalars().all()
        stats.created = len(versions)
    return stats
