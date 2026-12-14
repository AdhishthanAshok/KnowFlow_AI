"""ARQ worker entrypoint and WorkerSettings configuration."""

from __future__ import annotations

from typing import Any

from arq.connections import RedisSettings

from apps.api.adapters.embeddings import get_embedding_provider
from apps.api.adapters.storage import get_storage_adapter
from apps.api.core.config import get_settings
from apps.api.core.logging import configure_logging, get_logger
from apps.api.db.session import get_engine, get_session_factory
from apps.worker.jobs.ingest import RETRY_DELAYS_SECONDS, ingest_document_job
from apps.worker.jobs.workflow import resume_workflow_job, run_workflow_job

logger = get_logger(__name__)
_settings = get_settings()


async def on_startup(ctx: dict[str, Any]) -> None:
    """Initialize shared worker resources (logging, DB session factory, storage, embeddings)."""
    settings = get_settings()
    configure_logging(level=settings.LOG_LEVEL, service="worker")
    ctx["settings"] = settings
    ctx["session_factory"] = get_session_factory()
    ctx["storage"] = get_storage_adapter(settings)
    ctx["embedding_provider"] = get_embedding_provider(settings)
    ctx["max_tries"] = settings.ARQ_MAX_TRIES
    logger.info(
        "worker_startup",
        extra={
            "event": "worker_startup",
            "embedding_provider": settings.EMBEDDING_PROVIDER,
            "storage_backend": settings.STORAGE_BACKEND,
            "max_tries": settings.ARQ_MAX_TRIES,
            "job_timeout": settings.ARQ_JOB_TIMEOUT_SECONDS,
        },
    )


async def on_shutdown(ctx: dict[str, Any]) -> None:
    """Dispose shared async database engine on worker shutdown."""
    _ = ctx
    await get_engine().dispose()
    logger.info("worker_shutdown", extra={"event": "worker_shutdown"})


class WorkerSettings:
    """ARQ worker configuration driven by application BaseSettings."""

    functions = [ingest_document_job, run_workflow_job, resume_workflow_job]
    on_startup = on_startup
    on_shutdown = on_shutdown
    redis_settings = RedisSettings.from_dsn(_settings.effective_redis_url)
    max_tries = _settings.ARQ_MAX_TRIES
    job_timeout = _settings.ARQ_JOB_TIMEOUT_SECONDS
    retry_jobs = True
    retry_delays = RETRY_DELAYS_SECONDS
