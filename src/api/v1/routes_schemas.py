"""Dynamic Schema and Field Mapping Endpoints."""

import re
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_serializer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.v1.utils import parse_uuid
from src.core.database import get_db_session
from src.core.llm_provider import get_llm_provider
from src.core.security import TokenData, get_current_user, require_roles
from src.finance.normalize import SEMANTIC_TYPES
from src.finance.pack import FINANCE_SCHEMAS
from src.knowledge.hybrid_retriever import retriever
from src.schemas.inference import infer_type_report, slug_field_name
from src.schemas.mapping_engine import (
    ColumnMappingCandidate,
    MappingSuggestionPayload,
    mapping_engine,
)
from src.schemas.mapping_memory import recall as recall_mapping
from src.schemas.policy_rules import PolicyChunk, PolicyField, extract_policy_rules
from src.schemas.references import detect_references
from src.schemas.registry import schema_registry
from src.schemas.rules import FieldRuleState, suggest_rules
from src.storage.models import Entity, SchemaDefinition, SchemaField

router = APIRouter(prefix="/schemas", tags=["Schema & Mapping Studio"])

FROM_FILE_DESCRIPTION = "Created from an imported file"


class SuggestMappingRequest(BaseModel):
    schema_id: str
    source_headers: list[str]
    sample_rows: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class SuggestSchemaRequest(BaseModel):
    source_headers: list[str] = Field(min_length=1)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class SchemaMatch(BaseModel):
    schema_id: str
    schema_name: str
    matched_fields: int
    required_missing: list[str]
    score: float
    reason: str | None = None  # why it ranks where it does (e.g. remembered from an earlier import)


def _samples(headers: list[str], rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for h in headers:
        vals = [str(r[h])[:40] for r in rows if r.get(h) not in (None, "")]
        out[h] = vals[:3]
    return out


class SchemaFieldSummary(BaseModel):
    field_name: str
    data_type: str
    is_required: bool
    precision: int | None = None
    scale: int | None = None
    is_key: bool = False
    validation_regex: str | None = None
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    allowed_values: list[str] | None = None
    rule_sources: dict[str, Any] | None = None
    references_schema: str | None = None
    references_field: str | None = None
    semantic_type: str | None = None

    @field_serializer("min_value", "max_value")
    def _plain_decimal(self, value: Decimal | None) -> str | None:
        # the column is NUMERIC(38,10): print 0 as "0", not "0E-10"
        return None if value is None else format(value.normalize(), "f")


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
                    max_value=f.max_value,
                    allowed_values=f.allowed_values,
                    rule_sources=f.rule_sources, semantic_type=f.semantic_type,
                    references_schema=f.references_schema,
                    references_field=f.references_field,
                )
                for f in s.fields
            ],
        )
        for s in schemas
    ]


class PackInstallResponse(BaseModel):
    created: list[str]
    already_present: list[str]


@router.post("/packs/finance", response_model=PackInstallResponse)
async def install_finance_pack(
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Add the finance company schemas (customer, contract, guarantor, schedule, payment, cheque).

    Schemas the company already has under the same names are kept as they are.
    """
    created = await schema_registry.seed_default_templates(current_user.tenant_id, db, FINANCE_SCHEMAS)
    names = {s.name for s in created}
    return PackInstallResponse(
        created=[s.name for s in FINANCE_SCHEMAS if s.name in names],
        already_present=[s.name for s in FINANCE_SCHEMAS if s.name not in names],
    )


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
    samples = _samples(req.source_headers, req.sample_rows)

    # A file with these columns was mapped and confirmed before: reuse that mapping.
    recalled = await recall_mapping(
        db, current_user.tenant_id, req.source_headers, schema_def.id, {schema_def.id: set(target_field_names)}
    )
    memory = recalled[0] if recalled else None
    if memory is not None and memory.exact and set(memory.mapping) == set(req.source_headers):
        mappings = [
            ColumnMappingCandidate(
                source_column=h,
                target_field=memory.mapping[h],
                confidence=1.0,
                reasoning="Same as your last confirmed import of a file with these columns."
                if memory.mapping[h]
                else "Left out in your last confirmed import of a file with these columns.",
            )
            for h in req.source_headers
        ]
        return MappingSuggestionPayload(
            schema_id=str(schema_def.id),
            schema_name=schema_def.name,
            mappings=mappings,
            overall_confidence=1.0,
            requires_user_disambiguation=False,
        )

    suggestions = await mapping_engine.suggest_mappings(
        schema_id=str(schema_def.id),
        schema_name=schema_def.name,
        source_headers=req.source_headers,
        target_fields=target_field_names,
        field_info={
            f.field_name: f"{f.data_type}{', required' if f.is_required else ''}" for f in schema_def.fields
        },
        samples=samples,
    )
    # A column whose values all exist as a key of another schema is a foreign key, not a name field.
    detected = await detect_references(db, current_user.tenant_id, schema_def, samples)
    for cand in suggestions.mappings:
        ref = detected.get(cand.source_column)
        if ref is None:
            continue
        existing = next(
            (
                f.field_name
                for f in schema_def.fields
                if f.references_schema == ref.schema_name and f.references_field == ref.field_name
            ),
            None,
        )
        cand.target_field = existing
        cand.confidence = 0.95
        cand.is_ambiguous = False
        cand.ambiguity_options = []
        cand.references_schema, cand.references_field = ref.schema_name, ref.field_name
        cand.reasoning = f"All sampled values exist in {ref.schema_name}.{ref.field_name}."
    if memory is not None:
        # most columns were seen before: the remembered choice wins for those, new columns keep the suggestion
        taken = {t for t in memory.mapping.values() if t}
        for cand in suggestions.mappings:
            if cand.source_column in memory.mapping:
                cand.target_field = memory.mapping[cand.source_column]
                cand.confidence = 1.0
                cand.is_ambiguous = False
                cand.ambiguity_options = []
                cand.reasoning = "Same as your last confirmed import of a similar file."
            elif cand.target_field in taken:
                cand.target_field = None  # that field already holds a remembered column
                cand.confidence = 0.0
                cand.reasoning = "New column since your last import of a similar file."
        suggestions.requires_user_disambiguation = any(c.is_ambiguous for c in suggestions.mappings)
    return suggestions


@router.post("/suggest-schema", response_model=list[SchemaMatch])
async def suggest_schema(
    req: SuggestSchemaRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Rank this tenant's schemas by how well they fit the file's headers (deterministic, best first)."""
    res = await db.execute(
        select(SchemaDefinition)
        .options(selectinload(SchemaDefinition.fields))
        .where(SchemaDefinition.tenant_id == uuid.UUID(current_user.tenant_id))
    )
    ranked: list[SchemaMatch] = []
    all_schemas = list(res.scalars().all())
    remembered = {
        r.schema_id: r
        for r in await recall_mapping(
            db,
            current_user.tenant_id,
            req.source_headers,
            valid_fields={s.id: {f.field_name for f in s.fields} for s in all_schemas},
        )
    }
    for schema_def in all_schemas:
        memory = remembered.get(schema_def.id)
        if memory is not None:
            # a file with (nearly) these columns was imported into this schema before: it comes first
            ranked.append(
                SchemaMatch(
                    schema_id=str(schema_def.id),
                    schema_name=schema_def.name,
                    matched_fields=sum(1 for t in memory.mapping.values() if t),
                    required_missing=[],
                    score=round(2 + memory.overlap, 3),
                    reason="same columns as an earlier import" if memory.exact else
                    f"{round(memory.overlap * 100)}% of the columns match an earlier import",
                )
            )
            continue
        names = [f.field_name for f in schema_def.fields]
        hits = {
            c.target_field
            for c in mapping_engine.match_columns_heuristic(req.source_headers, names)
            if c.target_field
        }
        required = [f.field_name for f in schema_def.fields if f.is_required]
        missing = [r for r in required if r not in hits]
        coverage = len(hits) / max(len(req.source_headers), 1)
        req_ratio = (len(required) - len(missing)) / len(required) if required else 1.0
        if schema_def.description == FROM_FILE_DESCRIPTION and coverage < 0.8:
            # a schema built from some earlier sheet only competes when this file is essentially that sheet
            continue
        ranked.append(
            SchemaMatch(
                schema_id=str(schema_def.id),
                schema_name=schema_def.name,
                matched_fields=len(hits),
                required_missing=missing,
                score=round(coverage + 0.5 * req_ratio, 3),
            )
        )
    return sorted(ranked, key=lambda m: m.score, reverse=True)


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
    max_value: Decimal | None = None
    allowed_values: list[str] | None = Field(default=None, max_length=200)
    references_schema: str | None = Field(default=None, max_length=100)
    references_field: str | None = Field(default=None, max_length=100)
    semantic_type: str | None = Field(default=None, max_length=40)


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
        if f.semantic_type is not None and f.semantic_type not in SEMANTIC_TYPES:
            raise HTTPException(
                status_code=422, detail=f"'{f.field_name}': semantic_type must be one of {list(SEMANTIC_TYPES)}."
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
                max_value=f.max_value,
                allowed_values=f.allowed_values,
                rule_sources=f.rule_sources, semantic_type=f.semantic_type,
                references_schema=f.references_schema,
                references_field=f.references_field,
            )
            for f in created.fields
        ],
    )


class NewColumn(BaseModel):
    source_column: str = Field(min_length=1, max_length=255)
    sample_values: list[str] = Field(default_factory=list, max_length=300)  # spread over the whole table
    references_schema: str | None = Field(default=None, max_length=100)
    references_field: str | None = Field(default=None, max_length=100)


class ExtendSchemaRequest(BaseModel):
    columns: list[NewColumn] = Field(min_length=1, max_length=200)


class CreatedField(BaseModel):
    source_column: str
    field_name: str
    data_type: str
    note: str | None = None  # how the type was decided when the sample was not clean


class SchemaFromFileRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    columns: list[NewColumn] = Field(min_length=1, max_length=200)


def _fields_for(
    columns: list[NewColumn], taken: set[str], positions: list[int] | None = None
) -> list[tuple[NewColumn, SchemaFieldInput, str | None]]:
    out: list[tuple[NewColumn, SchemaFieldInput, str | None]] = []
    for i, col in enumerate(columns):
        position = positions[i] if positions else i + 1  # column number in the file (for unnamed columns)
        name = slug_field_name(col.source_column, taken, position)
        taken.add(name)
        dtype, precision, scale, note = infer_type_report(col.sample_values)
        new_field = SchemaFieldInput(field_name=name, data_type=dtype, precision=precision, scale=scale)
        suggestion = suggest_rules(
            FieldRuleState(field_name=name, data_type=dtype, precision=precision),
            {},
        )
        if suggestion:
            for key in ("min_value", "precision", "scale"):
                if key in suggestion.changes:
                    setattr(new_field, key, Decimal(str(suggestion.changes[key])) if key == "min_value" else suggestion.changes[key])
        if col.references_schema and col.references_field:
            new_field.references_schema = col.references_schema
            new_field.references_field = col.references_field
            new_field.data_type = "STRING"  # keys are compared as text
            new_field.precision = new_field.scale = None
            note = None
        out.append((col, new_field, note))
    return out


@router.post("/{schema_id}/extend", response_model=list[CreatedField], status_code=status.HTTP_201_CREATED)
async def extend_schema(
    schema_id: str,
    req: ExtendSchemaRequest,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Append optional fields for spreadsheet columns the schema lacks (names and types inferred).

    Fields are added to the same schema (never required, never keys), so existing records and their
    versions stay linked; older records simply have no value for the new fields.
    """
    schema_def = (
        await db.execute(
            select(SchemaDefinition)
            .options(selectinload(SchemaDefinition.fields))
            .where(
                SchemaDefinition.id == parse_uuid(schema_id, "schema_id"),
                SchemaDefinition.tenant_id == uuid.UUID(current_user.tenant_id),
            )
        )
    ).scalar_one_or_none()
    if not schema_def:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema definition not found.")
    taken = {f.field_name for f in schema_def.fields}
    wanted_refs = {(c.references_schema, c.references_field) for c in req.columns if c.references_schema}
    if wanted_refs:
        known = {(s.name, f.field_name) for s in await _tenant_schemas(db, current_user.tenant_id) for f in s.fields}
        for ref in wanted_refs:
            if ref not in known:
                raise HTTPException(status_code=422, detail=f"Reference {ref[0]}.{ref[1]} does not exist.")
    created: list[CreatedField] = []
    # A column whose name already is a field of this schema is that field: creating "amount_2" next to
    # "amount" would split one column's values across two fields (and make sums over "amount" empty).
    existing = {f.field_name: f for f in schema_def.fields}
    claimed: set[str] = set()
    to_create: list[NewColumn] = []
    create_positions: list[int] = []
    for position, col in enumerate(req.columns, start=1):
        base = slug_field_name(col.source_column, set(), position)
        if base in existing and base not in claimed and not col.references_schema:
            claimed.add(base)
            created.append(
                CreatedField(source_column=col.source_column, field_name=base, data_type=existing[base].data_type)
            )
        else:
            to_create.append(col)
            create_positions.append(position)
    for col, field, note in _fields_for(to_create, taken, create_positions):
        db.add(SchemaField(schema_id=schema_def.id, **field.model_dump()))
        created.append(
            CreatedField(
                source_column=col.source_column, field_name=field.field_name, data_type=field.data_type, note=note
            )
        )
    await db.commit()
    return created


@router.post("/from-file", response_model=SchemaResponse, status_code=status.HTTP_201_CREATED)
async def schema_from_file(
    req: SchemaFromFileRequest,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Create a schema from a spreadsheet's columns (no key, nothing required) when none fits."""
    fields = [f for _, f, _ in _fields_for(req.columns, set())]
    wanted = {f.field_name for f in fields}
    for existing in await _tenant_schemas(db, current_user.tenant_id):
        if (
            existing.name == req.name
            and existing.description == FROM_FILE_DESCRIPTION
            and {f.field_name for f in existing.fields} == wanted
        ):
            # the same file imported again: reuse the schema instead of stacking another version of it
            return SchemaResponse(
                id=str(existing.id),
                name=existing.name,
                description=existing.description,
                version=existing.version,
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
                        max_value=f.max_value,
                        allowed_values=f.allowed_values,
                        rule_sources=f.rule_sources, semantic_type=f.semantic_type,
                        references_schema=f.references_schema,
                        references_field=f.references_field,
                    )
                    for f in existing.fields
                ],
            )
    return await create_schema(
        CreateSchemaRequest(name=req.name, description=FROM_FILE_DESCRIPTION, fields=fields),
        current_user,
        db,
    )


class SuggestRulesRequest(BaseModel):
    field_names: list[str] = Field(min_length=1, max_length=200)


class RuleSuggestionOut(BaseModel):
    field_name: str
    changes: dict[str, Any]
    reasons: list[str]


class RuleChange(BaseModel):
    field_name: str
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    allowed_values: list[str] | None = Field(default=None, max_length=200)
    # document the rule came from (kept with the field): {rule: {file_name, page_no, quote}}
    sources: dict[str, Any] | None = None
    precision: int | None = Field(default=None, ge=1, le=38)
    scale: int | None = Field(default=None, ge=0, le=18)
    references_schema: str | None = Field(default=None, max_length=100)
    references_field: str | None = Field(default=None, max_length=100)


class ApplyRulesRequest(BaseModel):
    rules: list[RuleChange] = Field(min_length=1, max_length=200)


async def _tenant_schemas(db: AsyncSession, tenant_id: str) -> list[SchemaDefinition]:
    res = await db.execute(
        select(SchemaDefinition)
        .options(selectinload(SchemaDefinition.fields))
        .where(SchemaDefinition.tenant_id == uuid.UUID(tenant_id))
    )
    return list(res.scalars().all())


async def _schemas_with_data(db: AsyncSession, tenant_id: str) -> set[uuid.UUID]:
    """Schemas of the tenant that have at least one current (approved, not retired) record."""
    has_rows = (
        select(Entity.id)
        .where(Entity.schema_id == SchemaDefinition.id, Entity.is_current.is_(True))
        .limit(1)
        .exists()
    )
    res = await db.execute(
        select(SchemaDefinition.id).where(SchemaDefinition.tenant_id == uuid.UUID(tenant_id), has_rows)
    )
    return set(res.scalars().all())


@router.post("/{schema_id}/suggest-rules", response_model=list[RuleSuggestionOut])
async def suggest_field_rules(
    schema_id: str,
    req: SuggestRulesRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Validation rules the named fields are missing (non-negative, money scale, reference), by field name and type."""
    schemas = await _tenant_schemas(db, current_user.tenant_id)
    target = next((s for s in schemas if str(s.id) == schema_id), None)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema definition not found.")
    # A reference to a schema with no records would block every row ("No Customer with customer_id ...").
    # Propose it only once the referenced schema holds approved data.
    with_data = await _schemas_with_data(db, current_user.tenant_id)
    other_keys = {
        f.field_name: (s.name, f.field_name)
        for s in schemas
        if s.id != target.id and s.id in with_data
        for f in s.fields
        if f.is_key
    }
    wanted = set(req.field_names)
    out: list[RuleSuggestionOut] = []
    for f in target.fields:
        if f.field_name not in wanted:
            continue
        suggestion = suggest_rules(
            FieldRuleState(
                field_name=f.field_name,
                data_type=f.data_type,
                is_key=f.is_key,
                min_value=None if f.min_value is None else str(f.min_value),
                precision=f.precision,
                scale=f.scale,
                references_schema=f.references_schema,
            ),
            other_keys,
        )
        if suggestion:
            out.append(
                RuleSuggestionOut(field_name=f.field_name, changes=suggestion.changes, reasons=suggestion.reasons)
            )
    return out


@router.post("/{schema_id}/apply-rules")
async def apply_field_rules(
    schema_id: str,
    req: ApplyRulesRequest,
    current_user: TokenData = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Set the accepted rules on existing fields. Only the rules sent are changed; nothing is removed."""
    schemas = await _tenant_schemas(db, current_user.tenant_id)
    target = next((s for s in schemas if str(s.id) == schema_id), None)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema definition not found.")
    fields = {f.field_name: f for f in target.fields}
    by_name = {s.name: s for s in schemas}
    applied = 0
    for rule in req.rules:
        field = fields.get(rule.field_name)
        if field is None:
            raise HTTPException(status_code=422, detail=f"Unknown field '{rule.field_name}'.")
        if (rule.references_schema is None) != (rule.references_field is None):
            raise HTTPException(status_code=422, detail=f"'{rule.field_name}': references go together.")
        if rule.references_schema is not None:
            ref = by_name.get(rule.references_schema)
            if ref is None or rule.references_field not in {f.field_name for f in ref.fields}:
                raise HTTPException(
                    status_code=422,
                    detail=f"'{rule.field_name}': {rule.references_schema}.{rule.references_field} does not exist.",
                )
            field.references_schema, field.references_field = rule.references_schema, rule.references_field
        if rule.min_value is not None:
            if field.data_type not in {"NUMERIC", "INTEGER"}:
                raise HTTPException(status_code=422, detail=f"'{rule.field_name}': min_value needs a number field.")
            field.min_value = rule.min_value
        if rule.max_value is not None:
            if field.data_type not in {"NUMERIC", "INTEGER"}:
                raise HTTPException(status_code=422, detail=f"'{rule.field_name}': max_value needs a number field.")
            field.max_value = rule.max_value
        if field.min_value is not None and field.max_value is not None and field.min_value > field.max_value:
            raise HTTPException(status_code=422, detail=f"'{rule.field_name}': min_value is above max_value.")
        if rule.allowed_values is not None:
            if field.data_type != "STRING":
                raise HTTPException(status_code=422, detail=f"'{rule.field_name}': allowed_values need a text field.")
            field.allowed_values = [v.strip() for v in rule.allowed_values if v.strip()] or None
        if rule.sources:
            field.rule_sources = {**(field.rule_sources or {}), **rule.sources}
        if rule.scale is not None or rule.precision is not None:
            if field.data_type != "NUMERIC":
                raise HTTPException(status_code=422, detail=f"'{rule.field_name}': precision/scale need a NUMERIC field.")
            precision = rule.precision or field.precision or 18
            scale = rule.scale if rule.scale is not None else field.scale
            if scale is not None and scale > precision:
                raise HTTPException(status_code=422, detail=f"'{rule.field_name}': scale exceeds precision.")
            field.precision, field.scale = precision, scale
        applied += 1
    await db.commit()
    return {"applied": applied}


class PolicyRuleOut(BaseModel):
    field_name: str
    rule: str
    value: str | list[str]
    file_name: str
    page_no: int | None
    quote: str


@router.post("/{schema_id}/suggest-policy-rules", response_model=list[PolicyRuleOut])
async def suggest_policy_rules(
    schema_id: str,
    req: SuggestRulesRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Limits the company's published documents state for these fields (verified quotes, reviewer decides)."""
    target = next(
        (s for s in await _tenant_schemas(db, current_user.tenant_id) if str(s.id) == schema_id), None
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schema definition not found.")
    wanted = set(req.field_names)
    fields = [
        PolicyField(
            name=f.field_name,
            data_type=f.data_type,
            min_value=None if f.min_value is None else str(f.min_value),
            max_value=None if f.max_value is None else str(f.max_value),
            allowed_values=f.allowed_values,
        )
        for f in target.fields
        if f.field_name in wanted
    ]
    chunks: list[PolicyChunk] = []
    seen: set[str] = set()
    for f in fields:
        words = f.name.replace("_", " ")
        try:
            found = await retriever.search(
                query=f"{words} maximum minimum limit allowed",
                tenant_id=current_user.tenant_id,
                db=db,
                top_k=3,
                only_published=True,
            )
        except Exception:  # search backend down: no document-based rules
            return []
        for c in found:
            if c.chunk_id not in seen and len(chunks) < 10:
                seen.add(c.chunk_id)
                chunks.append(
                    PolicyChunk(
                        file_name=str(c.provenance.get("file_name", "document")),
                        page_no=c.provenance.get("page_no"),
                        text=c.content,
                    )
                )
    rules = await extract_policy_rules(get_llm_provider(), fields, chunks)
    return [PolicyRuleOut(**r.__dict__) for r in rules]
