"""Pydantic v2 request and response schemas for tenant and membership management."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.core.security import RoleType
from apps.api.schemas.auth import _normalize_and_validate_email


class TenantProfileResponse(BaseModel):
    """Active tenant metadata for the authenticated context."""

    id: UUID
    name: str
    slug: str
    current_role: RoleType
    created_at: datetime


class MemberResponse(BaseModel):
    """Tenant-scoped membership representation."""

    user_id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: RoleType
    is_active: bool
    created_at: datetime


class MemberListResponse(BaseModel):
    """Paginated/collection response for tenant members."""

    items: list[MemberResponse]
    total: int


class InviteMemberRequest(BaseModel):
    """Admin-only payload to invite or add a member to the active tenant."""

    model_config = ConfigDict(extra="forbid")

    email: str
    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: RoleType = "member"

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        """Normalize and validate email format."""
        return _normalize_and_validate_email(value)

    @field_validator("full_name")
    @classmethod
    def strip_full_name(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace when full_name is provided."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("full_name must not be blank.")
        return cleaned


class UpdateMemberRoleRequest(BaseModel):
    """Admin-only payload to update an existing tenant member's role."""

    model_config = ConfigDict(extra="forbid")

    role: RoleType
