"""ARQ/Redis job queue adapter for enqueuing background worker tasks."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from arq.connections import RedisSettings, create_pool
from redis.exceptions import RedisError

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import ServiceUnavailableError
from apps.api.core.logging import get_logger
from apps.api.schemas.documents import IngestDocumentPayload

logger = get_logger(__name__)


@runtime_checkable
class QueueAdapter(Protocol):
    """Protocol for asynchronous background job enqueueing."""

    async def enqueue_ingest_document(self, payload: IngestDocumentPayload) -> str | None:
        """Enqueue a document ingestion job and return the backend job ID if created."""
        ...


class ArqQueueAdapter:
    """ARQ + Redis job queue adapter."""

    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url

    async def enqueue_ingest_document(self, payload: IngestDocumentPayload) -> str | None:
        """Enqueue `ingest_document_job` in ARQ with deterministic job deduplication ID."""
        try:
            pool = await create_pool(RedisSettings.from_dsn(self._redis_url))
        except (RedisError, OSError) as exc:
            logger.error(
                "arq_pool_connect_failed",
                extra={
                    "event": "arq_pool_connect_failed",
                    "tenant_id": str(payload.tenant_id),
                    "job_id": str(payload.job_id),
                },
            )
            raise ServiceUnavailableError("Background job queue is unavailable.") from exc

        try:
            job = await pool.enqueue_job(
                "ingest_document_job",
                payload.model_dump(mode="json"),
                _job_id=str(payload.job_id),
            )
            return str(job.job_id) if job is not None else None
        except (RedisError, OSError) as exc:
            logger.error(
                "arq_enqueue_failed",
                extra={
                    "event": "arq_enqueue_failed",
                    "tenant_id": str(payload.tenant_id),
                    "job_id": str(payload.job_id),
                },
            )
            raise ServiceUnavailableError("Failed to enqueue document ingestion job.") from exc
        finally:
            await pool.aclose()


def get_queue_adapter(settings: Settings | None = None) -> QueueAdapter:
    """Instantiate the configured QueueAdapter from application Settings."""
    active_settings = settings or get_settings()
    return ArqQueueAdapter(active_settings.effective_redis_url)
