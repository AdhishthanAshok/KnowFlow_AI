"""Business logic service for tenant-scoped document upload, listing, detail, and delete."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.queue import QueueAdapter
from apps.api.adapters.storage import StorageAdapter, build_storage_key
from apps.api.core.exceptions import (
    BadRequestError,
    NotFoundError,
    PayloadTooLargeError,
    StorageError,
)
from apps.api.core.logging import get_logger, set_log_context
from apps.api.dependencies.auth import AuthContext
from apps.api.repositories.document_repo import DocumentRepository
from apps.api.schemas.documents import (
    DocumentDetailResponse,
    DocumentListItem,
    DocumentListResponse,
    DocumentStatus,
    DocumentUploadResponse,
    IngestDocumentPayload,
    IngestionJobResponse,
)

logger = get_logger(__name__)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB

ALLOWED_MIME_BY_EXTENSION: dict[str, frozenset[str]] = {
    ".pdf": frozenset({"application/pdf"}),
    ".docx": frozenset(
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    ),
    ".md": frozenset({"text/markdown", "text/x-markdown", "text/plain"}),
    ".txt": frozenset({"text/plain"}),
}


def _sanitize_filename(raw_filename: str | None) -> str:
    """Extract a safe basename and validate length/characters."""
    if not raw_filename:
        raise BadRequestError("Document filename is required.")
    if "\x00" in raw_filename:
        raise BadRequestError("Filename contains invalid null bytes.")
    cleaned = Path(raw_filename.replace("\\", "/")).name.strip()
    if not cleaned or cleaned in {".", ".."}:
        raise BadRequestError("Invalid document filename.")
    if len(cleaned) > 255:
        raise BadRequestError("Filename exceeds maximum length of 255 characters.")
    return cleaned


def _normalize_mime_type(raw_content_type: str | None) -> str:
    """Strip parameters (e.g. charset) and lowercase the MIME type."""
    if not raw_content_type:
        return ""
    return raw_content_type.split(";", 1)[0].strip().lower()


class DocumentService:
    """Coordinates validation, storage, DB persistence, and ARQ job enqueueing."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        repo: DocumentRepository,
        storage: StorageAdapter,
        queue: QueueAdapter,
    ) -> None:
        self._session = session
        self._repo = repo
        self._storage = storage
        self._queue = queue

    async def upload_document(
        self,
        ctx: AuthContext,
        *,
        filename: str | None,
        content_type: str | None,
        file_bytes: bytes,
        title: str | None = None,
    ) -> DocumentUploadResponse:
        """Validate, store, persist, and enqueue an uploaded document idempotently."""
        safe_filename = _sanitize_filename(filename)
        ext = Path(safe_filename).suffix.lower()
        allowed_mimes = ALLOWED_MIME_BY_EXTENSION.get(ext)
        if allowed_mimes is None:
            raise BadRequestError(
                f"Unsupported file extension '{ext or '<none>'}'. "
                "Allowed extensions: .pdf, .docx, .md, .txt."
            )

        normalized_mime = _normalize_mime_type(content_type)
        if normalized_mime not in allowed_mimes:
            raise BadRequestError(
                f"Unsupported MIME type '{normalized_mime or 'unknown'}' for '{ext}' file."
            )

        size_bytes = len(file_bytes)
        if size_bytes == 0:
            raise BadRequestError("Uploaded file is empty.")
        if size_bytes > MAX_UPLOAD_BYTES:
            raise PayloadTooLargeError("Uploaded file exceeds the 25 MB maximum size limit.")

        resolved_title = (title or "").strip() or safe_filename
        if len(resolved_title) > 255:
            resolved_title = resolved_title[:255]

        file_sha256 = hashlib.sha256(file_bytes).hexdigest()

        existing = await self._repo.get_by_sha256(ctx.tenant_id, file_sha256)
        if existing is not None:
            latest_job = await self._repo.get_latest_job_for_document(ctx.tenant_id, existing.id)
            if latest_job is not None:
                set_log_context(job_id=str(latest_job.id))
                logger.info(
                    "document_upload_idempotent_hit",
                    extra={
                        "event": "document_upload_idempotent_hit",
                        "tenant_id": str(ctx.tenant_id),
                        "user_id": str(ctx.user_id),
                        "document_id": str(existing.id),
                        "job_id": str(latest_job.id),
                    },
                )
                return DocumentUploadResponse(
                    document_id=existing.id,
                    job_id=latest_job.id,
                    status=cast(DocumentStatus, existing.status),
                    duplicate=True,
                )

        document_id = uuid.uuid4()
        storage_key = build_storage_key(ctx.tenant_id, document_id, safe_filename)
        idempotency_key = f"sha256:{ctx.tenant_id}:{file_sha256}"

        await self._storage.put_bytes(
            ctx.tenant_id,
            storage_key,
            file_bytes,
            content_type=normalized_mime,
        )

        try:
            doc = await self._repo.create_document(
                document_id=document_id,
                tenant_id=ctx.tenant_id,
                uploaded_by=ctx.user_id,
                title=resolved_title,
                filename=safe_filename,
                content_type=normalized_mime,
                size_bytes=size_bytes,
                file_sha256=file_sha256,
                storage_key=storage_key,
                status="PENDING",
            )
            job = await self._repo.create_ingestion_job(
                tenant_id=ctx.tenant_id,
                document_id=doc.id,
                idempotency_key=idempotency_key,
                status="PENDING",
            )
            await self._repo.record_audit_log(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="document_uploaded",
                resource_type="document",
                resource_id=doc.id,
                event_metadata={
                    "filename": safe_filename,
                    "size_bytes": size_bytes,
                    "content_type": normalized_mime,
                    "job_id": str(job.id),
                },
            )
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            await self._cleanup_storage_best_effort(ctx.tenant_id, storage_key)
            concurrent_doc = await self._repo.get_by_sha256(ctx.tenant_id, file_sha256)
            if concurrent_doc is not None:
                concurrent_job = await self._repo.get_latest_job_for_document(
                    ctx.tenant_id, concurrent_doc.id
                )
                if concurrent_job is not None:
                    return DocumentUploadResponse(
                        document_id=concurrent_doc.id,
                        job_id=concurrent_job.id,
                        status=cast(DocumentStatus, concurrent_doc.status),
                        duplicate=True,
                    )
            raise
        except Exception:
            await self._session.rollback()
            await self._cleanup_storage_best_effort(ctx.tenant_id, storage_key)
            raise

        payload = IngestDocumentPayload(
            tenant_id=ctx.tenant_id,
            document_id=doc.id,
            job_id=job.id,
            storage_key=storage_key,
            idempotency_key=idempotency_key,
        )
        await self._queue.enqueue_ingest_document(payload)

        set_log_context(job_id=str(job.id))
        logger.info(
            "document_uploaded",
            extra={
                "event": "document_uploaded",
                "tenant_id": str(ctx.tenant_id),
                "user_id": str(ctx.user_id),
                "document_id": str(doc.id),
                "job_id": str(job.id),
                "size_bytes": size_bytes,
            },
        )
        return DocumentUploadResponse(
            document_id=doc.id,
            job_id=job.id,
            status="PENDING",
            duplicate=False,
        )

    async def list_documents(
        self,
        ctx: AuthContext,
        *,
        limit: int = 20,
        offset: int = 0,
        status: DocumentStatus | None = None,
    ) -> DocumentListResponse:
        """List documents belonging to the authenticated user's tenant."""
        docs, total = await self._repo.list_documents(
            ctx.tenant_id,
            limit=limit,
            offset=offset,
            status=status,
        )
        return DocumentListResponse(
            items=[DocumentListItem.model_validate(doc) for doc in docs],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_document(
        self,
        ctx: AuthContext,
        document_id: UUID,
    ) -> DocumentDetailResponse:
        """Return document metadata and latest ingestion job for the current tenant."""
        doc = await self._repo.get_by_id(ctx.tenant_id, document_id)
        if doc is None:
            raise NotFoundError("Document not found.")
        latest_job = await self._repo.get_latest_job_for_document(ctx.tenant_id, document_id)
        return DocumentDetailResponse(
            id=doc.id,
            tenant_id=doc.tenant_id,
            uploaded_by=doc.uploaded_by,
            title=doc.title,
            filename=doc.filename,
            content_type=doc.content_type,
            size_bytes=doc.size_bytes,
            file_sha256=doc.file_sha256,
            storage_key=doc.storage_key,
            status=cast(DocumentStatus, doc.status),
            chunk_count=doc.chunk_count,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
            latest_job=(
                IngestionJobResponse.model_validate(latest_job)
                if latest_job is not None
                else None
            ),
        )

    async def delete_document(self, ctx: AuthContext, document_id: UUID) -> None:
        """Delete a tenant-scoped document, its DB cascades, and its stored object."""
        deleted = await self._repo.delete_document(ctx.tenant_id, document_id)
        if deleted is None:
            raise NotFoundError("Document not found.")

        await self._repo.record_audit_log(
            tenant_id=ctx.tenant_id,
            actor_user_id=ctx.user_id,
            action="document_deleted",
            resource_type="document",
            resource_id=document_id,
            event_metadata={
                "filename": deleted.filename,
                "storage_key": deleted.storage_key,
            },
        )
        await self._session.commit()
        await self._cleanup_storage_best_effort(ctx.tenant_id, deleted.storage_key)

        logger.info(
            "document_deleted",
            extra={
                "event": "document_deleted",
                "tenant_id": str(ctx.tenant_id),
                "user_id": str(ctx.user_id),
                "document_id": str(document_id),
            },
        )

    async def _cleanup_storage_best_effort(self, tenant_id: UUID, storage_key: str) -> None:
        """Delete a stored object without failing the request if storage cleanup errors."""
        try:
            await self._storage.delete_object(tenant_id, storage_key)
        except StorageError:
            logger.warning(
                "document_storage_cleanup_failed",
                extra={
                    "event": "document_storage_cleanup_failed",
                    "tenant_id": str(tenant_id),
                    "storage_key": storage_key,
                },
            )
