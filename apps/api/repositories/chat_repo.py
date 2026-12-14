"""Repository for tenant- and user-scoped persistent Q&A chat threads and messages."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models.chat_message import ChatMessage
from apps.api.models.chat_thread import ChatThread

DEFAULT_THREAD_TITLE = "New Chat"


class ChatRepository:
    """Data-access layer for chat_threads and chat_messages scoped by tenant_id and user_id."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        *,
        title: str = DEFAULT_THREAD_TITLE,
    ) -> ChatThread:
        """Create a new chat thread owned by (tenant_id, user_id)."""
        thread = ChatThread(
            tenant_id=tenant_id,
            user_id=user_id,
            title=title,
        )
        self._session.add(thread)
        await self._session.flush()
        return thread

    async def list_threads(
        self,
        tenant_id: UUID,
        user_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ChatThread], int]:
        """List chat threads for (tenant_id, user_id) ordered by updated_at DESC."""
        base_filter = (
            ChatThread.tenant_id == tenant_id,
            ChatThread.user_id == user_id,
        )
        count_stmt = select(func.count(ChatThread.id)).where(*base_filter)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(ChatThread)
            .where(*base_filter)
            .order_by(ChatThread.updated_at.desc(), ChatThread.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows), total

    async def get_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
    ) -> ChatThread | None:
        """Fetch a single chat thread only if owned by (tenant_id, user_id)."""
        stmt = select(ChatThread).where(
            ChatThread.tenant_id == tenant_id,
            ChatThread.user_id == user_id,
            ChatThread.id == thread_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def rename_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
        *,
        title: str,
    ) -> ChatThread | None:
        """Rename a thread owned by (tenant_id, user_id), returning None if missing."""
        thread = await self.get_thread(tenant_id, user_id, thread_id)
        if thread is None:
            return None
        thread.title = title
        thread.updated_at = datetime.now(UTC)
        await self._session.flush()
        return thread

    async def touch_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
        *,
        title_if_default: str | None = None,
    ) -> ChatThread | None:
        """Bump updated_at and optionally set initial title when still default."""
        thread = await self.get_thread(tenant_id, user_id, thread_id)
        if thread is None:
            return None
        if title_if_default and thread.title == DEFAULT_THREAD_TITLE:
            thread.title = title_if_default
        thread.updated_at = datetime.now(UTC)
        await self._session.flush()
        return thread

    async def delete_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
    ) -> bool:
        """Delete a thread owned by (tenant_id, user_id); cascades its messages."""
        stmt = delete(ChatThread).where(
            ChatThread.tenant_id == tenant_id,
            ChatThread.user_id == user_id,
            ChatThread.id == thread_id,
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return bool(getattr(result, "rowcount", 0))

    async def add_message(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
        *,
        role: str,
        content: str,
        grounded: bool | None = None,
        refusal_reason: str | None = None,
        citations: list[dict[str, Any]] | None = None,
        tokens_used: int = 0,
        latency_ms: int = 0,
        estimated_cost_usd: Decimal | float = 0,
        created_at: datetime | None = None,
    ) -> ChatMessage:
        """Persist a user or assistant turn scoped to (tenant_id, user_id, thread_id)."""
        message = ChatMessage(
            tenant_id=tenant_id,
            user_id=user_id,
            thread_id=thread_id,
            role=role,
            content=content,
            grounded=grounded,
            refusal_reason=refusal_reason,
            citations=citations if citations is not None else [],
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            estimated_cost_usd=Decimal(str(estimated_cost_usd)),
            created_at=created_at or datetime.now(UTC),
        )
        self._session.add(message)
        await self._session.flush()
        return message

    async def list_messages(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
    ) -> list[ChatMessage]:
        """Return all messages in a thread scoped by (tenant_id, user_id) in chronological order."""
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.tenant_id == tenant_id,
                ChatMessage.user_id == user_id,
                ChatMessage.thread_id == thread_id,
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows)

    async def list_recent_messages(
        self,
        tenant_id: UUID,
        user_id: UUID,
        thread_id: UUID,
        *,
        limit: int = 8,
    ) -> list[ChatMessage]:
        """Return the most recent `limit` messages in chronological order."""
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.tenant_id == tenant_id,
                ChatMessage.user_id == user_id,
                ChatMessage.thread_id == thread_id,
            )
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(limit)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        rows.reverse()
        return rows
