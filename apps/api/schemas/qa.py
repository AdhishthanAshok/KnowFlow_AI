"""Pydantic v2 request and response schemas for grounded Q&A endpoints."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QAQueryRequest(BaseModel):
    """Request payload for POST /api/v1/qa/query."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=10)
    document_ids: list[UUID] | None = Field(default=None, max_length=20)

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
