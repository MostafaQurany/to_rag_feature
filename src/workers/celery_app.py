"""Celery application: runs the import pipeline, indexing and webhooks outside the API process.

Start a worker (Windows needs the solo pool):

    TASK_EXECUTOR=celery celery -A src.workers.celery_app worker --pool=solo --loglevel=info -Q onboarding

and run the API with ``TASK_EXECUTOR=celery`` so it enqueues instead of using FastAPI
background tasks.
"""

import asyncio
import os

# Every task uses its own event loop (asyncio.run), so pooled connections must not be reused.
os.environ.setdefault("DB_NULL_POOL", "1")

from celery import Celery  # noqa: E402

from src.core.config import settings  # noqa: E402
from src.integrations.dispatcher import notify_event  # noqa: E402
from src.knowledge.indexing import index_committed_job, reindex_entities  # noqa: E402
from src.pipeline.import_pipeline import run_import_pipeline  # noqa: E402
from src.validation.commit_runner import run_commit_job  # noqa: E402

celery_app = Celery("onboarding", broker=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # a 1M-row import runs for a long time: bound it instead of letting a stuck job hold the worker forever
    task_time_limit=settings.task_time_limit_seconds,
    task_soft_time_limit=int(settings.task_time_limit_seconds * 0.95),
    worker_prefetch_multiplier=1,
    task_default_queue="onboarding",
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="tasks.run_import_pipeline")  # type: ignore[untyped-decorator]
def run_import_pipeline_task(tenant_id: str, job_id: str) -> None:
    asyncio.run(run_import_pipeline(tenant_id, job_id))


@celery_app.task(name="tasks.run_commit_job")  # type: ignore[untyped-decorator]
def run_commit_job_task(tenant_id: str, job_id: str) -> None:
    asyncio.run(run_commit_job(tenant_id, job_id))


@celery_app.task(name="tasks.index_committed_job")  # type: ignore[untyped-decorator]
def index_committed_job_task(tenant_id: str, job_id: str) -> int:
    return asyncio.run(index_committed_job(tenant_id, job_id))


@celery_app.task(name="tasks.reindex_entities")  # type: ignore[untyped-decorator]
def reindex_entities_task(tenant_id: str, entity_ids: list[str]) -> int:
    return asyncio.run(reindex_entities(tenant_id, entity_ids))


@celery_app.task(name="tasks.notify_event")  # type: ignore[untyped-decorator]
def notify_event_task(
    tenant_id: str, event_name: str, payload: dict[str, object], event_key: str
) -> int:
    return asyncio.run(notify_event(tenant_id, event_name, payload, event_key))
