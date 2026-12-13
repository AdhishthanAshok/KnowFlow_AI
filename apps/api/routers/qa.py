"""Tenant-scoped grounded Q&A REST endpoint."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingProvider, get_embedding_provider
from apps.api.adapters.llm import LLMProvider, get_llm_provider
from apps.api.core.config import Settings, get_settings
from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, require_role
from apps.api.repositories.audit_repo import AuditRepository
from apps.api.repositories.chunk_repo import ChunkRepository
from apps.api.schemas.qa import QAQueryRequest, QAQueryResponse
from apps.api.services.qa_service import QAService

router = APIRouter(prefix="/api/v1/qa", tags=["qa"])


def get_embedding_dep(
    settings: Annotated[Settings, Depends(get_settings)],
) -> EmbeddingProvider:
    """Provide the configured EmbeddingProvider for Q&A requests."""
    return get_embedding_provider(settings)


def get_llm_dep(
    settings: Annotated[Settings, Depends(get_settings)],
) -> LLMProvider:
    """Provide the configured LLMProvider for Q&A requests."""
    return get_llm_provider(settings)


def get_qa_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    embedding_provider: Annotated[EmbeddingProvider, Depends(get_embedding_dep)],
    llm_provider: Annotated[LLMProvider, Depends(get_llm_dep)],
) -> QAService:
    """Construct QAService for the active request."""
    return QAService(
        session=session,
        chunk_repo=ChunkRepository(session),
        audit_repo=AuditRepository(session),
        embedding_provider=embedding_provider,
        llm_provider=llm_provider,
    )


@router.post(
    "/query",
    response_model=QAQueryResponse,
    status_code=status.HTTP_200_OK,
)
async def query_knowledge_base(
    payload: QAQueryRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
) -> QAQueryResponse:
    """Answer a question grounded strictly in the authenticated tenant's knowledge base."""
    return await qa_service.query(ctx, payload)
