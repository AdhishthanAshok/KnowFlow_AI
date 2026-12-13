"""Authentication and RBAC FastAPI dependencies with live DB membership checks."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import ForbiddenError, UnauthorizedError
from apps.api.core.logging import get_log_context, set_log_context
from apps.api.core.security import RoleType, decode_token
from apps.api.db.session import get_db_session
from apps.api.repositories.auth_repo import AuthRepository

_bearer_scheme = HTTPBearer(auto_error=False)
_VALID_ROLES: frozenset[str] = frozenset({"admin", "member", "viewer"})


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Verified, server-resolved identity and tenant membership for the active request."""

    user_id: UUID
    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    email: str
    full_name: str
    role: RoleType
    request_id: str | None = None


async def get_current_context(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """Decode Bearer access token and verify active user + membership in PostgreSQL.

    Never trusts client-supplied tenant_id, user_id, or role headers/query/body params.
    """
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise UnauthorizedError("Missing or invalid Bearer authentication token.")

    token_payload = decode_token(
        credentials.credentials,
        expected_type="access",
        settings=settings,
    )

    repo = AuthRepository(session)
    db_context = await repo.get_membership_with_context(
        token_payload.tenant_id,
        token_payload.user_id,
    )
    if db_context is None:
        raise UnauthorizedError("Tenant membership is no longer valid.")

    user, tenant, membership = db_context
    if not user.is_active:
        raise ForbiddenError("User account is inactive.")

    if membership.role not in _VALID_ROLES:
        raise ForbiddenError("Invalid tenant membership role.")

    role = cast(RoleType, membership.role)
    request_id: str | None = (
        getattr(request.state, "request_id", None) or get_log_context().get("request_id")
    )
    request.state.tenant_id = str(tenant.id)
    request.state.user_id = str(user.id)
    set_log_context(
        request_id=request_id,
        tenant_id=str(tenant.id),
        user_id=str(user.id),
    )

    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        tenant_name=tenant.name,
        email=user.email,
        full_name=user.full_name,
        role=role,
        request_id=request_id,
    )


def require_role(
    *allowed_roles: RoleType,
) -> Callable[[AuthContext], Coroutine[Any, Any, AuthContext]]:
    """Build a FastAPI dependency enforcing that the active member holds an allowed role."""
    if not allowed_roles:
        raise ValueError("require_role() requires at least one allowed role.")
    invalid = set(allowed_roles) - _VALID_ROLES
    if invalid:
        raise ValueError(f"Unsupported role(s) in require_role(): {sorted(invalid)}")

    allowed_set = frozenset(allowed_roles)

    async def _enforce_role(
        context: Annotated[AuthContext, Depends(get_current_context)],
    ) -> AuthContext:
        if context.role not in allowed_set:
            raise ForbiddenError(
                f"Role '{context.role}' is not permitted to perform this action."
            )
        return context

    return _enforce_role
