"""Tenant-scoped grounded Q&A REST endpoint."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingProvider, get_embedding_provider
from apps.api.adapters.llm import LLMProvider, get_llm_provider
from apps.api.core.config import Settings, get_settings
from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, require_role
from apps.api.repositories.audit_repo import AuditRepository
from apps.api.repositories.chat_repo import ChatRepository
from apps.api.repositories.chunk_repo import ChunkRepository
from apps.api.schemas.qa import (
    ChatThreadCreateRequest,
    ChatThreadDetailResponse,
    ChatThreadListResponse,
    ChatThreadRenameRequest,
    ChatThreadSummary,
    QAQueryRequest,
    QAQueryResponse,
)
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
        chat_repo=ChatRepository(session),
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


@router.post(
    "/threads",
    response_model=ChatThreadSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_chat_thread(
    payload: ChatThreadCreateRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
) -> ChatThreadSummary:
    """Create a persistent Q&A chat thread for the authenticated user and tenant."""
    return await qa_service.create_thread(ctx, payload)


@router.get(
    "/threads",
    response_model=ChatThreadListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_chat_threads(
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ChatThreadListResponse:
    """List persistent Q&A chat threads owned by the authenticated user in the active tenant."""
    return await qa_service.list_threads(ctx, limit=limit, offset=offset)


@router.get(
    "/threads/{thread_id}",
    response_model=ChatThreadDetailResponse,
    status_code=status.HTTP_200_OK,
)
async def get_chat_thread(
    thread_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
) -> ChatThreadDetailResponse:
    """Fetch a chat thread and its ordered messages."""
    return await qa_service.get_thread(ctx, thread_id)


@router.patch(
    "/threads/{thread_id}",
    response_model=ChatThreadSummary,
    status_code=status.HTTP_200_OK,
)
async def rename_chat_thread(
    thread_id: UUID,
    payload: ChatThreadRenameRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
) -> ChatThreadSummary:
    """Rename a chat thread owned by the authenticated user in the active tenant."""
    return await qa_service.rename_thread(ctx, thread_id, payload)


@router.delete(
    "/threads/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_chat_thread(
    thread_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    qa_service: Annotated[QAService, Depends(get_qa_service)],
) -> Response:
    """Delete a chat thread and cascade its messages."""
    await qa_service.delete_thread(ctx, thread_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
