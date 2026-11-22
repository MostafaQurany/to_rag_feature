"""Run background work in-process (FastAPI) or on a Celery worker, chosen by TASK_EXECUTOR."""

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import BackgroundTasks

from src.core.config import settings


def enqueue(
    background_tasks: BackgroundTasks, func: Callable[..., Awaitable[Any]], *args: Any
) -> None:
    """Schedule ``func(*args)``. Celery task names are ``tasks.<func.__name__>``."""
    if settings.task_executor == "celery":
        from src.workers.celery_app import celery_app

        celery_app.send_task(f"tasks.{func.__name__}", args=list(args))
    else:
        background_tasks.add_task(func, *args)
