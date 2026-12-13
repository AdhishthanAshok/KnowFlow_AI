"""Tenant-scoped SQLAlchemy repository for documents, ingestion jobs, and audit logs."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models.audit_log import AuditLog
from apps.api.models.document import Document
from apps.api.models.ingestion_job import IngestionJob


class DocumentRepository:
    """Data-access layer for tenant-scoped document and ingestion job operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_documents(
        self,
        tenant_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
        status: str | None = None,
    ) -> tuple[list[Document], int]:
        """List documents scoped strictly to tenant_id with pagination and optional status."""
        base_filter = [Document.tenant_id == tenant_id]
        if status is not None:
            base_filter.append(Document.status == status)

        count_stmt = select(func.count()).select_from(Document).where(*base_filter)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        items_stmt = (
            select(Document)
            .where(*base_filter)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(items_stmt)).scalars().all()
        return list(rows), total

    async def get_by_id(self, tenant_id: UUID, document_id: UUID) -> Document | None:
        """Fetch a single document strictly scoped by tenant_id and document_id."""
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_sha256(self, tenant_id: UUID, file_sha256: str) -> Document | None:
        """Fetch an existing document by (tenant_id, file_sha256) for idempotent upload."""
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            Document.file_sha256 == file_sha256,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_document(
        self,
        *,
        document_id: UUID,
        tenant_id: UUID,
        uploaded_by: UUID,
        title: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        file_sha256: str,
        storage_key: str,
        status: str = "PENDING",
    ) -> Document:
        """Insert and flush a new tenant-scoped Document record."""
        document = Document(
            id=document_id,
            tenant_id=tenant_id,
            uploaded_by=uploaded_by,
            title=title,
            filename=filename,
            content_type=content_type,
            size_bytes=size_bytes,
            file_sha256=file_sha256,
            storage_key=storage_key,
            status=status,
            chunk_count=0,
        )
        self._session.add(document)
        await self._session.flush()
        return document

    async def delete_document(self, tenant_id: UUID, document_id: UUID) -> Document | None:
        """Delete a document scoped strictly by tenant_id and document_id, returning it if found."""
        document = await self.get_by_id(tenant_id, document_id)
        if document is None:
            return None
        await self._session.delete(document)
        await self._session.flush()
        return document

    async def create_ingestion_job(
        self,
        *,
        tenant_id: UUID,
        document_id: UUID,
        idempotency_key: str,
        status: str = "PENDING",
    ) -> IngestionJob:
        """Insert and flush a new tenant-scoped IngestionJob record."""
        job = IngestionJob(
            tenant_id=tenant_id,
            document_id=document_id,
            idempotency_key=idempotency_key,
            status=status,
        )
        self._session.add(job)
        await self._session.flush()
        return job

    async def get_latest_job_for_document(
        self,
        tenant_id: UUID,
        document_id: UUID,
    ) -> IngestionJob | None:
        """Fetch the most recent ingestion job for a tenant-scoped document."""
        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.document_id == document_id,
            )
            .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
            .limit(1)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_job_by_id(self, tenant_id: UUID, job_id: UUID) -> IngestionJob | None:
        """Fetch an ingestion job strictly scoped by tenant_id and job_id."""
        stmt = select(IngestionJob).where(
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.id == job_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_job_processing(
        self,
        tenant_id: UUID,
        job_id: UUID,
        document_id: UUID,
    ) -> tuple[IngestionJob | None, Document | None]:
        """Transition a tenant-scoped ingestion job and document to PROCESSING."""
        job = await self.get_job_by_id(tenant_id, job_id)
        document = await self.get_by_id(tenant_id, document_id)
        if job is None or document is None or job.document_id != document.id:
            return None, None

        now = datetime.now(UTC)
        job.status = "PROCESSING"
        job.attempt_count += 1
        job.error_code = None
        job.error_message = None
        if job.started_at is None:
            job.started_at = now
        job.completed_at = None

        document.status = "PROCESSING"
        await self._session.flush()
        return job, document

    async def mark_job_completed(
        self,
        tenant_id: UUID,
        job_id: UUID,
        document_id: UUID,
        *,
        chunk_count: int,
        tokens_used: int,
        latency_ms: int,
        estimated_cost_usd: Decimal,
    ) -> None:
        """Transition a tenant-scoped ingestion job and document to COMPLETED with telemetry."""
        job = await self.get_job_by_id(tenant_id, job_id)
        document = await self.get_by_id(tenant_id, document_id)
        if job is None or document is None or job.document_id != document.id:
            return

        job.status = "COMPLETED"
        job.error_code = None
        job.error_message = None
        job.tokens_used = tokens_used
        job.latency_ms = latency_ms
        job.estimated_cost_usd = estimated_cost_usd
        job.completed_at = datetime.now(UTC)

        document.status = "COMPLETED"
        document.chunk_count = chunk_count
        await self._session.flush()

    async def mark_job_failed(
        self,
        tenant_id: UUID,
        job_id: UUID,
        document_id: UUID,
        *,
        error_code: str,
        error_message: str,
        latency_ms: int = 0,
        mark_terminal: bool = True,
    ) -> None:
        """Record failure details on a tenant-scoped ingestion job (and document if terminal)."""
        job = await self.get_job_by_id(tenant_id, job_id)
        document = await self.get_by_id(tenant_id, document_id)
        if job is None:
            return

        job.error_code = error_code[:64]
        job.error_message = error_message[:2000]
        job.latency_ms = latency_ms
        if mark_terminal:
            job.status = "FAILED"
            job.completed_at = datetime.now(UTC)
            if document is not None and job.document_id == document.id:
                document.status = "FAILED"
                document.chunk_count = 0
        await self._session.flush()

    async def record_audit_log(
        self,
        *,
        tenant_id: UUID,
        actor_user_id: UUID,
        action: str,
        resource_type: str,
        resource_id: UUID | None = None,
        event_metadata: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Append a tenant-scoped audit log entry."""
        entry = AuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            event_metadata=event_metadata or {},
        )
        self._session.add(entry)
        await self._session.flush()
        return entry
