"""Customer record (360), contract positions and aging, computed in SQL from approved records only.

Every number here is arithmetic over current (approved) records of the finance pack, as of a chosen date:
- due to date      = installments with due_date <= as_of
- paid             = payments with payment_date <= as_of
- overdue          = max(due to date - paid, 0)
- outstanding      = whole schedule - paid
- days past due    = as_of - due date of the oldest installment not yet covered by payments, paying the
                     oldest installments first (FIFO by due date, then installment number)
A contract without a schedule has no due/overdue figures (null), never zeros invented for it.
"""

from __future__ import annotations

import datetime
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

AGING_BUCKETS = [("0-30", 0, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("90+", 91, None)]

_CURRENT = """
    SELECT e.attributes AS a, e.external_key AS k, e.provenance_summary AS prov, e.version AS version
    FROM entities e JOIN schema_definitions d ON d.id = e.schema_id
    WHERE e.tenant_id = :t AND e.is_current AND d.name = '{name}'
"""

_POSITIONS = f"""
WITH inst AS (
    SELECT a->>'contract_number' AS cn, CAST(a->>'due_date' AS date) AS due,
           CAST(a->>'amount_due' AS numeric) AS amt, CAST(NULLIF(a->>'installment_no', '') AS integer) AS no
    FROM ({_CURRENT.format(name='FinInstallment')}) x
), pay AS (
    SELECT a->>'contract_number' AS cn, sum(CAST(a->>'amount' AS numeric)) AS paid, max(CAST(a->>'payment_date' AS date)) AS last_paid
    FROM ({_CURRENT.format(name='FinPayment')}) x
    WHERE CAST(a->>'payment_date' AS date) <= :as_of
    GROUP BY 1
), cum AS (
    SELECT i.*, sum(amt) OVER (PARTITION BY cn ORDER BY due, no ROWS UNBOUNDED PRECEDING) AS cum_due
    FROM inst i
), per AS (
    SELECT c.cn, sum(c.amt) AS total_due, coalesce(sum(c.amt) FILTER (WHERE c.due <= :as_of), 0) AS due_to_date,
           count(*) AS installments,
           min(c.due) FILTER (WHERE c.due <= :as_of AND c.cum_due > coalesce(p.paid, 0)) AS oldest_unpaid
    FROM cum c LEFT JOIN pay p ON p.cn = c.cn
    GROUP BY c.cn
)
SELECT con.a AS contract, con.prov AS prov, per.total_due, per.due_to_date, per.installments, per.oldest_unpaid,
       coalesce(p.paid, 0) AS paid, p.last_paid
FROM ({_CURRENT.format(name='FinContract')}) con
LEFT JOIN per ON per.cn = con.a->>'contract_number'
LEFT JOIN pay p ON p.cn = con.a->>'contract_number'
WHERE (CAST(:cid AS text) IS NULL OR con.a->>'customer_id' = CAST(:cid AS text))
ORDER BY con.a->>'contract_number'
"""


def mask(value: Any, keep: int = 4) -> Any:
    if value is None:
        return None
    s = str(value)
    return "•" * max(len(s) - keep, 0) + s[-keep:]


def _position(row: Any, as_of: datetime.date) -> dict[str, Any]:
    contract = dict(row.contract)
    total_due: Decimal | None = row.total_due
    paid: Decimal = row.paid or Decimal(0)
    has_schedule = total_due is not None
    overdue = max(row.due_to_date - paid, Decimal(0)) if has_schedule else None
    dpd = (as_of - row.oldest_unpaid).days if has_schedule and row.oldest_unpaid else 0 if has_schedule else None
    return {
        "contract_number": contract.get("contract_number"),
        "customer_id": contract.get("customer_id"),
        "status": contract.get("status"),
        "principal": contract.get("principal"),
        "start_date": contract.get("start_date"),
        "end_date": contract.get("end_date"),
        "installments": row.installments,
        "scheduled_total": None if total_due is None else str(total_due),
        "due_to_date": None if not has_schedule else str(row.due_to_date),
        "paid": str(paid),
        "last_payment": row.last_paid.isoformat() if row.last_paid else None,
        "overdue": None if overdue is None else str(overdue),
        "outstanding": None if total_due is None else str(total_due - paid),
        "days_past_due": dpd,
        "source": (row.prov or {}).get("file_name") or (row.prov or {}).get("file_names"),
    }


async def contract_positions(
    db: AsyncSession, tenant_id: str, as_of: datetime.date, customer_id: str | None = None
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(text(_POSITIONS), {"t": uuid.UUID(tenant_id), "as_of": as_of, "cid": customer_id})
    ).all()
    return [_position(r, as_of) for r in rows]


def bucket_of(dpd: int | None) -> str | None:
    if not dpd or dpd <= 0:
        return None
    for name, low, high in AGING_BUCKETS:
        if dpd >= low and (high is None or dpd <= high):
            return name
    return None


async def aging(db: AsyncSession, tenant_id: str, as_of: datetime.date) -> dict[str, Any]:
    positions = await contract_positions(db, tenant_id, as_of)
    buckets: dict[str, dict[str, Decimal]] = {
        name: {"contracts": Decimal(0), "overdue": Decimal(0), "outstanding": Decimal(0)} for name, *_ in AGING_BUCKETS
    }
    outstanding_total = Decimal(0)
    at_risk_30 = Decimal(0)
    no_schedule = 0
    for p in positions:
        if p["outstanding"] is None:
            no_schedule += 1
            continue
        out = Decimal(p["outstanding"])
        outstanding_total += out
        b = bucket_of(p["days_past_due"])
        if b:
            buckets[b]["contracts"] += 1
            buckets[b]["overdue"] += Decimal(p["overdue"] or 0)
            buckets[b]["outstanding"] += out
            if (p["days_past_due"] or 0) > 30:
                at_risk_30 += out
    return {
        "as_of": as_of.isoformat(),
        "contracts": len(positions),
        "contracts_without_schedule": no_schedule,
        "outstanding_total": str(outstanding_total),
        "buckets": [
            {
                "bucket": k,
                "contracts": int(v["contracts"]),
                "overdue": str(v["overdue"]),
                "outstanding": str(v["outstanding"]),
            }
            for k, v in buckets.items()
        ],
        # portfolio at risk: outstanding of contracts more than 30 days late, over all outstanding
        "par30_percent": None if not outstanding_total else str(round(at_risk_30 * 100 / outstanding_total, 2)),
    }


async def customer_record(
    db: AsyncSession, tenant_id: str, customer_id: str, as_of: datetime.date, can_see_pii: bool
) -> dict[str, Any] | None:
    t = uuid.UUID(tenant_id)
    customer = (
        await db.execute(
            text(_CURRENT.format(name="FinCustomer") + " AND e.attributes->>'customer_id' = :cid"),
            {"t": t, "cid": customer_id},
        )
    ).first()
    if customer is None:
        return None
    person = dict(customer.a)
    if not can_see_pii:
        for f in ("national_id", "mobile"):
            person[f] = mask(person.get(f))
    positions = await contract_positions(db, tenant_id, as_of, customer_id)
    numbers = [p["contract_number"] for p in positions]
    cheques = (
        await db.execute(
            text(
                """
                SELECT e.external_key AS k, e.attributes->>'status' AS status,
                       CAST(e.attributes->>'amount' AS numeric) AS amount, e.is_current AS cur
                FROM entities e JOIN schema_definitions d ON d.id = e.schema_id
                WHERE e.tenant_id = :t AND d.name = 'FinCheque' AND e.attributes->>'contract_number' = ANY(:cns)
                """
            ),
            {"t": t, "cns": numbers},
        )
    ).all()
    ever_bounced = {c.k for c in cheques if c.status == "bounced"}
    current = [c for c in cheques if c.cur]
    guarantors = (
        await db.execute(
            text(_CURRENT.format(name="FinGuarantor") + " AND e.attributes->>'contract_number' = ANY(:cns)"),
            {"t": t, "cns": numbers},
        )
    ).all()
    guarantor_rows = []
    for g in guarantors:
        ga = dict(g.a)
        others: list[str] = []
        if ga.get("national_id"):
            others = [
                r[0]
                for r in (
                    await db.execute(
                        text(
                            "SELECT x.a->>'contract_number' FROM ("
                            + _CURRENT.format(name="FinGuarantor")
                            + ") x WHERE x.a->>'national_id' = :nid AND x.a->>'contract_number' <> ALL(:cns)"
                        ),
                        {"t": t, "nid": ga["national_id"], "cns": numbers},
                    )
                ).all()
            ]
        if not can_see_pii:
            ga["national_id"] = mask(ga.get("national_id"))
            ga["mobile"] = mask(ga.get("mobile"))
        guarantor_rows.append({**ga, "also_guarantees": sorted(set(others))})

    def total(key: str) -> str | None:
        vals = [Decimal(p[key]) for p in positions if p[key] is not None]
        return str(sum(vals, Decimal(0))) if vals else None

    return {
        "as_of": as_of.isoformat(),
        "customer": person,
        "contracts": positions,
        "totals": {
            "financed": str(sum((Decimal(str(p["principal"])) for p in positions if p["principal"]), Decimal(0))),
            "paid": total("paid"),
            "outstanding": total("outstanding"),
            "overdue": total("overdue"),
            "max_days_past_due": max((p["days_past_due"] or 0 for p in positions), default=0),
        },
        "cheques": {
            "on_file": len(current),
            "bounced_now": sum(1 for c in current if c.status == "bounced"),
            "bounced_amount_now": str(sum((c.amount or 0 for c in current if c.status == "bounced"), Decimal(0))),
            "ever_bounced": len(ever_bounced),
            "re_presented": sum(1 for c in current if c.status == "re_presented"),
        },
        "guarantors": guarantor_rows,
    }
