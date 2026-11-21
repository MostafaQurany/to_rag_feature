"""Dynamic Schema and Field Mapping Endpoints."""

import uuid
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user
from src.schemas.mapping_engine import MappingSuggestionPayload, mapping_engine
from src.schemas.registry import schema_registry
from src.storage.models import SchemaDefinition

router = APIRouter(prefix="/schemas", tags=["Schema & Mapping Studio"])


class SuggestMappingRequest(BaseModel):
    schema_id: str
    source_headers: list[str]


class SchemaFieldSummary(BaseModel):
    field_name: str
    data_type: str
    is_required: bool
    precision: int | None = None
    scale: int | None = None


class SchemaResponse(BaseModel):
    id: str
    name: str
    description: str | None
    version: int
    fields: list[SchemaFieldSummary]


@router.get("", response_model=list[SchemaResponse])
async def list_schemas(
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Retrieve all active schemas for the tenant (seeds default templates on first access)."""
    schemas = await schema_registry.get_tenant_schemas(current_user.tenant_id, db)
    if not schemas:
        # Seed defaults
        schemas = await schema_registry.seed_default_templates(current_user.tenant_id, db)
        schemas = await schema_registry.get_tenant_schemas(current_user.tenant_id, db)

    return [
        SchemaResponse(
            id=str(s.id),
            name=s.name,
            description=s.description,
            version=s.version,
            fields=[
                SchemaFieldSummary(
                    field_name=f.field_name,
                    data_type=f.data_type,
                    is_required=f.is_required,
                    precision=f.precision,
                    scale=f.scale,
                )
                for f in s.fields
            ],
        )
        for s in schemas
    ]


@router.post("/suggest-mapping", response_model=MappingSuggestionPayload)
async def suggest_field_mapping(
    req: SuggestMappingRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Analyze source headers against a target schema and return confidence-scored mappings."""
    tenant_uuid = uuid.UUID(current_user.tenant_id)
    schema_uuid = parse_uuid(req.schema_id, "schema_id")

    res = await db.execute(
        select(SchemaDefinition)
        .options(selectinload(SchemaDefinition.fields))
        .where(SchemaDefinition.id == schema_uuid, SchemaDefinition.tenant_id == tenant_uuid)
    )
    schema_def = res.scalar_one_or_none()
    if not schema_def:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema definition not found.")

    target_field_names = [f.field_name for f in schema_def.fields]

    suggestions = await mapping_engine.suggest_mappings(
        schema_id=str(schema_def.id),
        schema_name=schema_def.name,
        source_headers=req.source_headers,
        target_fields=target_field_names,
    )
    return suggestions
