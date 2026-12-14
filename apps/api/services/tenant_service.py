"""Business logic service for tenant profile and admin membership management."""

from __future__ import annotations

from typing import cast
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.exceptions import BadRequestError, ConflictError, NotFoundError
from apps.api.core.logging import get_logger
from apps.api.core.security import RoleType, hash_password
from apps.api.dependencies.auth import AuthContext
from apps.api.repositories.tenant_repo import TenantRepository
from apps.api.schemas.tenants import (
    InviteMemberRequest,
    MemberListResponse,
    MemberResponse,
    TenantProfileResponse,
    UpdateMemberRoleRequest,
)

logger = get_logger(__name__)


class TenantService:
    """Coordinates tenant-scoped workspace inspection and RBAC membership mutations."""

    def __init__(self, session: AsyncSession, repo: TenantRepository) -> None:
        self._session = session
        self._repo = repo

    async def get_current_tenant(self, ctx: AuthContext) -> TenantProfileResponse:
        """Return the active tenant profile for the authenticated context."""
        tenant = await self._repo.get_tenant(ctx.tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found.")
        return TenantProfileResponse(
            id=tenant.id,
            name=tenant.name,
            slug=tenant.slug,
            current_role=ctx.role,
            created_at=tenant.created_at,
        )

    async def list_members(self, ctx: AuthContext) -> MemberListResponse:
        """List all members belonging to the authenticated user's active tenant."""
        rows = await self._repo.list_members(ctx.tenant_id)
        items = [
            MemberResponse(
                user_id=user.id,
                tenant_id=membership.tenant_id,
                email=user.email,
                full_name=user.full_name,
                role=cast(RoleType, membership.role),
                is_active=user.is_active,
                created_at=membership.created_at,
            )
            for membership, user in rows
        ]
        return MemberListResponse(items=items, total=len(items))

    async def invite_member(
        self,
        ctx: AuthContext,
        payload: InviteMemberRequest,
    ) -> MemberResponse:
        """Invite a new or existing user into the authenticated admin's tenant."""
        user = await self._repo.get_user_by_email(payload.email)

        try:
            if user is None:
                if not payload.full_name or not payload.password:
                    raise BadRequestError(
                        "full_name and password are required when inviting a new user."
                    )
                user = await self._repo.create_user(
                    email=payload.email,
                    password_hash=hash_password(payload.password),
                    full_name=payload.full_name,
                )
            else:
                existing = await self._repo.get_member(ctx.tenant_id, user.id)
                if existing is not None:
                    raise ConflictError("User is already a member of this tenant.")

            membership = await self._repo.create_membership(
                tenant_id=ctx.tenant_id,
                user_id=user.id,
                role=payload.role,
            )
            await self._repo.record_audit_log(
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
                action="member_invited",
                resource_type="membership",
                resource_id=membership.id,
                event_metadata={"target_user_id": str(user.id), "role": payload.role},
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("User is already a member of this tenant.") from exc
        except Exception:
            await self._session.rollback()
            raise

        logger.info(
            "tenant_member_invited",
            extra={
                "event": "tenant_member_invited",
                "tenant_id": str(ctx.tenant_id),
                "user_id": str(ctx.user_id),
                "target_user_id": str(user.id),
                "role": payload.role,
            },
        )
        return MemberResponse(
            user_id=user.id,
            tenant_id=membership.tenant_id,
            email=user.email,
            full_name=user.full_name,
            role=cast(RoleType, membership.role),
            is_active=user.is_active,
            created_at=membership.created_at,
        )

    async def update_member_role(
        self,
        ctx: AuthContext,
        target_user_id: UUID,
        payload: UpdateMemberRoleRequest,
    ) -> MemberResponse:
        """Update a member's RBAC role within the authenticated admin's tenant."""
        existing = await self._repo.get_member(ctx.tenant_id, target_user_id)
        if existing is None:
            raise NotFoundError("Member not found in this tenant.")

        current_membership, user = existing
        if current_membership.role == "admin" and payload.role != "admin":
            admin_count = await self._repo.count_admins(ctx.tenant_id)
            if admin_count <= 1:
                raise ConflictError("Cannot demote the last admin of the tenant.")

        updated = await self._repo.update_membership_role(
            ctx.tenant_id,
            target_user_id,
            role=payload.role,
        )
        if updated is None:
            raise NotFoundError("Member not found in this tenant.")

        await self._repo.record_audit_log(
            tenant_id=ctx.tenant_id,
            actor_user_id=ctx.user_id,
            action="member_role_updated",
            resource_type="membership",
            resource_id=updated.id,
            event_metadata={
                "target_user_id": str(target_user_id),
                "previous_role": current_membership.role,
                "new_role": payload.role,
            },
        )
        await self._session.commit()

        logger.info(
            "tenant_member_role_updated",
            extra={
                "event": "tenant_member_role_updated",
                "tenant_id": str(ctx.tenant_id),
                "user_id": str(ctx.user_id),
                "target_user_id": str(target_user_id),
                "role": payload.role,
            },
        )
        return MemberResponse(
            user_id=user.id,
            tenant_id=updated.tenant_id,
            email=user.email,
            full_name=user.full_name,
            role=cast(RoleType, updated.role),
            is_active=user.is_active,
            created_at=updated.created_at,
        )

    async def remove_member(self, ctx: AuthContext, target_user_id: UUID) -> None:
        """Remove a member from the authenticated admin's tenant."""
        existing = await self._repo.get_member(ctx.tenant_id, target_user_id)
        if existing is None:
            raise NotFoundError("Member not found in this tenant.")

        membership, _ = existing
        if membership.role == "admin":
            admin_count = await self._repo.count_admins(ctx.tenant_id)
            if admin_count <= 1:
                raise ConflictError("Cannot remove the last admin of the tenant.")

        deleted = await self._repo.delete_membership(ctx.tenant_id, target_user_id)
        if not deleted:
            raise NotFoundError("Member not found in this tenant.")

        await self._repo.record_audit_log(
            tenant_id=ctx.tenant_id,
            actor_user_id=ctx.user_id,
            action="member_removed",
            resource_type="membership",
            resource_id=membership.id,
            event_metadata={"target_user_id": str(target_user_id)},
        )
        await self._session.commit()

        logger.info(
            "tenant_member_removed",
            extra={
                "event": "tenant_member_removed",
                "tenant_id": str(ctx.tenant_id),
                "user_id": str(ctx.user_id),
                "target_user_id": str(target_user_id),
            },
        )
