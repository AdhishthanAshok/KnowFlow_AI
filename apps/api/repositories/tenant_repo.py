"""Tenant-scoped SQLAlchemy repository for tenant metadata, memberships, and audit logs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.security import RoleType
from apps.api.models.audit_log import AuditLog
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User


class TenantRepository:
    """Data-access layer for tenant-scoped membership and workspace operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_tenant(self, tenant_id: UUID) -> Tenant | None:
        """Fetch a tenant record strictly by its primary key."""
        stmt = select(Tenant).where(Tenant.id == tenant_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_members(self, tenant_id: UUID) -> list[tuple[Membership, User]]:
        """List all memberships and associated users scoped strictly to tenant_id."""
        stmt = (
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == tenant_id)
            .order_by(Membership.created_at.asc())
        )
        result = await self._session.execute(stmt)
        return [(row[0], row[1]) for row in result.all()]

    async def get_member(
        self,
        tenant_id: UUID,
        user_id: UUID,
    ) -> tuple[Membership, User] | None:
        """Fetch a single membership and user scoped strictly by tenant_id and user_id."""
        stmt = (
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.user_id == user_id,
            )
        )
        result = await self._session.execute(stmt)
        row = result.first()
        if row is None:
            return None
        return row[0], row[1]

    async def count_admins(self, tenant_id: UUID) -> int:
        """Count the number of active admin memberships within tenant_id."""
        stmt = (
            select(func.count())
            .select_from(Membership)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.role == "admin",
                User.is_active.is_(True),
            )
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def get_user_by_email(self, email: str) -> User | None:
        """Look up a global user identity by normalized email."""
        stmt = select(User).where(User.email == email)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_user(
        self,
        *,
        email: str,
        password_hash: str,
        full_name: str,
    ) -> User:
        """Insert and flush a new User record."""
        user = User(email=email, password_hash=password_hash, full_name=full_name, is_active=True)
        self._session.add(user)
        await self._session.flush()
        return user

    async def create_membership(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        role: RoleType,
    ) -> Membership:
        """Insert and flush a new tenant-scoped Membership record."""
        membership = Membership(tenant_id=tenant_id, user_id=user_id, role=role)
        self._session.add(membership)
        await self._session.flush()
        return membership

    async def update_membership_role(
        self,
        tenant_id: UUID,
        user_id: UUID,
        *,
        role: RoleType,
    ) -> Membership | None:
        """Update a member's role within tenant_id, returning None if not found."""
        stmt = select(Membership).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
        )
        result = await self._session.execute(stmt)
        membership = result.scalar_one_or_none()
        if membership is None:
            return None
        membership.role = role
        await self._session.flush()
        return membership

    async def delete_membership(self, tenant_id: UUID, user_id: UUID) -> bool:
        """Delete a membership scoped strictly by tenant_id and user_id."""
        stmt = select(Membership).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
        )
        result = await self._session.execute(stmt)
        membership = result.scalar_one_or_none()
        if membership is None:
            return False
        await self._session.delete(membership)
        await self._session.flush()
        return True

    async def record_audit_log(
        self,
        *,
        tenant_id: UUID,
        actor_user_id: UUID,
        action: str,
        resource_type: str,
        resource_id: UUID | None = None,
        event_metadata: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Append a tenant-scoped audit log entry."""
        entry = AuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            event_metadata=event_metadata or {},
        )
        self._session.add(entry)
        await self._session.flush()
        return entry
