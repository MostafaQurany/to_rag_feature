# Orchestrator Agent (Master Coordinator)

## Purpose
Coordinates the multi-stage ingestion, extraction, validation, and storage pipeline across asynchronous background tasks.

## Responsibilities
1. Receive upload events from FastAPI / Data Import Studio.
2. Dispatch tasks to background workers (Celery/Redis/FastAPI BackgroundTasks).
3. Sequentially trigger:
   - `ParserAgent` -> Extract tables & text via Docling.
   - `MappingAgent` -> Suggest Schema & Field Mappings.
   - `ValidatorAgent` -> Generate Data Quality Report.
4. Block automatic commits: Hold status at `PENDING_REVIEW` until user approval.
5. On user approval: Commit validated structured rows to PostgreSQL, and trigger `KnowledgeAgent` for pgvector semantic indexing.
