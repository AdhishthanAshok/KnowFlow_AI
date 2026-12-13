"""Tenant-scoped SQLAlchemy repository for append-only audit_logs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models.audit_log import AuditLog

_SENSITIVE_METADATA_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "password",
        "password_hash",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "raw_document",
        "raw_payload",
    }
)


def _sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Strip sensitive keys so secrets or raw payloads are never persisted in audit_logs."""
    if not metadata:
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in metadata.items():
        if key.lower() in _SENSITIVE_METADATA_KEYS:
            continue
        sanitized[key] = value
    return sanitized


class AuditRepository:
    """Data-access layer for tenant-scoped audit_logs operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_log(
        self,
        tenant_id: UUID,
        *,
        actor_user_id: UUID | None,
        action: str,
        resource_type: str,
        resource_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Insert a tenant-scoped audit log record without leaking secrets."""
        entry = AuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            event_metadata=_sanitize_metadata(metadata),
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_logs(
        self,
        tenant_id: UUID,
        *,
        action: str | None = None,
        resource_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditLog]:
        """List audit logs strictly scoped to tenant_id, newest first."""
        stmt = select(AuditLog).where(AuditLog.tenant_id == tenant_id)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        if resource_type is not None:
            stmt = stmt.where(AuditLog.resource_type == resource_type)
        stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(
            offset
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows)

    async def get_log(self, tenant_id: UUID, log_id: UUID) -> AuditLog | None:
        """Fetch a single audit log entry strictly scoped to tenant_id."""
        stmt = select(AuditLog).where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.id == log_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()
