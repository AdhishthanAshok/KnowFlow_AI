"""Authentication and tenant-membership REST endpoints (/api/v1/auth/*)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import UnauthorizedError
from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, get_current_context
from apps.api.repositories.auth_repo import AuthRepository
from apps.api.schemas.auth import (
    AuthMeResponse,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    SwitchTenantRequest,
    TokenResponse,
)
from apps.api.services.auth_service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_bearer_scheme = HTTPBearer(auto_error=False)


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    """Dependency provider constructing AuthService for the current request."""
    return AuthService(session=session, repo=AuthRepository(session), settings=settings)


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> TokenResponse:
    """Register a new tenant, user, and admin membership."""
    return await auth_service.register(payload)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
async def login(
    payload: LoginRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> TokenResponse:
    """Authenticate user credentials and resolve or validate workspace membership."""
    return await auth_service.login(payload)


@router.post(
    "/switch-tenant",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
async def switch_tenant(
    payload: SwitchTenantRequest,
    context: Annotated[AuthContext, Depends(get_current_context)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> TokenResponse:
    """Switch active workspace for the authenticated user after verifying membership."""
    return await auth_service.switch_tenant(
        user_id=context.user_id,
        current_tenant_id=context.tenant_id,
        payload=payload,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
async def refresh(
    payload: RefreshRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> TokenResponse:
    """Exchange a valid refresh token for fresh access and refresh tokens."""
    return await auth_service.refresh(payload)


@router.get(
    "/me",
    response_model=AuthMeResponse,
    status_code=status.HTTP_200_OK,
)
async def me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthMeResponse:
    """Return the authenticated user's profile and active tenant membership."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise UnauthorizedError("Missing or invalid Bearer authentication token.")
    return await auth_service.get_me(credentials.credentials)
