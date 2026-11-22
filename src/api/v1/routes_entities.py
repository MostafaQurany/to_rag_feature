"""Data Explorer: browse, search and export approved entities; loan-system export."""

import csv
import io
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import String

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.integrations.loan_adapter import LoanAdapter
from src.storage.models import Entity, SchemaDefinition

router = APIRouter(prefix="/entities", tags=["Data Explorer & Export"])

MAX_EXPORT_ROWS = 50_000


class EntityOut(BaseModel):
    id: str
    schema_id: str
    schema_name: str
    external_key: str | None
    version: int
    is_current: bool
    attributes: dict[str, Any]
    provenance: dict[str, Any]


class EntityPage(BaseModel):
    total: int
    items: list[EntityOut]


def _filtered(
    tenant_id: str, schema_id: str | None, q: str | None, current_only: bool
) -> Any:
    stmt = select(Entity, SchemaDefinition.name).join(SchemaDefinition, SchemaDefinition.id == Entity.schema_id)
    stmt = stmt.where(Entity.tenant_id == uuid.UUID(tenant_id))
    if schema_id:
        stmt = stmt.where(Entity.schema_id == parse_uuid(schema_id, "schema_id"))
    if current_only:
        stmt = stmt.where(Entity.is_current.is_(True))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(cast(Entity.attributes, String).ilike(f"%{escaped}%", escape="\\"))
    return stmt


@router.get("", response_model=EntityPage)
async def list_entities(
    schema_id: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    current_only: bool = True,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    stmt = _filtered(current_user.tenant_id, schema_id, q, current_only)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        await db.execute(stmt.order_by(Entity.created_at.desc(), Entity.id).limit(limit).offset(offset))
    ).all()
    return EntityPage(
        total=int(total),
        items=[
            EntityOut(
                id=str(e.id),
                schema_id=str(e.schema_id),
                schema_name=name,
                external_key=e.external_key,
                version=e.version,
                is_current=e.is_current,
                attributes=e.attributes,
                provenance=e.provenance_summary,
            )
            for e, name in rows
        ],
    )


@router.get("/export.csv")
async def export_entities_csv(
    schema_id: str,
    q: str | None = Query(default=None, max_length=200),
    current_only: bool = True,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """CSV of one schema's entities (a schema is required so the columns are well defined)."""
    stmt = _filtered(current_user.tenant_id, schema_id, q, current_only)
    rows = (await db.execute(stmt.order_by(Entity.created_at.asc()).limit(MAX_EXPORT_ROWS))).all()

    columns: list[str] = []
    for entity, _ in rows:
        for key in entity.attributes:
            if key not in columns:
                columns.append(key)

    def _safe(value: Any) -> str:
        text = "" if value is None else str(value)
        # Neutralise spreadsheet formula injection
        return "'" + text if text[:1] in ("=", "+", "-", "@") and not _is_number(text) else text

    def _is_number(text: str) -> bool:
        try:
            float(text)
            return True
        except ValueError:
            return False

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["external_key", "version", *columns])
    for entity, _ in rows:
        writer.writerow(
            [_safe(entity.external_key), entity.version, *[_safe(entity.attributes.get(c)) for c in columns]]
        )
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue().encode("utf-8-sig")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="entities.csv"'},
    )


class LoanExportItem(BaseModel):
    entity_id: str
    contract: dict[str, Any] | None
    error: str | None


@router.get("/loan-contracts", response_model=list[LoanExportItem])
async def export_loan_contracts(
    job_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Entities committed by one job, shaped for the Loan Management System adapter."""
    rows = (
        await db.execute(
            select(Entity).where(
                Entity.tenant_id == uuid.UUID(current_user.tenant_id),
                Entity.provenance_summary["import_job_id"].astext == str(parse_uuid(job_id, "job_id")),
            )
        )
    ).scalars().all()
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No entities for this job.")

    out: list[LoanExportItem] = []
    for e in rows:
        try:
            contract = LoanAdapter.transform_entity_to_loan_contract(
                str(e.id), current_user.tenant_id, e.attributes, e.provenance_summary
            )
            out.append(LoanExportItem(entity_id=str(e.id), contract=contract.model_dump(mode="json"), error=None))
        except ValueError as exc:
            out.append(LoanExportItem(entity_id=str(e.id), contract=None, error=str(exc)))
    return out
