"""SQLAlchemy ORM models for Multi-Tenant Data Onboarding & Knowledge Platform."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    users: Mapped[list["User"]] = relationship("User", back_populates="tenant", cascade="all, delete-orphan")
    import_jobs: Mapped[list["ImportJob"]] = relationship("ImportJob", back_populates="tenant")
    schemas: Mapped[list["SchemaDefinition"]] = relationship("SchemaDefinition", back_populates="tenant")


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(50), default="OPERATOR")  # ADMIN, REVIEWER, OPERATOR, AUDITOR
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    tenant: Mapped["Tenant"] = relationship("Tenant", back_populates="users")

    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_tenant_user_email"),
        Index("idx_users_tenant", "tenant_id"),
    )


class ImportJob(Base):
    __tablename__ = "import_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    import_mode: Mapped[str] = mapped_column(String(50), default="DELTA")  # FULL_SNAPSHOT or DELTA
    status: Mapped[str] = mapped_column(String(50), default="QUEUED")  # QUEUED, PARSING, MAPPING, VALIDATING, STAGING, APPROVED, COMMITTED, FAILED
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Confirmed import configuration: {schema_id, sheet_name, mapping, quality}
    config: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)

    tenant: Mapped["Tenant"] = relationship("Tenant", back_populates="import_jobs")
    files: Mapped[list["DocumentFile"]] = relationship("DocumentFile", back_populates="import_job", cascade="all, delete-orphan")
    staging_records: Mapped[list["StagingRecord"]] = relationship("StagingRecord", back_populates="import_job")

    __table_args__ = (
        Index("idx_jobs_tenant_status", "tenant_id", "status"),
    )


class DocumentFile(Base):
    __tablename__ = "document_files"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    import_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="CASCADE"), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    quarantine_status: Mapped[str] = mapped_column(String(50), default="CLEAN")  # QUARANTINED, CLEAN, INFECTED
    detected_type: Mapped[str | None] = mapped_column(String(100), nullable=True)  # SPREADSHEET, CONTRACT, POLICY
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    import_job: Mapped["ImportJob"] = relationship("ImportJob", back_populates="files")
    chunks: Mapped[list["DocumentChunk"]] = relationship("DocumentChunk", back_populates="file", cascade="all, delete-orphan")

    __table_args__ = (
        Index("idx_doc_files_tenant", "tenant_id"),
        Index("idx_doc_files_job", "import_job_id"),
    )


class SchemaDefinition(Base):
    __tablename__ = "schema_definitions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)  # e.g., 'Customer', 'LoanContract', 'Invoice'
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    tenant: Mapped["Tenant"] = relationship("Tenant", back_populates="schemas")
    fields: Mapped[list["SchemaField"]] = relationship("SchemaField", back_populates="schema_def", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("tenant_id", "name", "version", name="uq_tenant_schema_version"),
        Index("idx_schema_tenant", "tenant_id"),
    )


class SchemaField(Base):
    __tablename__ = "schema_fields"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    schema_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("schema_definitions.id", ondelete="CASCADE"), nullable=False)
    field_name: Mapped[str] = mapped_column(String(100), nullable=False)
    data_type: Mapped[str] = mapped_column(String(50), nullable=False)  # STRING, NUMERIC, INTEGER, DATE, BOOLEAN
    precision: Mapped[int | None] = mapped_column(Integer, nullable=True)  # e.g., 18 for monetary
    scale: Mapped[int | None] = mapped_column(Integer, nullable=True)  # e.g., 4 for currency
    is_required: Mapped[bool] = mapped_column(Boolean, default=False)
    is_key: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    min_value: Mapped[Decimal | None] = mapped_column(Numeric(38, 10), nullable=True)
    max_value: Mapped[Decimal | None] = mapped_column(Numeric(38, 10), nullable=True)
    allowed_values: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)  # STRING fields: closed list
    rule_sources: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)  # rule -> document + quote
    # what the value is, beyond its storage type (eg_national_id, eg_mobile, cheque_status ...): picks the
    # deterministic normaliser and check in src/finance/normalize.py
    semantic_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    references_schema: Mapped[str | None] = mapped_column(String(100), nullable=True)  # schema name
    references_field: Mapped[str | None] = mapped_column(String(100), nullable=True)  # its attribute
    validation_regex: Mapped[str | None] = mapped_column(String(255), nullable=True)

    schema_def: Mapped["SchemaDefinition"] = relationship("SchemaDefinition", back_populates="fields")


class StagingRecord(Base):
    __tablename__ = "staging_records"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    import_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="CASCADE"), nullable=False)
    schema_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("schema_definitions.id"), nullable=False)
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    normalized_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    provenance_pointer: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # {file_id, sheet, row, col, page, bbox}
    validation_status: Mapped[str] = mapped_column(String(50), default="VALID")  # VALID, WARNING, CRITICAL_ERROR
    validation_errors: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    # hashes written while streaming so duplicates are found by one SQL pass, not by Python dicts that grow
    business_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fingerprint_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    import_job: Mapped["ImportJob"] = relationship("ImportJob", back_populates="staging_records")

    __table_args__ = (
        Index("idx_staging_tenant_job", "tenant_id", "import_job_id"),
        # filtered, keyset-paginated review lists and per-status counts stay index-only at millions of rows
        Index("idx_staging_job_status_row", "tenant_id", "import_job_id", "validation_status", "row_index"),
        Index("idx_staging_job_row", "tenant_id", "import_job_id", "row_index"),
        # commit and full-snapshot matching look staged rows up by business key
        Index("idx_staging_job_keyhash", "tenant_id", "import_job_id", "business_key_hash"),
    )


class Entity(Base):
    __tablename__ = "entities"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("schema_definitions.id"), nullable=False)
    external_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    raw_source_values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    provenance_summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    # which import created this version / made an older one non-current / retired it (set-based rollback)
    import_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    superseded_by_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    retired_by_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("idx_entities_tenant_schema", "tenant_id", "schema_id"),
        Index("idx_entities_ext_key", "tenant_id", "external_key"),
        Index(
            "uq_entity_key_version",
            "tenant_id",
            "schema_id",
            "external_key",
            "version",
            unique=True,
            postgresql_where=text("external_key IS NOT NULL"),
        ),
    )


class EntityCorrection(Base):
    __tablename__ = "entity_corrections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"), nullable=True)
    staging_record_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("staging_records.id"), nullable=True)
    field_name: Mapped[str] = mapped_column(String(100), nullable=False)
    original_extracted_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrected_value: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    __table_args__ = (
        Index("idx_corrections_tenant", "tenant_id"),
        Index("idx_corrections_staging", "staging_record_id"),
        # the foreign key entities.id <- entity_id is checked per deleted entity: without this a rollback is O(n*m)
        Index("idx_corrections_entity", "entity_id"),
    )


class DocumentChunk(Base):
    __tablename__ = "document_chunks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("document_files.id", ondelete="CASCADE"), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # {file_name, page_no, bbox, section}

    # Model Segregation
    embedding_provider: Mapped[str] = mapped_column(String(50), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    embedding_version: Mapped[str] = mapped_column(String(20), default="1.0")
    embedding_dimension: Mapped[int] = mapped_column(Integer, default=1024)

    embedding = mapped_column(Vector(1024), nullable=True)
    is_published: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    file: Mapped["DocumentFile"] = relationship("DocumentFile", back_populates="chunks")

    __table_args__ = (
        Index("idx_chunks_tenant_pub", "tenant_id", "is_published"),
    )


class WebhookSubscription(Base):
    __tablename__ = "webhook_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)  # HMAC signing key
    events: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    __table_args__ = (Index("idx_webhook_sub_tenant", "tenant_id"),)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("webhook_subscriptions.id", ondelete="CASCADE"), nullable=False
    )
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # DELIVERED, FAILED
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("subscription_id", "event_id", name="uq_delivery_event"),
        Index("idx_webhook_delivery_tenant", "tenant_id"),
    )


class MappingMemory(Base):
    """A column mapping a person confirmed, kept per set of headers so the same file maps itself next time."""

    __tablename__ = "mapping_memory"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schema_definitions.id", ondelete="CASCADE"), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)  # hash of the normalised header set
    headers: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    mapping: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)  # source header -> field
    uses: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "schema_id", "fingerprint", name="uq_mapping_memory"),
        Index("idx_mapping_memory_tenant", "tenant_id"),
    )
