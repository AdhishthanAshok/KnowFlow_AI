"""Integration tests for ARQ ingest_document_job worker and ChunkRepository."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from arq import Retry
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingResult, LocalEmbeddingProvider
from apps.api.adapters.storage import LocalFilesystemStorageAdapter, build_storage_key
from apps.api.core.config import Settings
from apps.api.core.exceptions import EmbeddingTimeoutError
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.chunk_repo import ChunkRepository
from apps.api.repositories.document_repo import DocumentRepository
from apps.api.schemas.documents import IngestDocumentPayload
from apps.worker.jobs.ingest import ingest_document_job
from apps.worker.main import WorkerSettings


class FailingTimeoutEmbeddingProvider:
    """Fake EmbeddingProvider that always raises EmbeddingTimeoutError."""

    @property
    def dimension(self) -> int:
        return 384

    @property
    def model_name(self) -> str:
        return "fake-timeout-model"

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        _ = texts
        raise EmbeddingTimeoutError("Simulated upstream embedding timeout.")

    async def embed_query(self, text: str) -> EmbeddingResult:
        _ = text
        raise EmbeddingTimeoutError("Simulated upstream embedding timeout.")


async def _seed_tenant_document_and_job(
    db_session: AsyncSession,
    storage: LocalFilesystemStorageAdapter,
    *,
    slug_prefix: str,
    filename: str,
    content_type: str,
    raw_bytes: bytes,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    """Create a Tenant, User, Membership, stored file, Document, and PENDING IngestionJob."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    document_id = uuid.uuid4()

    tenant = Tenant(
        id=tenant_id,
        name=f"Tenant {slug_prefix}",
        slug=f"{slug_prefix}-{tenant_id.hex[:8]}",
    )
    user = User(
        id=user_id,
        email=f"{slug_prefix}-{user_id.hex[:8]}@example.com",
        password_hash="not-used-in-worker-test",
        full_name="Worker Test User",
        is_active=True,
    )
    membership = Membership(
        tenant_id=tenant_id,
        user_id=user_id,
        role="admin",
    )
    db_session.add_all([tenant, user])
    await db_session.flush()
    db_session.add(membership)
    await db_session.flush()

    storage_key = build_storage_key(tenant_id, document_id, filename)
    await storage.put_bytes(tenant_id, storage_key, raw_bytes, content_type=content_type)

    doc_repo = DocumentRepository(db_session)
    await doc_repo.create_document(
        document_id=document_id,
        tenant_id=tenant_id,
        uploaded_by=user_id,
        title=filename,
        filename=filename,
        content_type=content_type,
        size_bytes=len(raw_bytes),
        file_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        storage_key=storage_key,
        status="PENDING",
    )
    job = await doc_repo.create_ingestion_job(
        tenant_id=tenant_id,
        document_id=document_id,
        idempotency_key=f"ingest:{tenant_id}:{document_id}",
        status="PENDING",
    )
    await db_session.commit()
    return tenant_id, document_id, job.id, storage_key


def _worker_ctx(
    db_session: AsyncSession,
    storage: LocalFilesystemStorageAdapter,
    *,
    embedding_provider: Any | None = None,
    job_try: int = 1,
    max_tries: int = 3,
) -> dict[str, Any]:
    return {
        "session": db_session,
        "storage": storage,
        "embedding_provider": embedding_provider or LocalEmbeddingProvider(dimension=384),
        "settings": Settings(APP_ENV="test", EMBEDDING_DIMENSION=384),
        "job_try": job_try,
        "max_tries": max_tries,
    }


async def test_ingest_document_job_happy_path_and_telemetry(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path)
    markdown_bytes = (
        b"# Security Policy\n\n"
        b"All customer audit logs must be retained for at least 90 days in encrypted storage. "
        b"Access to production systems requires multi-factor authentication and "
        b"quarterly reviews.\n\n"
        b"## Incident Response\n\n"
        b"Security incidents must be escalated to the on-call lead within 15 minutes."
    )
    tenant_id, document_id, job_id, storage_key = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="alpha",
        filename="security.md",
        content_type="text/markdown",
        raw_bytes=markdown_bytes,
    )

    payload = IngestDocumentPayload(
        tenant_id=tenant_id,
        document_id=document_id,
        job_id=job_id,
        storage_key=storage_key,
        idempotency_key=f"ingest:{tenant_id}:{document_id}",
    ).model_dump(mode="json")

    result = await ingest_document_job(_worker_ctx(db_session, storage), payload)
    assert result["status"] == "COMPLETED"
    assert result["chunk_count"] >= 1

    doc_repo = DocumentRepository(db_session)
    chunk_repo = ChunkRepository(db_session)

    doc = await doc_repo.get_by_id(tenant_id, document_id)
    job = await doc_repo.get_job_by_id(tenant_id, job_id)
    chunks = await chunk_repo.list_chunks_for_document(tenant_id, document_id)

    assert doc is not None
    assert doc.status == "COMPLETED"
    assert doc.chunk_count == len(chunks)
    assert len(chunks) >= 1

    assert job is not None
    assert job.status == "COMPLETED"
    assert job.attempt_count == 1
    assert job.error_code is None
    assert job.error_message is None
    assert job.tokens_used > 0
    assert job.latency_ms >= 0
    assert job.started_at is not None
    assert job.completed_at is not None

    first_chunk = chunks[0]
    assert first_chunk.tenant_id == tenant_id
    assert first_chunk.document_id == document_id
    assert first_chunk.chunk_index == 0
    assert len(first_chunk.embedding) == 384
    assert first_chunk.chunk_metadata.get("section") in {
        "Security Policy",
        "Incident Response",
    }


async def test_ingest_document_job_idempotent_rerun_no_duplicates(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path)
    raw_bytes = (
        b"# Employee Handbook\n\n"
        b"Remote work stipends cover ergonomic office equipment up to approved annual limits. "
        b"Receipts must be submitted within thirty days of purchase."
    )
    tenant_id, document_id, job_id, storage_key = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="idem",
        filename="handbook.md",
        content_type="text/markdown",
        raw_bytes=raw_bytes,
    )

    payload = IngestDocumentPayload(
        tenant_id=tenant_id,
        document_id=document_id,
        job_id=job_id,
        storage_key=storage_key,
        idempotency_key=f"ingest:{tenant_id}:{document_id}",
    ).model_dump(mode="json")

    ctx = _worker_ctx(db_session, storage)
    first_result = await ingest_document_job(ctx, payload)
    chunk_repo = ChunkRepository(db_session)
    count_after_first = await chunk_repo.count_chunks_for_document(tenant_id, document_id)

    second_result = await ingest_document_job(ctx, payload)
    count_after_second = await chunk_repo.count_chunks_for_document(tenant_id, document_id)

    assert first_result["status"] == "COMPLETED"
    assert second_result["status"] == "COMPLETED"
    assert count_after_first == count_after_second
    assert count_after_second == second_result["chunk_count"]

    doc_repo = DocumentRepository(db_session)
    job = await doc_repo.get_job_by_id(tenant_id, job_id)
    assert job is not None
    assert job.attempt_count == 2


async def test_ingest_document_job_parse_failure_marks_failed(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path)
    corrupt_pdf = b"%PDF-1.4\nnot-a-valid-pdf-stream-at-all"
    tenant_id, document_id, job_id, storage_key = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="corrupt",
        filename="broken.pdf",
        content_type="application/pdf",
        raw_bytes=corrupt_pdf,
    )

    payload = IngestDocumentPayload(
        tenant_id=tenant_id,
        document_id=document_id,
        job_id=job_id,
        storage_key=storage_key,
        idempotency_key=f"ingest:{tenant_id}:{document_id}",
    ).model_dump(mode="json")

    result = await ingest_document_job(_worker_ctx(db_session, storage), payload)
    assert result["status"] == "FAILED"
    assert result["error_code"] == "PARSE_ERROR"

    doc_repo = DocumentRepository(db_session)
    chunk_repo = ChunkRepository(db_session)
    doc = await doc_repo.get_by_id(tenant_id, document_id)
    job = await doc_repo.get_job_by_id(tenant_id, job_id)

    assert doc is not None
    assert doc.status == "FAILED"
    assert doc.chunk_count == 0
    assert job is not None
    assert job.status == "FAILED"
    assert job.error_code == "PARSE_ERROR"
    assert job.error_message is not None and len(job.error_message) > 0
    assert job.completed_at is not None
    assert await chunk_repo.count_chunks_for_document(tenant_id, document_id) == 0


async def test_ingest_document_job_transient_error_retries_then_fails(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path)
    raw_bytes = b"Valid text content that triggers a simulated embedding timeout."
    tenant_id, document_id, job_id, storage_key = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="retry",
        filename="notes.txt",
        content_type="text/plain",
        raw_bytes=raw_bytes,
    )
    payload = IngestDocumentPayload(
        tenant_id=tenant_id,
        document_id=document_id,
        job_id=job_id,
        storage_key=storage_key,
        idempotency_key=f"ingest:{tenant_id}:{document_id}",
    ).model_dump(mode="json")

    timeout_provider = FailingTimeoutEmbeddingProvider()

    with pytest.raises(Retry) as exc_info:
        await ingest_document_job(
            _worker_ctx(
                db_session,
                storage,
                embedding_provider=timeout_provider,
                job_try=1,
                max_tries=3,
            ),
            payload,
        )
    assert exc_info.value.defer_score is not None

    terminal_result = await ingest_document_job(
        _worker_ctx(
            db_session,
            storage,
            embedding_provider=timeout_provider,
            job_try=3,
            max_tries=3,
        ),
        payload,
    )
    assert terminal_result["status"] == "FAILED"
    assert terminal_result["error_code"] == "EMBEDDING_TIMEOUT"

    doc_repo = DocumentRepository(db_session)
    doc = await doc_repo.get_by_id(tenant_id, document_id)
    job = await doc_repo.get_job_by_id(tenant_id, job_id)
    assert doc is not None and doc.status == "FAILED"
    assert job is not None and job.status == "FAILED"
    assert job.error_code == "EMBEDDING_TIMEOUT"


async def test_ingest_document_job_cross_tenant_isolation(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path)
    tenant_a, doc_a, job_a, key_a = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="tenanta",
        filename="policy_a.txt",
        content_type="text/plain",
        raw_bytes=b"Confidential Tenant A policy document content.",
    )
    tenant_b, _, _, _ = await _seed_tenant_document_and_job(
        db_session,
        storage,
        slug_prefix="tenantb",
        filename="policy_b.txt",
        content_type="text/plain",
        raw_bytes=b"Confidential Tenant B policy document content.",
    )

    ctx = _worker_ctx(db_session, storage)

    # First ingest Tenant A's document legitimately.
    ok_payload = IngestDocumentPayload(
        tenant_id=tenant_a,
        document_id=doc_a,
        job_id=job_a,
        storage_key=key_a,
        idempotency_key=f"ingest:{tenant_a}:{doc_a}",
    ).model_dump(mode="json")
    ok_result = await ingest_document_job(ctx, ok_payload)
    assert ok_result["status"] == "COMPLETED"

    # Attempt to run an ingestion job claiming Tenant B owns Tenant A's document/job.
    cross_tenant_payload = IngestDocumentPayload(
        tenant_id=tenant_b,
        document_id=doc_a,
        job_id=job_a,
        storage_key=key_a,
        idempotency_key="forged-cross-tenant",
    ).model_dump(mode="json")
    forged_result = await ingest_document_job(ctx, cross_tenant_payload)
    assert forged_result["status"] == "FAILED"
    assert forged_result["error_code"] == "NOT_FOUND"

    # Verify Tenant A's document and chunks remain completely intact, and Tenant B sees 0 chunks.
    chunk_repo = ChunkRepository(db_session)
    assert await chunk_repo.count_chunks_for_document(tenant_a, doc_a) >= 1
    assert await chunk_repo.count_chunks_for_document(tenant_b, doc_a) == 0


def test_worker_settings_configuration() -> None:
    assert WorkerSettings.max_tries == 3
    assert WorkerSettings.job_timeout == 120
    assert WorkerSettings.retry_delays == (10, 30, 90)
    assert ingest_document_job in WorkerSettings.functions
