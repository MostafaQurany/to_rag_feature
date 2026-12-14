#!/bin/sh
set -eu

: "${APP_USER_PASSWORD:?APP_USER_PASSWORD is required}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"

export PGPASSWORD="$POSTGRES_PASSWORD"
if psql --username postgres --dbname rag_platform_db --tuples-only --no-align --command "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'app_user'" | grep -q '^1$'; then
    psql --username postgres --dbname rag_platform_db --set ON_ERROR_STOP=1 --variable "app_password=$APP_USER_PASSWORD" <<'SQL'
ALTER ROLE app_user WITH LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
SQL
else
    psql --username postgres --dbname rag_platform_db --set ON_ERROR_STOP=1 --variable "app_password=$APP_USER_PASSWORD" <<'SQL'
CREATE ROLE app_user WITH LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
SQL
fi

psql --username postgres --dbname rag_platform_db --set ON_ERROR_STOP=1 <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;

GRANT CONNECT ON DATABASE rag_platform_db TO app_user;
GRANT USAGE ON SCHEMA public TO app_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user;
SQL
