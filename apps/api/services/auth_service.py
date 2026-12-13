"""Authentication and tenant-membership business logic service."""

from __future__ import annotations

import re
from typing import cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.config import Settings
from apps.api.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    UnauthorizedError,
)
from apps.api.core.logging import get_logger, set_log_context
from apps.api.core.security import (
    RoleType,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from apps.api.repositories.auth_repo import AuthRepository
from apps.api.schemas.auth import (
    AuthMeResponse,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)

logger = get_logger(__name__)


def _slugify_tenant_name(tenant_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", tenant_name.lower()).strip("-")
    if not slug:
        raise BadRequestError("Tenant name must contain alphanumeric characters.")
    return slug[:80]


class AuthService:
    """Service coordinating registration, login, token refresh, and profile lookup."""

    def __init__(
        self,
        session: AsyncSession,
        repo: AuthRepository,
        settings: Settings,
    ) -> None:
        self._session = session
        self._repo = repo
        self._settings = settings

    async def register(self, payload: RegisterRequest) -> TokenResponse:
        """Atomically create a tenant, user, and admin membership."""
        tenant_slug = _slugify_tenant_name(payload.tenant_name)

        if await self._repo.get_user_by_email(payload.email) is not None:
            raise ConflictError("An account with this email already exists.")
        if await self._repo.get_tenant_by_slug(tenant_slug) is not None:
            raise ConflictError("A tenant with this slug already exists.")

        password_hash = hash_password(payload.password)

        try:
            tenant = await self._repo.create_tenant(name=payload.tenant_name, slug=tenant_slug)
            user = await self._repo.create_user(
                email=payload.email,
                password_hash=password_hash,
                full_name=payload.full_name,
            )
            membership = await self._repo.create_membership(
                tenant_id=tenant.id,
                user_id=user.id,
                role="admin",
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Email or tenant slug already exists.") from exc
        except Exception:
            await self._session.rollback()
            raise

        role = cast(RoleType, membership.role)
        set_log_context(tenant_id=str(tenant.id), user_id=str(user.id))
        logger.info(
            "auth_registered",
            extra={
                "event": "auth_registered",
                "tenant_id": str(tenant.id),
                "user_id": str(user.id),
                "role": role,
            },
        )
        return self._issue_tokens(user_id=user.id, tenant_id=tenant.id, role=role)

    async def login(self, payload: LoginRequest) -> TokenResponse:
        """Verify credentials, active user status, and tenant_slug membership."""
        user = await self._repo.get_user_by_email(payload.email)
        if user is None or not verify_password(payload.password, user.password_hash):
            raise UnauthorizedError("Invalid email or password.")

        if not user.is_active:
            raise ForbiddenError("User account is inactive.")

        tenant = await self._repo.get_tenant_by_slug(payload.tenant_slug)
        if tenant is None:
            raise UnauthorizedError("Invalid tenant or membership.")

        membership = await self._repo.get_membership(tenant.id, user.id)
        if membership is None:
            raise UnauthorizedError("User is not a member of this tenant.")

        role = cast(RoleType, membership.role)
        set_log_context(tenant_id=str(tenant.id), user_id=str(user.id))
        logger.info(
            "auth_login_succeeded",
            extra={
                "event": "auth_login_succeeded",
                "tenant_id": str(tenant.id),
                "user_id": str(user.id),
                "role": role,
            },
        )
        return self._issue_tokens(user_id=user.id, tenant_id=tenant.id, role=role)

    async def refresh(self, payload: RefreshRequest) -> TokenResponse:
        """Validate a refresh token against live user/membership state and issue new tokens."""
        token_payload = decode_token(
            payload.refresh_token,
            expected_type="refresh",
            settings=self._settings,
        )
        context = await self._repo.get_membership_with_context(
            token_payload.tenant_id,
            token_payload.user_id,
        )
        if context is None:
            raise UnauthorizedError("Tenant membership is no longer valid.")

        user, tenant, membership = context
        if not user.is_active:
            raise ForbiddenError("User account is inactive.")

        role = cast(RoleType, membership.role)
        set_log_context(tenant_id=str(tenant.id), user_id=str(user.id))
        logger.info(
            "auth_token_refreshed",
            extra={
                "event": "auth_token_refreshed",
                "tenant_id": str(tenant.id),
                "user_id": str(user.id),
                "role": role,
            },
        )
        return self._issue_tokens(user_id=user.id, tenant_id=tenant.id, role=role)

    async def get_me(self, access_token: str) -> AuthMeResponse:
        """Authenticate an access token and return the current user and tenant profile."""
        token_payload = decode_token(
            access_token,
            expected_type="access",
            settings=self._settings,
        )
        context = await self._repo.get_membership_with_context(
            token_payload.tenant_id,
            token_payload.user_id,
        )
        if context is None:
            raise UnauthorizedError("Tenant membership is no longer valid.")

        user, tenant, membership = context
        if not user.is_active:
            raise ForbiddenError("User account is inactive.")

        role = cast(RoleType, membership.role)
        set_log_context(tenant_id=str(tenant.id), user_id=str(user.id))
        return AuthMeResponse(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            role=role,
        )

    def _issue_tokens(self, *, user_id: object, tenant_id: object, role: RoleType) -> TokenResponse:
        from uuid import UUID

        uid = cast(UUID, user_id)
        tid = cast(UUID, tenant_id)
        access_token = create_access_token(
            user_id=uid,
            tenant_id=tid,
            role=role,
            settings=self._settings,
        )
        refresh_token = create_refresh_token(
            user_id=uid,
            tenant_id=tid,
            role=role,
            settings=self._settings,
        )
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            tenant_id=tid,
            role=role,
        )
