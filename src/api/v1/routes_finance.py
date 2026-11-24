"""Finance pack read side: customer record (360) and portfolio aging, from approved records only."""

import datetime
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.finance.portfolio import aging, customer_record

router = APIRouter(prefix="/finance", tags=["Finance pack"])
audit = logging.getLogger("audit.finance")


def _as_of(value: datetime.date | None) -> datetime.date:
    return value or datetime.date.today()


@router.get("/customers/{customer_id}")
async def get_customer_record(
    customer_id: str,
    as_of: datetime.date | None = Query(default=None, description="Position date (default today)"),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Customer, contracts with paid / overdue / days past due, cheques and guarantors as of a date.

    National ID and mobile are shown in full to admins only; every view of a record is logged.
    """
    can_see_pii = current_user.role == "ADMIN"
    record = await customer_record(db, current_user.tenant_id, customer_id, _as_of(as_of), can_see_pii)
    audit.info(
        "customer record viewed tenant=%s user=%s customer=%s pii=%s",
        current_user.tenant_id, current_user.user_id, customer_id, can_see_pii,
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No approved customer with this ID.")
    return record


@router.get("/aging")
async def get_aging(
    as_of: datetime.date | None = Query(default=None),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Overdue contracts in 0-30 / 31-60 / 61-90 / 90+ day buckets and the portfolio at risk (PAR30)."""
    return await aging(db, current_user.tenant_id, _as_of(as_of))
