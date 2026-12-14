"""Database schema initialization and RLS policy setup.

This module is the single source of truth for the schema. It runs as the schema
owner (``MIGRATION_DATABASE_URL``) and is idempotent. Run it with:

    python -m src.storage.init_db

The application itself connects as the non-superuser ``app_user`` role, for which
Row-Level Security is enforced.
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.engine import make_url

import src.storage.models  # noqa: F401
from src.core.config import settings
from src.core.database import Base, admin_engine

CURRENT_TENANT = "NULLIF(current_setting('app.current_tenant_id', true), '')::UUID"

# Tables carrying a tenant_id column.
TENANT_ID_TABLES = [
    "users",
    "import_jobs",
    "document_files",
    "schema_definitions",
    "staging_records",
    "entities",
    "entity_corrections",
    "document_chunks",
    "webhook_subscriptions",
    "webhook_deliveries",
    "mapping_memory",
]

# Tables where FORCE RLS applies even to the table owner. `tenants` and `users` are
# excluded so the owner-level pre-auth flow (register/login) keeps working.
FORCE_RLS_TABLES = [t for t in TENANT_ID_TABLES if t != "users"]

LEGACY_POLICIES = [
    ("entities", "tenant_isolation_entities"),
    ("staging_records", "tenant_isolation_staging"),
    ("document_chunks", "tenant_isolation_chunks"),
    ("import_jobs", "tenant_isolation_jobs"),
    ("document_files", "tenant_isolation_files"),
    ("schema_definitions", "tenant_isolation_schemas"),
]


async def init_database() -> None:
    """Create all tables, the app role, grants and Row-Level Security policies."""
    db_name = admin_engine.url.database
    async with admin_engine.begin() as conn:
        # 1. pgvector
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))

        # 2. Tables
        await conn.run_sync(Base.metadata.create_all)

        # 2b. Additive upgrades for databases created by earlier versions
        await conn.execute(text(
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS is_key BOOLEAN NOT NULL DEFAULT false;"
        ))
        await conn.execute(text("ALTER TABLE import_jobs ADD COLUMN IF NOT EXISTS config JSONB;"))
        for ddl in (
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS min_value NUMERIC(38,10);",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS references_schema VARCHAR(100);",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS references_field VARCHAR(100);",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS max_value NUMERIC(38,10);",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS allowed_values JSONB;",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS rule_sources JSONB;",
            "ALTER TABLE schema_fields ADD COLUMN IF NOT EXISTS semantic_type VARCHAR(40);",
            "ALTER TABLE staging_records ADD COLUMN IF NOT EXISTS business_key_hash VARCHAR(64);",
            "ALTER TABLE staging_records ADD COLUMN IF NOT EXISTS fingerprint_hash VARCHAR(32);",
            "ALTER TABLE entities ADD COLUMN IF NOT EXISTS import_job_id UUID;",
            "ALTER TABLE entities ADD COLUMN IF NOT EXISTS superseded_by_job_id UUID;",
            "ALTER TABLE entities ADD COLUMN IF NOT EXISTS retired_by_job_id UUID;",
        ):
            await conn.execute(text(ddl))
        for ddl in (
            "CREATE INDEX IF NOT EXISTS idx_staging_job_status_row "
            "ON staging_records (tenant_id, import_job_id, validation_status, row_index);",
            "CREATE INDEX IF NOT EXISTS idx_staging_job_row "
            "ON staging_records (tenant_id, import_job_id, row_index);",
            "CREATE INDEX IF NOT EXISTS idx_corrections_staging ON entity_corrections (staging_record_id);",
            "CREATE INDEX IF NOT EXISTS idx_corrections_entity ON entity_corrections (entity_id);",
            # superseded by the (tenant, job, status, row) index; one fewer index to maintain per inserted row
            "DROP INDEX IF EXISTS idx_staging_status;",
            "CREATE INDEX IF NOT EXISTS idx_staging_job_keyhash "
            "ON staging_records (tenant_id, import_job_id, business_key_hash);",
            "CREATE INDEX IF NOT EXISTS idx_entities_import_job ON entities (import_job_id) "
            "WHERE import_job_id IS NOT NULL;",
            "CREATE INDEX IF NOT EXISTS idx_entities_superseded_job ON entities (superseded_by_job_id) "
            "WHERE superseded_by_job_id IS NOT NULL;",
            "CREATE INDEX IF NOT EXISTS idx_entities_retired_job ON entities (retired_by_job_id) "
            "WHERE retired_by_job_id IS NOT NULL;",
            # identifier lookups over committed rows without embedding every row
            "DROP INDEX IF EXISTS idx_entities_fts;",
            "CREATE INDEX IF NOT EXISTS idx_entities_attrs ON entities USING GIN (attributes jsonb_path_ops);",
            "CREATE INDEX IF NOT EXISTS idx_chunks_entity ON document_chunks ((provenance->>'entity_id'));",
            # Retriever orders by cosine distance (`<=>`), so use the matching HNSW operator class.
            "CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw "
            "ON document_chunks USING hnsw (embedding vector_cosine_ops);",
            # entities committed before these columns existed keep their link through the provenance
            "UPDATE entities SET import_job_id = (provenance_summary->>'import_job_id')::uuid "
            "WHERE import_job_id IS NULL AND provenance_summary->>'import_job_id' IS NOT NULL;",
        ):
            await conn.execute(text(ddl))
        # Imports, commits and rollbacks insert and delete millions of rows at a time. With the default
        # thresholds (20% of the table) autovacuum falls far behind, the heap bloats and index lookups such
        # as a rollback's "rows of this job" turn into minutes of random reads (measured: 5+ min at 2.8M
        # deleted rows). Vacuum and analyze these tables after ~1-2% churn instead.
        for table in ("entities", "staging_records", "entity_corrections", "document_chunks"):
            await conn.execute(text(
                f"ALTER TABLE {table} SET (autovacuum_vacuum_scale_factor = 0.02, "
                "autovacuum_analyze_scale_factor = 0.01, autovacuum_vacuum_insert_scale_factor = 0.02, "
                "autovacuum_vacuum_cost_limit = 2000)"
            ))
        await conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_key_version "
            "ON entities (tenant_id, schema_id, external_key, version) "
            "WHERE external_key IS NOT NULL;"
        ))

        # 3. Non-superuser application role. Its password comes from DATABASE_URL so the role and the
        # runtime connection cannot drift apart (and production can use a real secret).
        app_url = make_url(settings.database_url)
        password = (app_url.password or "app_secure_password").replace("'", "''")
        exists = (
            await conn.execute(text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'app_user'"))
        ).scalar_one_or_none()
        verb = "ALTER" if exists else "CREATE"
        await conn.execute(text(
            f"{verb} ROLE app_user WITH LOGIN PASSWORD '{password}' "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;"
        ))
        await conn.execute(text(f'GRANT CONNECT ON DATABASE "{db_name}" TO app_user;'))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user;"))
        await conn.execute(text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;"
        ))
        await conn.execute(text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user;"
        ))

        # 4. Enable RLS
        for table in ["tenants", "schema_fields", *TENANT_ID_TABLES]:
            await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;"))
        for table in FORCE_RLS_TABLES + ["schema_fields"]:
            await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;"))

        # 5. Drop legacy RESTRICTIVE-only policies (they allowed no rows at all)
        for table, policy in LEGACY_POLICIES:
            await conn.execute(text(f"DROP POLICY IF EXISTS {policy} ON {table};"))

        # 6. PERMISSIVE tenant isolation policies
        for table in TENANT_ID_TABLES:
            await conn.execute(text(f"DROP POLICY IF EXISTS tenant_isolation ON {table};"))
            await conn.execute(text(f"""
                CREATE POLICY tenant_isolation ON {table}
                    USING (tenant_id = {CURRENT_TENANT})
                    WITH CHECK (tenant_id = {CURRENT_TENANT});
            """))

        await conn.execute(text("DROP POLICY IF EXISTS tenant_isolation ON tenants;"))
        await conn.execute(text(f"""
            CREATE POLICY tenant_isolation ON tenants
                USING (id = {CURRENT_TENANT})
                WITH CHECK (id = {CURRENT_TENANT});
        """))

        # schema_fields has no tenant_id: isolate through its parent schema definition
        await conn.execute(text("DROP POLICY IF EXISTS tenant_isolation ON schema_fields;"))
        await conn.execute(text(f"""
            CREATE POLICY tenant_isolation ON schema_fields
                USING (EXISTS (
                    SELECT 1 FROM schema_definitions d
                    WHERE d.id = schema_fields.schema_id AND d.tenant_id = {CURRENT_TENANT}))
                WITH CHECK (EXISTS (
                    SELECT 1 FROM schema_definitions d
                    WHERE d.id = schema_fields.schema_id AND d.tenant_id = {CURRENT_TENANT}));
        """))

    print("[SUCCESS] Tables, app_user role and RLS policies initialized.")


if __name__ == "__main__":
    asyncio.run(init_database())
