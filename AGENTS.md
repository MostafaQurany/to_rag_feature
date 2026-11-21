# AGENTS WORKFLOW & PLATFORM GUIDELINES

## Project Nature
Independent Multi-tenant Data Onboarding & Knowledge Engine. Converts unstructured files (PDF, XLSX, DOCX) into verified structured PostgreSQL rows and searchable pgvector embeddings.

## Core Rules For All Agents
1. **Multi-Tenancy Guard**: Every operation, storage path, query, and vector collection MUST include `tenant_id`. No cross-tenant access.
2. **Zero-Hallucination Policy**:
   - Never invent missing values (e.g. interest rates, dates, balances).
   - If missing, mark as `null` with flag `requires_manual_review: true`.
3. **Human Approval Enforcement**: Extracted data remains in `staging_records` until an authorized user submits explicit approval.
4. **Deterministic Validation Over AI**: Mathematical sums, dates, regex patterns, and mandatory fields must be validated with deterministic code, not LLM guesses.
5. **Traceability**: Every extracted field must preserve its provenance pointer: `file_id`, `page_number`, `bounding_box` / `cell_coordinate`.
