"""Tenant-scoped document upload, list, detail, and delete REST endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.queue import QueueAdapter, get_queue_adapter
from apps.api.adapters.storage import StorageAdapter, get_storage_adapter
from apps.api.core.config import Settings, get_settings
from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, require_role
from apps.api.repositories.document_repo import DocumentRepository
from apps.api.schemas.documents import (
    DocumentDetailResponse,
    DocumentListResponse,
    DocumentStatus,
    DocumentUploadResponse,
)
from apps.api.services.document_service import MAX_UPLOAD_BYTES, DocumentService

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


def get_storage_dep(
    settings: Annotated[Settings, Depends(get_settings)],
) -> StorageAdapter:
    """Provide the configured StorageAdapter for request handlers."""
    return get_storage_adapter(settings)


def get_queue_dep(
    settings: Annotated[Settings, Depends(get_settings)],
) -> QueueAdapter:
    """Provide the configured QueueAdapter for request handlers."""
    return get_queue_adapter(settings)


def get_document_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[StorageAdapter, Depends(get_storage_dep)],
    queue: Annotated[QueueAdapter, Depends(get_queue_dep)],
) -> DocumentService:
    """Construct DocumentService for the active request."""
    return DocumentService(
        session=session,
        repo=DocumentRepository(session),
        storage=storage,
        queue=queue,
    )


@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member"))],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str | None, Form()] = None,
) -> DocumentUploadResponse:
    """Upload a document (.pdf, .docx, .md, .txt <= 25 MB) and enqueue ingestion."""
    # Read at most MAX_UPLOAD_BYTES + 1 so oversized payloads fail fast without OOM.
    file_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    return await document_service.upload_document(
        ctx,
        filename=file.filename,
        content_type=file.content_type,
        file_bytes=file_bytes,
        title=title,
    )


@router.get(
    "",
    response_model=DocumentListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_documents(
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
) -> DocumentListResponse:
    """List tenant-scoped documents with pagination and optional status filtering."""
    return await document_service.list_documents(
        ctx,
        limit=limit,
        offset=offset,
        status=doc_status,
    )


@router.get(
    "/{document_id}",
    response_model=DocumentDetailResponse,
    status_code=status.HTTP_200_OK,
)
async def get_document(
    document_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
) -> DocumentDetailResponse:
    """Return document metadata and latest ingestion job for the active tenant."""
    return await document_service.get_document(ctx, document_id)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_document(
    document_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member"))],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
) -> None:
    """Delete a tenant-scoped document, its DB records, and its stored object."""
    await document_service.delete_document(ctx, document_id)
