"""Pydantic v2 schemas for document upload, listing, detail, and ingestion jobs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

DocumentStatus = Literal["PENDING", "PROCESSING", "COMPLETED", "FAILED"]


class IngestDocumentPayload(BaseModel):
    """ARQ job payload contract for asynchronous document ingestion."""

    tenant_id: UUID
    document_id: UUID
    job_id: UUID
    storage_key: str
    idempotency_key: str


class DocumentUploadResponse(BaseModel):
    """Response returned with 202 Accepted after document upload or idempotent hit."""

    document_id: UUID
    job_id: UUID
    status: DocumentStatus
    duplicate: bool = False


class DocumentListItem(BaseModel):
    """Summary representation of a tenant-scoped document in list responses."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    filename: str
    content_type: str
    size_bytes: int
    status: DocumentStatus
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class DocumentListResponse(BaseModel):
    """Paginated list of tenant-scoped documents."""

    items: list[DocumentListItem]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class IngestionJobResponse(BaseModel):
    """Ingestion job status and telemetry details."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    idempotency_key: str
    status: DocumentStatus
    attempt_count: int
    error_code: str | None = None
    error_message: str | None = None
    tokens_used: int
    latency_ms: int
    estimated_cost_usd: Decimal
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class DocumentDetailResponse(BaseModel):
    """Detailed document metadata paired with its latest ingestion job."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    uploaded_by: UUID
    title: str
    filename: str
    content_type: str
    size_bytes: int
    file_sha256: str
    storage_key: str
    status: DocumentStatus
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    latest_job: IngestionJobResponse | None = None
