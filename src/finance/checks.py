"""Deterministic money checks for the finance pack, run on a staged import against approved data.

Every finding is a WARNING on the rows involved, with the numbers that triggered it: these are for the
reviewer to look at, never corrected automatically, and never decided by a model. All arithmetic runs in
PostgreSQL NUMERIC (exact), over current approved records plus the rows of this import.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_APPEND = "(CASE WHEN jsonb_typeof(s.validation_errors) = 'array' THEN s.validation_errors ELSE '[]'::jsonb END)"


def _flag(error_type: str, field: str, message_sql: str) -> str:
    return f"""
        validation_status = CASE WHEN s.validation_status = 'CRITICAL_ERROR' THEN s.validation_status ELSE 'WARNING' END,
        validation_errors = {_APPEND} || jsonb_build_array(jsonb_build_object(
            'row_index', s.row_index, 'field_name', '{field}', 'rejected_value', NULL,
            'error_type', '{error_type}', 'message', {message_sql}, 'severity', 'WARNING'))
    """


# current approved records of a pack schema, by name
_CURRENT = """
    SELECT e.attributes AS a, e.external_key AS k FROM entities e
    JOIN schema_definitions d ON d.id = e.schema_id
    WHERE e.tenant_id = :t AND e.is_current AND d.name = '{name}'
"""

_STAGED = "s.tenant_id = :t AND s.import_job_id = :j AND s.validation_status <> 'EXCLUDED'"

PAYMENT_CHECKS = [
    # paid before the contract started
    f"""
    UPDATE staging_records s SET {_flag('PAYMENT_BEFORE_START', 'payment_date',
        "'Paid on ' || (s.normalized_payload->>'payment_date') || ', before contract ' || "
        "(s.normalized_payload->>'contract_number') || ' started on ' || (c.a->>'start_date') || '.'")}
    FROM ({_CURRENT.format(name='FinContract')}) c
    WHERE {_STAGED} AND c.a->>'contract_number' = s.normalized_payload->>'contract_number'
      AND c.a->>'start_date' IS NOT NULL AND s.normalized_payload->>'payment_date' IS NOT NULL
      AND CAST(s.normalized_payload->>'payment_date' AS date) < CAST(c.a->>'start_date' AS date)
    """,
    # more paid than the whole schedule asks for (approved payments not replaced by this file + this file)
    f"""
    WITH due AS (
        SELECT i.a->>'contract_number' AS cn, sum(CAST(i.a->>'amount_due' AS numeric)) AS total
        FROM ({_CURRENT.format(name='FinInstallment')}) i GROUP BY 1
    ), mine AS (
        SELECT s.normalized_payload->>'contract_number' AS cn, sum(CAST(s.normalized_payload->>'amount' AS numeric)) AS paid,
               array_agg(s.business_key_hash) AS keys
        FROM staging_records s
        WHERE {_STAGED} AND s.validation_status <> 'CRITICAL_ERROR' AND s.normalized_payload->>'amount' IS NOT NULL
        GROUP BY 1
    ), before AS (
        SELECT p.a->>'contract_number' AS cn, sum(CAST(p.a->>'amount' AS numeric)) AS paid
        FROM ({_CURRENT.format(name='FinPayment')}) p
        JOIN mine m ON m.cn = p.a->>'contract_number'
        WHERE NOT (p.k = ANY(m.keys))
        GROUP BY 1
    ), over AS (
        SELECT m.cn, d.total, coalesce(b.paid, 0) + m.paid AS paid
        FROM mine m JOIN due d ON d.cn = m.cn LEFT JOIN before b ON b.cn = m.cn
        WHERE coalesce(b.paid, 0) + m.paid > d.total
    )
    UPDATE staging_records s SET {_flag('OVERPAID_CONTRACT', 'amount',
        "'Contract ' || o.cn || ': payments total ' || o.paid || ' but the schedule only asks for ' || o.total || '.'")}
    FROM over o
    WHERE {_STAGED} AND s.normalized_payload->>'contract_number' = o.cn
    """,
]

CHEQUE_CHECKS = [
    # cheque amount differs from the installment it is for
    f"""
    UPDATE staging_records s SET {_flag('CHEQUE_AMOUNT_MISMATCH', 'amount',
        "'Cheque amount ' || (s.normalized_payload->>'amount') || ' but installment ' || "
        "(s.normalized_payload->>'installment_no') || ' of ' || (s.normalized_payload->>'contract_number') || "
        "' is ' || (i.a->>'amount_due') || '.'")}
    FROM ({_CURRENT.format(name='FinInstallment')}) i
    WHERE {_STAGED} AND i.a->>'contract_number' = s.normalized_payload->>'contract_number'
      AND i.a->>'installment_no' = s.normalized_payload->>'installment_no'
      AND s.normalized_payload->>'amount' IS NOT NULL
      AND CAST(i.a->>'amount_due' AS numeric) <> CAST(s.normalized_payload->>'amount' AS numeric)
    """,
    # due after the contract ends
    f"""
    UPDATE staging_records s SET {_flag('CHEQUE_AFTER_CONTRACT_END', 'due_date',
        "'Cheque due ' || (s.normalized_payload->>'due_date') || ', after contract ' || "
        "(s.normalized_payload->>'contract_number') || ' ends on ' || (c.a->>'end_date') || '.'")}
    FROM ({_CURRENT.format(name='FinContract')}) c
    WHERE {_STAGED} AND c.a->>'contract_number' = s.normalized_payload->>'contract_number'
      AND c.a->>'end_date' IS NOT NULL AND s.normalized_payload->>'due_date' IS NOT NULL
      AND CAST(s.normalized_payload->>'due_date' AS date) > CAST(c.a->>'end_date' AS date)
    """,
    # a settled cheque (cleared, cancelled, replaced) reported in an earlier state again
    f"""
    UPDATE staging_records s SET {_flag('STATUS_BACKWARDS', 'status',
        "'This cheque was ' || (q.a->>'status') || ' in the approved data; this file says ' || "
        "(s.normalized_payload->>'status') || '.'")}
    FROM ({_CURRENT.format(name='FinCheque')}) q
    WHERE {_STAGED} AND q.k = s.business_key_hash
      AND q.a->>'status' IN ('cleared', 'cancelled', 'replaced')
      AND s.normalized_payload->>'status' IS DISTINCT FROM q.a->>'status'
    """,
]

CHECKS_BY_SCHEMA = {"FinPayment": PAYMENT_CHECKS, "FinCheque": CHEQUE_CHECKS}


async def run_finance_checks(db: AsyncSession, tenant_id: uuid.UUID, job_id: uuid.UUID, schema_name: str) -> None:
    for statement in CHECKS_BY_SCHEMA.get(schema_name, []):
        await db.execute(text(statement), {"t": tenant_id, "j": job_id})
