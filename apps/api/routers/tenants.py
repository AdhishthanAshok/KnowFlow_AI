"""Tenant and membership management REST endpoints (/api/v1/tenants/*)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, require_role
from apps.api.repositories.tenant_repo import TenantRepository
from apps.api.schemas.tenants import (
    InviteMemberRequest,
    MemberListResponse,
    MemberResponse,
    TenantProfileResponse,
    UpdateMemberRoleRequest,
)
from apps.api.services.tenant_service import TenantService

router = APIRouter(prefix="/api/v1/tenants", tags=["tenants"])


def get_tenant_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TenantService:
    """Dependency provider constructing TenantService for the current request."""
    return TenantService(session=session, repo=TenantRepository(session))


@router.get(
    "/current",
    response_model=TenantProfileResponse,
    status_code=status.HTTP_200_OK,
)
async def get_current_tenant(
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> TenantProfileResponse:
    """Return the authenticated member's active tenant profile."""
    return await tenant_service.get_current_tenant(ctx)


@router.get(
    "/members",
    response_model=MemberListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_members(
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member", "viewer"))],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> MemberListResponse:
    """List all members of the authenticated user's active tenant."""
    return await tenant_service.list_members(ctx)


@router.post(
    "/members",
    response_model=MemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def invite_member(
    payload: InviteMemberRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> MemberResponse:
    """Invite or add a member to the authenticated admin's tenant."""
    return await tenant_service.invite_member(ctx, payload)


@router.patch(
    "/members/{user_id}",
    response_model=MemberResponse,
    status_code=status.HTTP_200_OK,
)
async def update_member_role(
    user_id: UUID,
    payload: UpdateMemberRoleRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> MemberResponse:
    """Update a member's role within the authenticated admin's tenant."""
    return await tenant_service.update_member_role(ctx, user_id, payload)


@router.delete(
    "/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_member(
    user_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
) -> None:
    """Remove a member from the authenticated admin's tenant."""
    await tenant_service.remove_member(ctx, user_id)
