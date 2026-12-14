"""Async SQLAlchemy repository for tenants, users, and tenant-scoped memberships."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.security import RoleType
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User


class AuthRepository:
    """Data-access layer for identity and tenant membership operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_user_by_email(self, email: str) -> User | None:
        """Fetch a user by normalized email address."""
        stmt = select(User).where(User.email == email)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_id(self, user_id: UUID) -> User | None:
        """Fetch a user by primary key."""
        stmt = select(User).where(User.id == user_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_tenant_by_slug(self, slug: str) -> Tenant | None:
        """Fetch a tenant by unique slug."""
        stmt = select(Tenant).where(Tenant.slug == slug)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_tenant_by_id(self, tenant_id: UUID) -> Tenant | None:
        """Fetch a tenant by primary key."""
        stmt = select(Tenant).where(Tenant.id == tenant_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_membership(self, tenant_id: UUID, user_id: UUID) -> Membership | None:
        """Fetch a tenant-scoped membership for the given tenant and user."""
        stmt = select(Membership).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_membership_with_context(
        self,
        tenant_id: UUID,
        user_id: UUID,
    ) -> tuple[User, Tenant, Membership] | None:
        """Fetch (User, Tenant, Membership) scoped explicitly by tenant_id and user_id."""
        stmt = (
            select(User, Tenant, Membership)
            .join(Membership, Membership.user_id == User.id)
            .join(Tenant, Tenant.id == Membership.tenant_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.user_id == user_id,
            )
        )
        result = await self._session.execute(stmt)
        row = result.first()
        if row is None:
            return None
        return row[0], row[1], row[2]

    async def list_user_memberships(self, user_id: UUID) -> list[tuple[Tenant, Membership]]:
        """List all (Tenant, Membership) pairs for a user in deterministic primary order."""
        stmt = (
            select(Tenant, Membership)
            .join(Membership, Membership.tenant_id == Tenant.id)
            .where(Membership.user_id == user_id)
            .order_by(Membership.created_at.asc(), Tenant.slug.asc())
        )
        result = await self._session.execute(stmt)
        return [(row[0], row[1]) for row in result.all()]

    async def create_tenant(self, *, name: str, slug: str) -> Tenant:
        """Insert and flush a new Tenant record."""
        tenant = Tenant(name=name, slug=slug)
        self._session.add(tenant)
        await self._session.flush()
        return tenant

    async def create_user(self, *, email: str, password_hash: str, full_name: str) -> User:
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
