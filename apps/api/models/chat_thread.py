"""ChatThread ORM model for tenant- and user-scoped persistent Q&A threads."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from apps.api.db.base import Base, TimestampMixin, UpdatedAtMixin, UUIDPrimaryKeyMixin


class ChatThread(UUIDPrimaryKeyMixin, TimestampMixin, UpdatedAtMixin, Base):
    """Persistent Q&A conversation thread owned by a user within a tenant."""

    __tablename__ = "chat_threads"
    __table_args__ = (
        Index(
            "ix_chat_threads_tenant_user_updated",
            "tenant_id",
            "user_id",
            text("updated_at DESC"),
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        default="New Chat",
        server_default=text("'New Chat'"),
    )
