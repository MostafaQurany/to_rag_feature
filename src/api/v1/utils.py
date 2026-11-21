"""Shared helpers for API routers."""

import uuid

from fastapi import HTTPException, status


def parse_uuid(value: str, name: str = "id") -> uuid.UUID:
    """Parse a user-supplied UUID, returning HTTP 422 instead of a 500 on bad input."""
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{name} is not a valid UUID",
        ) from exc
