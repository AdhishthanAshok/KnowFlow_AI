"""Pydantic v2 request and response schemas for authentication endpoints."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.core.security import RoleType

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalize_and_validate_email(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized or len(normalized) > 255 or not _EMAIL_RE.match(normalized):
        raise ValueError("Invalid email address format.")
    return normalized


class RegisterRequest(BaseModel):
    """Payload for atomic tenant, user, and admin membership registration."""

    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=120)
    tenant_name: str = Field(min_length=2, max_length=120)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        """Normalize and validate email format."""
        return _normalize_and_validate_email(value)

    @field_validator("full_name", "tenant_name")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        """Trim surrounding whitespace and reject blank strings."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class LoginRequest(BaseModel):
    """Payload for tenant-scoped user login."""

    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=1, max_length=128)
    tenant_slug: str = Field(min_length=1, max_length=80)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        """Normalize and validate email format."""
        return _normalize_and_validate_email(value)

    @field_validator("tenant_slug")
    @classmethod
    def normalize_slug(cls, value: str) -> str:
        """Normalize tenant slug to lowercase without surrounding whitespace."""
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("tenant_slug must not be blank.")
        return cleaned


class RefreshRequest(BaseModel):
    """Payload for refreshing an access token using a refresh token."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1)


class TokenResponse(BaseModel):
    """JWT access and refresh token response."""

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    tenant_id: UUID
    role: RoleType


class AuthMeResponse(BaseModel):
    """Authenticated user and active tenant membership profile."""

    user_id: UUID
    email: str
    full_name: str
    tenant_id: UUID
    tenant_slug: str
    role: RoleType
