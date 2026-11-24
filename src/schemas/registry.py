"""Dynamic Schema Registry: Manages tenant schemas and standard domain templates."""

import uuid
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.storage.models import SchemaDefinition, SchemaField


class SchemaFieldDTO(BaseModel):
    field_name: str
    data_type: str  # STRING, NUMERIC, INTEGER, DATE, BOOLEAN
    precision: int | None = None
    scale: int | None = None
    is_required: bool = False
    is_key: bool = False  # part of the business key used for matching/deduplication
    min_value: Decimal | None = None  # inclusive lower bound for INTEGER/NUMERIC
    max_value: Decimal | None = None  # inclusive upper bound for INTEGER/NUMERIC
    allowed_values: list[str] | None = None  # STRING: value must be one of these
    references_schema: str | None = None  # value must exist in this schema's entities...
    references_field: str | None = None  # ...under this attribute
    validation_regex: str | None = None
    semantic_type: str | None = None  # eg_national_id, eg_mobile, cheque_status ... (src/finance/normalize.py)


class SchemaDefinitionDTO(BaseModel):
    id: str | None = None
    name: str
    description: str | None = None
    version: int = 1
    fields: list[SchemaFieldDTO] = Field(default_factory=list)


# Standard default templates available for rapid tenant setup
DEFAULT_SCHEMA_TEMPLATES: list[SchemaDefinitionDTO] = [
    SchemaDefinitionDTO(
        name="Customer",
        description="Standard individual or corporate customer profile",
        fields=[
            SchemaFieldDTO(field_name="customer_id", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="full_name", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="phone", data_type="STRING", validation_regex=r"^\+?[0-9]{8,15}$"),
            SchemaFieldDTO(field_name="email", data_type="STRING"),
            SchemaFieldDTO(field_name="national_id", data_type="STRING"),
        ],
    ),
    SchemaDefinitionDTO(
        name="LoanContract",
        description="Credit facilities, contracts, and installment loans",
        fields=[
            SchemaFieldDTO(field_name="contract_number", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="customer_name", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="finance_amount", data_type="NUMERIC", precision=18, scale=4, is_required=True),
            SchemaFieldDTO(field_name="currency", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="duration_months", data_type="INTEGER"),
            SchemaFieldDTO(field_name="start_date", data_type="DATE"),
            SchemaFieldDTO(field_name="interest_rate", data_type="NUMERIC", precision=6, scale=4),
        ],
    ),
    SchemaDefinitionDTO(
        name="Invoice",
        description="Accounts receivable and payable invoices",
        fields=[
            SchemaFieldDTO(field_name="invoice_number", data_type="STRING", is_required=True, is_key=True),
            SchemaFieldDTO(field_name="client_name", data_type="STRING", is_required=True),
            SchemaFieldDTO(field_name="subtotal", data_type="NUMERIC", precision=18, scale=4, is_required=True),
            SchemaFieldDTO(field_name="tax_amount", data_type="NUMERIC", precision=18, scale=4),
            SchemaFieldDTO(field_name="total_amount", data_type="NUMERIC", precision=18, scale=4, is_required=True),
            SchemaFieldDTO(field_name="issue_date", data_type="DATE", is_required=True),
        ],
    ),
]


class SchemaRegistry:
    async def seed_default_templates(
        self, tenant_id: str, db: AsyncSession, templates: list[SchemaDefinitionDTO] | None = None
    ) -> list[SchemaDefinition]:
        """Seed pre-packaged templates (the defaults, or a pack such as finance) for a tenant.

        A schema the tenant already has under the same name is left untouched.
        """
        tenant_uuid = uuid.UUID(tenant_id)
        created_schemas = []

        for tpl in templates if templates is not None else DEFAULT_SCHEMA_TEMPLATES:
            # Check if schema exists for this tenant
            res = await db.execute(
                select(SchemaDefinition).where(
                    SchemaDefinition.tenant_id == tenant_uuid,
                    SchemaDefinition.name == tpl.name,
                )
            )
            existing = res.scalar_one_or_none()
            if existing:
                continue

            schema_def = SchemaDefinition(
                tenant_id=tenant_uuid,
                name=tpl.name,
                description=tpl.description,
                version=1,
            )
            db.add(schema_def)
            await db.flush()

            for f in tpl.fields:
                s_field = SchemaField(
                    schema_id=schema_def.id,
                    field_name=f.field_name,
                    data_type=f.data_type,
                    precision=f.precision,
                    scale=f.scale,
                    is_required=f.is_required,
                    is_key=f.is_key,
                    min_value=f.min_value,
                    references_schema=f.references_schema,
                    references_field=f.references_field,
                    validation_regex=f.validation_regex,
                    max_value=f.max_value,
                    allowed_values=f.allowed_values,
                    semantic_type=f.semantic_type,
                )
                db.add(s_field)

            created_schemas.append(schema_def)

        await db.commit()
        return created_schemas

    async def get_tenant_schemas(self, tenant_id: str, db: AsyncSession) -> list[SchemaDefinition]:
        """Fetch all dynamic schemas defined by a tenant."""
        tenant_uuid = uuid.UUID(tenant_id)
        res = await db.execute(
            select(SchemaDefinition)
            .options(selectinload(SchemaDefinition.fields))
            .where(SchemaDefinition.tenant_id == tenant_uuid, SchemaDefinition.is_active.is_(True))
            .order_by(SchemaDefinition.name.asc())
        )
        return list(res.scalars().all())


    async def get_field_dtos(self, schema_id: uuid.UUID, db: AsyncSession) -> list[SchemaFieldDTO]:
        """Load a schema's fields as DTOs for the deterministic validator (RLS-scoped)."""
        res = await db.execute(
            select(SchemaField)
            .where(SchemaField.schema_id == schema_id)
            .order_by(SchemaField.field_name.asc())
        )
        return [
            SchemaFieldDTO(
                field_name=f.field_name,
                data_type=f.data_type,
                precision=f.precision,
                scale=f.scale,
                is_required=f.is_required,
                is_key=f.is_key,
                min_value=f.min_value,
                max_value=f.max_value,
                allowed_values=f.allowed_values,
                references_schema=f.references_schema,
                references_field=f.references_field,
                validation_regex=f.validation_regex,
                semantic_type=f.semantic_type,
            )
            for f in res.scalars().all()
        ]


schema_registry = SchemaRegistry()
