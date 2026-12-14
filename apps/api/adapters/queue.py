"""ARQ/Redis job queue adapter for enqueuing background worker tasks."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from arq.connections import RedisSettings, create_pool
from redis.exceptions import RedisError

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import ServiceUnavailableError
from apps.api.core.logging import get_logger
from apps.api.schemas.documents import IngestDocumentPayload
from apps.api.schemas.workflows import RunWorkflowPayload

logger = get_logger(__name__)


@runtime_checkable
class QueueAdapter(Protocol):
    """Protocol for asynchronous background job enqueueing."""

    async def enqueue_ingest_document(self, payload: IngestDocumentPayload) -> str | None:
        """Enqueue a document ingestion job and return the backend job ID if created."""
        ...

    async def enqueue_run_workflow(self, payload: RunWorkflowPayload) -> str | None:
        """Enqueue a workflow execution job and return the backend job ID if created."""
        ...

    async def enqueue_resume_workflow(self, payload: RunWorkflowPayload) -> str | None:
        """Enqueue a workflow resume job and return the backend job ID if created."""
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

    async def enqueue_run_workflow(self, payload: RunWorkflowPayload) -> str | None:
        """Enqueue `run_workflow_job` in ARQ with deterministic job ID."""
        return await self._enqueue(
            function_name="run_workflow_job",
            payload_dict=payload.model_dump(mode="json"),
            job_id=f"workflow:{payload.run_id}",
            tenant_id=str(payload.tenant_id),
        )

    async def enqueue_resume_workflow(self, payload: RunWorkflowPayload) -> str | None:
        """Enqueue `resume_workflow_job` in ARQ with deterministic job ID."""
        return await self._enqueue(
            function_name="resume_workflow_job",
            payload_dict=payload.model_dump(mode="json"),
            job_id=f"workflow-resume:{payload.run_id}",
            tenant_id=str(payload.tenant_id),
        )

    async def _enqueue(
        self,
        *,
        function_name: str,
        payload_dict: dict[str, object],
        job_id: str,
        tenant_id: str,
    ) -> str | None:
        try:
            pool = await create_pool(RedisSettings.from_dsn(self._redis_url))
        except (RedisError, OSError) as exc:
            logger.error(
                "arq_pool_connect_failed",
                extra={
                    "event": "arq_pool_connect_failed",
                    "tenant_id": tenant_id,
                    "job_id": job_id,
                },
            )
            raise ServiceUnavailableError("Background job queue is unavailable.") from exc

        try:
            job = await pool.enqueue_job(
                function_name,
                payload_dict,
                _job_id=job_id,
            )
            return str(job.job_id) if job is not None else None
        except (RedisError, OSError) as exc:
            logger.error(
                "arq_enqueue_failed",
                extra={
                    "event": "arq_enqueue_failed",
                    "tenant_id": tenant_id,
                    "job_id": job_id,
                },
            )
            raise ServiceUnavailableError("Failed to enqueue background job.") from exc
        finally:
            await pool.aclose()


def get_queue_adapter(settings: Settings | None = None) -> QueueAdapter:
    """Instantiate the configured QueueAdapter from application Settings."""
    active_settings = settings or get_settings()
    return ArqQueueAdapter(active_settings.effective_redis_url)
