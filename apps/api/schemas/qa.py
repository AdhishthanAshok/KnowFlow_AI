"""Pydantic v2 request and response schemas for grounded Q&A endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QAQueryRequest(BaseModel):
    """Request payload for POST /api/v1/qa/query."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=10)
    document_ids: list[UUID] | None = Field(default=None, max_length=20)
    thread_id: UUID | None = None

    @field_validator("question")
    @classmethod
    def validate_non_blank_question(cls, value: str) -> str:
        """Ensure question is not whitespace-only."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("Question must not be blank.")
        return stripped


class QACitation(BaseModel):
    """Verified source citation pointing to a tenant-owned document chunk."""

    model_config = ConfigDict(frozen=True)

    document_id: UUID
    document_title: str
    chunk_id: UUID
    chunk_index: int = Field(ge=0)
    snippet: str
    score: float = Field(ge=0.0)
    semantic_score: float | None = None
    keyword_score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QATelemetry(BaseModel):
    """Execution telemetry and debug metadata for a Q&A query."""

    model_config = ConfigDict(frozen=True)

    tokens_used: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    embedding_tokens: int = Field(default=0, ge=0)
    llm_tokens: int = Field(default=0, ge=0)
    model: str | None = None
    provider: str | None = None
    retrieved_count: int = Field(default=0, ge=0)
    top_score: float = Field(default=0.0, ge=0.0)


class QAQueryResponse(BaseModel):
    """Grounded Q&A response with verified citations or explicit refusal."""

    model_config = ConfigDict(frozen=True)

    answer: str
    grounded: bool
    refusal_reason: str | None = None
    citations: list[QACitation] = Field(default_factory=list)
    telemetry: QATelemetry | None = None
    thread_id: UUID | None = None


class ChatThreadCreateRequest(BaseModel):
    """Request payload for POST /api/v1/qa/threads."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str | None) -> str | None:
        """Trim whitespace and convert blank strings to None."""
        if value is None:
            return None
        stripped = " ".join(value.split())
        return stripped if stripped else None


class ChatThreadRenameRequest(BaseModel):
    """Request payload for PATCH /api/v1/qa/threads/{thread_id}."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def validate_non_blank_title(cls, value: str) -> str:
        """Ensure thread title is not whitespace-only."""
        stripped = " ".join(value.split())
        if not stripped:
            raise ValueError("Thread title must not be blank.")
        return stripped


class ChatThreadSummary(BaseModel):
    """Summary representation of a persistent Q&A chat thread."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ChatThreadListResponse(BaseModel):
    """Paginated list of user-owned chat threads in the active tenant."""

    model_config = ConfigDict(frozen=True)

    items: list[ChatThreadSummary]
    total: int
    limit: int
    offset: int


class ChatMessageResponse(BaseModel):
    """Persisted user or assistant turn within a chat thread."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    thread_id: UUID
    role: Literal["user", "assistant"]
    content: str
    grounded: bool | None = None
    refusal_reason: str | None = None
    citations: list[QACitation] = Field(default_factory=list)
    tokens_used: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0
    created_at: datetime


class ChatThreadDetailResponse(BaseModel):
    """Full thread metadata and ordered conversation messages."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[ChatMessageResponse] = Field(default_factory=list)
