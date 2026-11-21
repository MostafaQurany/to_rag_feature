"""Database schema initialization and RLS policy setup."""

import asyncio

from sqlalchemy import text

import src.storage.models  # noqa: F401
from src.core.database import Base, engine


async def init_database() -> None:
    """Create all tables and enforce Row-Level Security policies."""
    async with engine.begin() as conn:
        # 1. Enable pgvector
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))

        # 2. Create tables
        await conn.run_sync(Base.metadata.create_all)

        # 3. Create isolated application role if it doesn't exist
        await conn.execute(text("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'app_user') THEN
                    CREATE ROLE app_user WITH LOGIN PASSWORD 'app_secure_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                END IF;
            END
            $$;
        """))

        # 4. Grant privileges to app_user (executed individually for asyncpg)
        await conn.execute(text("GRANT CONNECT ON DATABASE rag_platform_db TO app_user;"))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user;"))
        await conn.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;"))
        await conn.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user;"))

        # 5. Enable Row-Level Security on tenant-owned tables
        tables = [
            "tenants", "users", "import_jobs", "document_files",
            "schema_definitions", "schema_fields", "staging_records",
            "entities", "entity_corrections", "document_chunks"
        ]
        for t in tables:
            await conn.execute(text(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;"))

        # Force RLS for critical operational tables
        await conn.execute(text("ALTER TABLE entities FORCE ROW LEVEL SECURITY;"))
        await conn.execute(text("ALTER TABLE staging_records FORCE ROW LEVEL SECURITY;"))
        await conn.execute(text("ALTER TABLE document_chunks FORCE ROW LEVEL SECURITY;"))

        # 6. Apply RLS policies
        rls_policies = [
            ("entities", "tenant_isolation_entities"),
            ("staging_records", "tenant_isolation_staging"),
            ("document_chunks", "tenant_isolation_chunks"),
            ("import_jobs", "tenant_isolation_jobs"),
            ("document_files", "tenant_isolation_files"),
            ("schema_definitions", "tenant_isolation_schemas"),
        ]

        for table, policy in rls_policies:
            await conn.execute(text(f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = '{policy}' AND tablename = '{table}') THEN
                        CREATE POLICY {policy} ON {table}
                            AS RESTRICTIVE
                            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
                            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);
                    END IF;
                END
                $$;
            """))

    print("[SUCCESS] All tables, indexes, and RLS policies initialized successfully.")


if __name__ == "__main__":
    asyncio.run(init_database())
