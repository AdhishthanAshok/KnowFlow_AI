"""Password hashing (Argon2id) and JWT access/refresh token utilities."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import HashingError, InvalidHashError, VerificationError, VerifyMismatchError

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import AppError, UnauthorizedError

TokenType = Literal["access", "refresh"]
RoleType = Literal["admin", "member", "viewer"]

_VALID_ROLES: frozenset[str] = frozenset({"admin", "member", "viewer"})
_password_hasher = PasswordHasher()


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Validated claims extracted from a signed KnowFlow JWT."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: RoleType
    token_type: TokenType
    jti: uuid.UUID
    exp: datetime


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not plain_password:
        raise ValueError("Password must not be empty.")
    try:
        return _password_hasher.hash(plain_password)
    except HashingError as exc:
        raise AppError("Failed to hash password.") from exc


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _require_jwt_secret(settings: Settings) -> str:
    secret = settings.JWT_SECRET_KEY.get_secret_value().strip()
    if not secret:
        raise AppError("JWT signing secret is not configured.")
    return secret


def _create_token(
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: RoleType,
    token_type: TokenType,
    expires_delta: timedelta,
    settings: Settings,
) -> str:
    secret = _require_jwt_secret(settings)
    now = datetime.now(UTC)
    exp = now + expires_delta
    payload: dict[str, object] = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
        "role": role,
        "type": token_type,
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=settings.JWT_ALGORITHM)


def create_access_token(
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: RoleType,
    settings: Settings | None = None,
) -> str:
    """Create a short-lived JWT access token (default 15 minutes)."""
    active_settings = settings or get_settings()
    return _create_token(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        token_type="access",
        expires_delta=timedelta(minutes=active_settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
        settings=active_settings,
    )


def create_refresh_token(
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: RoleType,
    settings: Settings | None = None,
) -> str:
    """Create a longer-lived JWT refresh token (default 7 days)."""
    active_settings = settings or get_settings()
    return _create_token(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        token_type="refresh",
        expires_delta=timedelta(days=active_settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS),
        settings=active_settings,
    )


def decode_token(
    token: str,
    *,
    expected_type: TokenType,
    settings: Settings | None = None,
) -> TokenPayload:
    """Decode and validate a JWT access or refresh token."""
    active_settings = settings or get_settings()
    secret = _require_jwt_secret(active_settings)

    try:
        raw_claims = jwt.decode(
            token,
            secret,
            algorithms=[active_settings.JWT_ALGORITHM],
            options={"require": ["sub", "tenant_id", "role", "type", "jti", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Authentication token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid authentication token.") from exc

    token_type = raw_claims.get("type")
    if token_type != expected_type:
        raise UnauthorizedError("Invalid token type.")

    role = raw_claims.get("role")
    if not isinstance(role, str) or role not in _VALID_ROLES:
        raise UnauthorizedError("Invalid token role claim.")

    try:
        user_id = uuid.UUID(str(raw_claims["sub"]))
        tenant_id = uuid.UUID(str(raw_claims["tenant_id"]))
        jti = uuid.UUID(str(raw_claims["jti"]))
        exp_ts = int(raw_claims["exp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise UnauthorizedError("Malformed token claims.") from exc

    typed_role: RoleType = role  # type: ignore[assignment]
    return TokenPayload(
        user_id=user_id,
        tenant_id=tenant_id,
        role=typed_role,
        token_type=expected_type,
        jti=jti,
        exp=datetime.fromtimestamp(exp_ts, tz=UTC),
    )
