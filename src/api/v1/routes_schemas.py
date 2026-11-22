"""Dynamic Schema and Field Mapping Endpoints."""

import re
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.security import TokenData, get_current_user, require_roles
from src.schemas.mapping_engine import MappingSuggestionPayload, mapping_engine
from src.schemas.registry import schema_registry
from src.storage.models import SchemaDefinition, SchemaField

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
    is_key: bool = False
    validation_regex: str | None = None
    min_value: Decimal | None = None
    references_schema: str | None = None
    references_field: str | None = None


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
                    is_key=f.is_key,
                    validation_regex=f.validation_regex,
                    min_value=f.min_value,
                    references_schema=f.references_schema,
                    references_field=f.references_field,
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


VALID_DATA_TYPES = {"STRING", "NUMERIC", "INTEGER", "DATE", "BOOLEAN"}


class SchemaFieldInput(BaseModel):
    field_name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    data_type: str
    is_required: bool = False
    is_key: bool = False
    precision: int | None = Field(default=None, ge=1, le=38)
    scale: int | None = Field(default=None, ge=0, le=18)
    validation_regex: str | None = Field(default=None, max_length=255)
    min_value: Decimal | None = None
    references_schema: str | None = Field(default=None, max_length=100)
    references_field: str | None = Field(default=None, max_length=100)


class CreateSchemaRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    fields: list[SchemaFieldInput] = Field(min_length=1)


@router.post("", response_model=SchemaResponse, status_code=status.HTTP_201_CREATED)
async def create_schema(
    req: CreateSchemaRequest,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Define a new tenant schema (new version if the name already exists)."""
    names = [f.field_name for f in req.fields]
    if len(set(names)) != len(names):
        raise HTTPException(status_code=422, detail="Duplicate field names.")
    for f in req.fields:
        if f.data_type not in VALID_DATA_TYPES:
            raise HTTPException(
                status_code=422, detail=f"data_type must be one of {sorted(VALID_DATA_TYPES)}."
            )
        if f.scale is not None and f.precision is not None and f.scale > f.precision:
            raise HTTPException(status_code=422, detail=f"'{f.field_name}': scale exceeds precision.")
        if f.validation_regex:
            try:
                re.compile(f.validation_regex)
            except re.error as exc:
                raise HTTPException(
                    status_code=422, detail=f"'{f.field_name}': invalid regex ({exc})."
                ) from exc
        if (f.references_schema is None) != (f.references_field is None):
            raise HTTPException(
                status_code=422,
                detail=f"'{f.field_name}': references_schema and references_field go together.",
            )
        if f.is_key and not f.is_required:
            raise HTTPException(
                status_code=422, detail=f"Key field '{f.field_name}' must also be required."
            )

    tenant_uuid = uuid.UUID(current_user.tenant_id)
    latest = (
        await db.execute(
            select(func.max(SchemaDefinition.version)).where(
                SchemaDefinition.tenant_id == tenant_uuid, SchemaDefinition.name == req.name
            )
        )
    ).scalar_one_or_none()

    schema_def = SchemaDefinition(
        tenant_id=tenant_uuid,
        name=req.name,
        description=req.description,
        version=(latest or 0) + 1,
    )
    db.add(schema_def)
    await db.flush()
    for f in req.fields:
        db.add(SchemaField(schema_id=schema_def.id, **f.model_dump()))
    await db.commit()

    created = (
        await db.execute(
            select(SchemaDefinition)
            .options(selectinload(SchemaDefinition.fields))
            .where(SchemaDefinition.id == schema_def.id)
        )
    ).scalar_one()
    return SchemaResponse(
        id=str(created.id),
        name=created.name,
        description=created.description,
        version=created.version,
        fields=[
            SchemaFieldSummary(
                field_name=f.field_name,
                data_type=f.data_type,
                is_required=f.is_required,
                precision=f.precision,
                scale=f.scale,
                is_key=f.is_key,
                validation_regex=f.validation_regex,
                min_value=f.min_value,
                references_schema=f.references_schema,
                references_field=f.references_field,
            )
            for f in created.fields
        ],
    )
