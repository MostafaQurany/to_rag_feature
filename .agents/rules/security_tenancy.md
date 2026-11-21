# Security & Multi-Tenancy Rules

1. **File Validation (OWASP)**:
   - Validate magic bytes (not just file extension).
   - Reject executables, scripts, or archives disguised as documents.
   - Enforce max file size limits (default: 50MB per file).
   - Store original files in isolated tenant object prefixes (`/tenants/{tenant_id}/raw/{file_id}/`).

2. **Prompt Injection Defense**:
   - Treat extracted document text as strictly untrusted payload data.
   - Wrap document excerpts in delimiters and enforce strict system prompt isolation.
   - Prevent model from executing instructions embedded inside company files.

3. **Data Isolation**:
   - Enforce Row-Level Security (RLS) or tenant-scoped schemas in PostgreSQL.
   - Embed `tenant_id` metadata in every pgvector row. Filter vector searches by `tenant_id == current_tenant`.
