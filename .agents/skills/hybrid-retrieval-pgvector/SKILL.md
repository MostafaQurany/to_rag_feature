---
name: hybrid-retrieval-pgvector
description: Execute hybrid search (PostgreSQL pgvector cosine similarity + full-text search) with source provenance citations.
---

# Hybrid Retrieval (pgvector) Skill

## Purpose
Search company policies, contract clauses, and unstructured text using combined semantic meaning and exact keyword matches.

## Execution
1. Take natural language query and compute embedding via model (e.g. OpenAI or local sentence-transformer).
2. Run SQL query with `pgvector` `<=>` cosine distance operator and PostgreSQL `tsvector` full-text search:
   - Filter strictly by `tenant_id`.
   - Score chunks with Reciprocal Rank Fusion (RRF).
3. Retrieve top-K chunks with original document metadata (`file_name`, `page_number`, `section_title`).
4. Generate grounded summary with LLM (Temperature <= 0.1) and enforce inline citations `[file_name: page X]`.
