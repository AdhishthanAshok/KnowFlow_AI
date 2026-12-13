"""ARQ background job for idempotent, tenant-scoped document ingestion."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from arq import Retry
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.api.adapters.embeddings import EmbeddingProvider, get_embedding_provider
from apps.api.adapters.storage import StorageAdapter, get_storage_adapter
from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import (
    AppError,
    EmbeddingDimensionMismatchError,
    EmbeddingTimeoutError,
    EmbeddingUpstreamError,
    EmbeddingValidationError,
    StorageError,
    StorageKeyError,
    StorageNotFoundError,
)
from apps.api.core.logging import clear_log_context, get_logger, redact_string, set_log_context
from apps.api.db.session import get_session_factory
from apps.api.repositories.chunk_repo import ChunkInsertData, ChunkRepository
from apps.api.repositories.document_repo import DocumentRepository
from apps.api.schemas.documents import IngestDocumentPayload
from apps.worker.ingestion.chunker import chunk_document
from apps.worker.ingestion.parser import ParseError, parse_document

logger = get_logger(__name__)

RETRY_DELAYS_SECONDS: tuple[int, ...] = (10, 30, 90)
_TRANSIENT_ERRORS = (EmbeddingTimeoutError, EmbeddingUpstreamError, StorageError)
_NON_RETRYABLE_STORAGE_ERRORS = (StorageKeyError, StorageNotFoundError)


def get_retry_delay_seconds(job_try: int) -> int:
    """Return bounded exponential retry delay (10s, 30s, 90s) for the given 1-based attempt."""
    idx = max(0, min(job_try - 1, len(RETRY_DELAYS_SECONDS) - 1))
    return RETRY_DELAYS_SECONDS[idx]


@asynccontextmanager
async def _resolve_session(ctx: dict[str, Any]) -> AsyncIterator[AsyncSession]:
    """Yield an injected AsyncSession (for tests) or open one from session_factory."""
    injected_session = ctx.get("session")
    if isinstance(injected_session, AsyncSession):
        yield injected_session
        return

    factory: async_sessionmaker[AsyncSession] = (
        ctx.get("session_factory") or get_session_factory()
    )
    async with factory() as session:
        yield session


def _resolve_settings(ctx: dict[str, Any]) -> Settings:
    settings = ctx.get("settings")
    if isinstance(settings, Settings):
        return settings
    return get_settings()


def _resolve_storage(ctx: dict[str, Any], settings: Settings) -> StorageAdapter:
    storage = ctx.get("storage")
    if isinstance(storage, StorageAdapter):
        return storage
    return get_storage_adapter(settings)


def _resolve_embedding_provider(ctx: dict[str, Any], settings: Settings) -> EmbeddingProvider:
    provider = ctx.get("embedding_provider")
    if isinstance(provider, EmbeddingProvider):
        return provider
    return get_embedding_provider(settings)


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, _NON_RETRYABLE_STORAGE_ERRORS):
        return False
    if isinstance(exc, (ParseError, EmbeddingValidationError, EmbeddingDimensionMismatchError)):
        return False
    return isinstance(exc, _TRANSIENT_ERRORS)


async def ingest_document_job(
    ctx: dict[str, Any],
    raw_payload: dict[str, Any],
) -> dict[str, Any]:
    """Parse, chunk, embed, and atomically persist chunks for a tenant-scoped document."""
    payload = IngestDocumentPayload.model_validate(raw_payload)
    settings = _resolve_settings(ctx)
    storage = _resolve_storage(ctx, settings)
    embedding_provider = _resolve_embedding_provider(ctx, settings)

    job_try = int(ctx.get("job_try", 1))
    max_tries = int(ctx.get("max_tries", settings.ARQ_MAX_TRIES))
    started = time.perf_counter()

    set_log_context(
        tenant_id=str(payload.tenant_id),
        job_id=str(payload.job_id),
    )

    try:
        async with _resolve_session(ctx) as session:
            doc_repo = DocumentRepository(session)
            chunk_repo = ChunkRepository(session)

            job, document = await doc_repo.mark_job_processing(
                payload.tenant_id,
                payload.job_id,
                payload.document_id,
            )
            if job is None or document is None:
                logger.warning(
                    "ingestion_job_or_document_not_found",
                    extra={
                        "event": "ingestion_job_or_document_not_found",
                        "tenant_id": str(payload.tenant_id),
                        "document_id": str(payload.document_id),
                        "job_id": str(payload.job_id),
                    },
                )
                return {
                    "status": "FAILED",
                    "error_code": "NOT_FOUND",
                    "document_id": str(payload.document_id),
                    "job_id": str(payload.job_id),
                }

            if document.storage_key != payload.storage_key:
                await doc_repo.mark_job_failed(
                    payload.tenant_id,
                    payload.job_id,
                    payload.document_id,
                    error_code="STORAGE_KEY_MISMATCH",
                    error_message="Job storage key does not match document record.",
                    mark_terminal=True,
                )
                await session.commit()
                return {
                    "status": "FAILED",
                    "error_code": "STORAGE_KEY_MISMATCH",
                    "document_id": str(payload.document_id),
                    "job_id": str(payload.job_id),
                }

            await session.commit()

            logger.info(
                "ingestion_job_started",
                extra={
                    "event": "ingestion_job_started",
                    "tenant_id": str(payload.tenant_id),
                    "document_id": str(payload.document_id),
                    "job_id": str(payload.job_id),
                    "attempt": job_try,
                },
            )

            try:
                raw_bytes = await storage.get_bytes(payload.tenant_id, payload.storage_key)
                parsed = await asyncio.to_thread(
                    parse_document,
                    raw_bytes,
                    filename=document.filename,
                    content_type=document.content_type,
                )
                chunks = await asyncio.to_thread(chunk_document, parsed)
                if not chunks:
                    raise ParseError("Document produced zero chunks after normalization.")

                embedding_result = await embedding_provider.embed_texts(
                    [chunk.content for chunk in chunks]
                )

                chunk_records = [
                    ChunkInsertData(
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        token_count=chunk.token_count,
                        metadata=chunk.metadata,
                        embedding=vector,
                    )
                    for chunk, vector in zip(chunks, embedding_result.vectors, strict=True)
                ]

                await chunk_repo.replace_chunks_for_document(
                    payload.tenant_id,
                    payload.document_id,
                    chunk_records,
                )

                total_latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                estimated_cost = Decimal(str(embedding_result.estimated_cost_usd))

                await doc_repo.mark_job_completed(
                    payload.tenant_id,
                    payload.job_id,
                    payload.document_id,
                    chunk_count=len(chunk_records),
                    tokens_used=embedding_result.tokens_used,
                    latency_ms=total_latency_ms,
                    estimated_cost_usd=estimated_cost,
                )
                await session.commit()

                logger.info(
                    "ingestion_job_completed",
                    extra={
                        "event": "ingestion_job_completed",
                        "tenant_id": str(payload.tenant_id),
                        "document_id": str(payload.document_id),
                        "job_id": str(payload.job_id),
                        "chunk_count": len(chunk_records),
                        "tokens_used": embedding_result.tokens_used,
                        "latency_ms": total_latency_ms,
                        "estimated_cost_usd": float(estimated_cost),
                    },
                )
                return {
                    "status": "COMPLETED",
                    "document_id": str(payload.document_id),
                    "job_id": str(payload.job_id),
                    "chunk_count": len(chunk_records),
                    "tokens_used": embedding_result.tokens_used,
                    "latency_ms": total_latency_ms,
                }
            except Exception as exc:
                await session.rollback()
                total_latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                error_code = exc.error_code if isinstance(exc, AppError) else "INGESTION_ERROR"
                error_message = redact_string(str(exc) or exc.__class__.__name__)
                should_retry = _is_retryable_error(exc) and job_try < max_tries

                await doc_repo.mark_job_failed(
                    payload.tenant_id,
                    payload.job_id,
                    payload.document_id,
                    error_code=error_code,
                    error_message=error_message,
                    latency_ms=total_latency_ms,
                    mark_terminal=not should_retry,
                )
                await session.commit()

                logger.error(
                    "ingestion_job_failed",
                    extra={
                        "event": "ingestion_job_failed",
                        "tenant_id": str(payload.tenant_id),
                        "document_id": str(payload.document_id),
                        "job_id": str(payload.job_id),
                        "error_code": error_code,
                        "attempt": job_try,
                        "will_retry": should_retry,
                        "latency_ms": total_latency_ms,
                    },
                )

                if should_retry:
                    raise Retry(defer=get_retry_delay_seconds(job_try)) from exc

                return {
                    "status": "FAILED",
                    "error_code": error_code,
                    "document_id": str(payload.document_id),
                    "job_id": str(payload.job_id),
                }
    finally:
        clear_log_context()
