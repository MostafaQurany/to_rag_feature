"""Background commit of a large import, plus what normally follows an approval.

A small import is committed inside the approval request. A large one is only validated there and
marked COMMITTING; this function (FastAPI background task or Celery worker) then writes it window by
window and sends the same follow-ups the request would have: the webhook event and, for small results
only, indexing of the rows for semantic search.
"""

import uuid

from src.core.config import settings
from src.core.database import tenant_context
from src.integrations.dispatcher import notify_event
from src.knowledge.indexing import index_committed_job
from src.storage.models import ImportJob
from src.validation.approval_workflow import execute_commit_job


async def run_commit_job(tenant_id: str, job_id: str) -> None:
    await execute_commit_job(tenant_id, job_id)
    async with tenant_context(tenant_id) as db:
        job = await db.get(ImportJob, uuid.UUID(job_id))
        commit = (job.config or {}).get("commit") if job is not None else None
        if job is None or job.status != "COMMITTED" or not commit:
            return  # interrupted: the job stays COMMITTING with a message, approving again resumes it
    await notify_event(
        tenant_id,
        "import_job.approved",
        {
            "job_id": job_id,
            "created": commit["created"],
            "updated": commit["updated"],
            "unchanged": commit["unchanged"],
            "retired": commit["retired"],
        },
        job_id,
    )
    written = commit["created"] + commit["updated"]
    if 0 < written <= settings.auto_index_max_rows:
        await index_committed_job(tenant_id, job_id)
