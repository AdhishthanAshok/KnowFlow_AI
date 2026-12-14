"""Integration and unit tests for /api/v1/auth/* and security utilities."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.config import Settings
from apps.api.core.security import decode_token, hash_password, verify_password
from apps.api.db.session import get_db_session
from apps.api.main import create_app
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User

_TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-bytes-long"


def _auth_test_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        LOG_LEVEL="INFO",
        JWT_SECRET_KEY=SecretStr(_TEST_JWT_SECRET),
        JWT_ALGORITHM="HS256",
        JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15,
        JWT_REFRESH_TOKEN_EXPIRE_DAYS=7,
    )


def _make_test_app(db_session: AsyncSession, settings: Settings | None = None) -> FastAPI:
    app = create_app(settings or _auth_test_settings())

    async def _override_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db_session] = _override_db
    return app


def test_password_hashing_and_verification() -> None:
    """Argon2 password hashing verifies matching passwords and rejects invalid ones."""
    hashed = hash_password("StrongPassword123!")
    assert hashed != "StrongPassword123!"
    assert verify_password("StrongPassword123!", hashed) is True
    assert verify_password("WrongPassword123!", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password("StrongPassword123!", "not-a-valid-hash") is False


async def test_register_creates_tenant_user_admin_membership_atomically(
    db_session: AsyncSession,
) -> None:
    """POST /api/v1/auth/register creates tenant, user, and admin membership atomically."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "Admin@Acme.io",
                "password": "StrongPassword123!",
                "full_name": "Alice Admin",
                "tenant_name": "Acme Corp",
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["role"] == "admin"
    tenant_id = uuid.UUID(body["tenant_id"])

    access_claims = decode_token(
        body["access_token"],
        expected_type="access",
        settings=_auth_test_settings(),
    )
    assert access_claims.tenant_id == tenant_id
    assert access_claims.role == "admin"

    tenant = (await db_session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    assert tenant.slug == "acme-corp"
    assert tenant.name == "Acme Corp"

    user = (
        await db_session.execute(select(User).where(User.email == "admin@acme.io"))
    ).scalar_one()
    assert user.id == access_claims.user_id

    membership = (
        await db_session.execute(
            select(Membership).where(
                Membership.tenant_id == tenant.id,
                Membership.user_id == user.id,
            )
        )
    ).scalar_one()
    assert membership.role == "admin"


async def test_register_rejects_duplicate_email_and_slug_without_partial_rows(
    db_session: AsyncSession,
) -> None:
    """Duplicate email or tenant slug returns 409 and leaves no orphaned tenant."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "owner@alpha.io",
                "password": "StrongPassword123!",
                "full_name": "Alpha Owner",
                "tenant_name": "Alpha Org",
            },
        )
        assert first.status_code == 201

        dup_email = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "owner@alpha.io",
                "password": "StrongPassword123!",
                "full_name": "Other User",
                "tenant_name": "Beta Org",
            },
        )
        assert dup_email.status_code == 409
        assert dup_email.json()["error_code"] == "CONFLICT"

        beta_tenant = (
            await db_session.execute(select(Tenant).where(Tenant.slug == "beta-org"))
        ).scalar_one_or_none()
        assert beta_tenant is None

        dup_slug = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "second@alpha.io",
                "password": "StrongPassword123!",
                "full_name": "Second User",
                "tenant_name": "Alpha Org",
            },
        )
        assert dup_slug.status_code == 409
        assert dup_slug.json()["error_code"] == "CONFLICT"


async def test_login_success_and_rejection_cases(db_session: AsyncSession) -> None:
    """POST /api/v1/auth/login validates password, active flag, and tenant_slug membership."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg_a = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "alice@tenanta.io",
                "password": "StrongPassword123!",
                "full_name": "Alice A",
                "tenant_name": "Tenant A",
            },
        )
        assert reg_a.status_code == 201

        reg_b = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "bob@tenantb.io",
                "password": "StrongPassword123!",
                "full_name": "Bob B",
                "tenant_name": "Tenant B",
            },
        )
        assert reg_b.status_code == 201

        ok_login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "alice@tenanta.io",
                "password": "StrongPassword123!",
                "tenant_slug": "tenant-a",
            },
        )
        assert ok_login.status_code == 200
        assert ok_login.json()["tenant_id"] == reg_a.json()["tenant_id"]
        assert ok_login.json()["role"] == "admin"

        bad_pw = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "alice@tenanta.io",
                "password": "WrongPassword!",
                "tenant_slug": "tenant-a",
            },
        )
        assert bad_pw.status_code == 401

        wrong_slug = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "alice@tenanta.io",
                "password": "StrongPassword123!",
                "tenant_slug": "nonexistent-tenant",
            },
        )
        assert wrong_slug.status_code == 401

        non_member = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "alice@tenanta.io",
                "password": "StrongPassword123!",
                "tenant_slug": "tenant-b",
            },
        )
        assert non_member.status_code == 401

        alice = (
            await db_session.execute(select(User).where(User.email == "alice@tenanta.io"))
        ).scalar_one()
        alice.is_active = False
        await db_session.commit()

        inactive_login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "alice@tenanta.io",
                "password": "StrongPassword123!",
                "tenant_slug": "tenant-a",
            },
        )
        assert inactive_login.status_code == 403


async def test_refresh_issues_new_access_token_and_rejects_invalid_tokens(
    db_session: AsyncSession,
) -> None:
    """POST /api/v1/auth/refresh issues fresh tokens and rejects access/invalid tokens."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "refresher@acme.io",
                "password": "StrongPassword123!",
                "full_name": "Refresher",
                "tenant_name": "Refresh Org",
            },
        )
        assert reg.status_code == 201
        tokens = reg.json()

        refreshed = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tokens["refresh_token"]},
        )
        assert refreshed.status_code == 200
        refreshed_body = refreshed.json()
        assert refreshed_body["tenant_id"] == tokens["tenant_id"]
        assert refreshed_body["role"] == "admin"
        assert refreshed_body["access_token"] != tokens["access_token"]

        access_as_refresh = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tokens["access_token"]},
        )
        assert access_as_refresh.status_code == 401

        bad_token = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": "not.a.valid.jwt"},
        )
        assert bad_token.status_code == 401


async def test_me_returns_profile_and_rejects_missing_invalid_or_expired_tokens(
    db_session: AsyncSession,
) -> None:
    """GET /api/v1/auth/me returns active user/tenant profile and enforces valid access JWT."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "me@acme.io",
                "password": "StrongPassword123!",
                "full_name": "Me User",
                "tenant_name": "Me Org",
            },
        )
        assert reg.status_code == 201
        tokens = reg.json()

        me_ok = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert me_ok.status_code == 200
        assert me_ok.json() == {
            "user_id": str(
                decode_token(
                    tokens["access_token"],
                    expected_type="access",
                    settings=_auth_test_settings(),
                ).user_id
            ),
            "email": "me@acme.io",
            "full_name": "Me User",
            "tenant_id": tokens["tenant_id"],
            "tenant_slug": "me-org",
            "tenant_name": "Me Org",
            "role": "admin",
            "memberships": [
                {
                    "tenant_id": tokens["tenant_id"],
                    "tenant_slug": "me-org",
                    "tenant_name": "Me Org",
                    "role": "admin",
                }
            ],
        }

        me_missing = await client.get("/api/v1/auth/me")
        assert me_missing.status_code == 401

        me_invalid = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        assert me_invalid.status_code == 401

        me_refresh_as_access = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
        )
        assert me_refresh_as_access.status_code == 401

        expired_token = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "tenant_id": tokens["tenant_id"],
                "role": "admin",
                "type": "access",
                "jti": str(uuid.uuid4()),
                "iat": int((datetime.now(UTC) - timedelta(hours=2)).timestamp()),
                "exp": int((datetime.now(UTC) - timedelta(hours=1)).timestamp()),
            },
            _TEST_JWT_SECRET,
            algorithm="HS256",
        )
        me_expired = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert me_expired.status_code == 401
        assert me_expired.json()["error_code"] == "UNAUTHORIZED"


async def test_user_centric_login_without_tenant_slug_and_multi_membership_switching(
    db_session: AsyncSession,
) -> None:
    """Users can log in with email+password only and switch between authorized workspaces."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg_a = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "multi@acme.io",
                "password": "StrongPassword123!",
                "full_name": "Multi User",
                "tenant_name": "Primary Workspace",
            },
        )
        assert reg_a.status_code == 201
        primary_tokens = reg_a.json()

        # Single-membership login without tenant_slug
        direct_login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "multi@acme.io",
                "password": "StrongPassword123!",
            },
        )
        assert direct_login.status_code == 200
        assert direct_login.json()["tenant_id"] == primary_tokens["tenant_id"]
        assert direct_login.json()["role"] == "admin"

        # Create a second workspace and an unrelated third workspace
        reg_b = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "owner-b@beta.io",
                "password": "StrongPassword123!",
                "full_name": "Owner B",
                "tenant_name": "Secondary Workspace",
            },
        )
        assert reg_b.status_code == 201
        secondary_tenant_id = uuid.UUID(reg_b.json()["tenant_id"])

        reg_c = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "owner-c@gamma.io",
                "password": "StrongPassword123!",
                "full_name": "Owner C",
                "tenant_name": "Restricted Workspace",
            },
        )
        assert reg_c.status_code == 201
        restricted_tenant_id = reg_c.json()["tenant_id"]

        multi_user = (
            await db_session.execute(select(User).where(User.email == "multi@acme.io"))
        ).scalar_one()
        db_session.add(
            Membership(
                tenant_id=secondary_tenant_id,
                user_id=multi_user.id,
                role="viewer",
            )
        )
        await db_session.commit()

        # Multi-membership login without tenant_slug selects primary/earliest workspace
        default_login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "multi@acme.io",
                "password": "StrongPassword123!",
            },
        )
        assert default_login.status_code == 200
        assert default_login.json()["tenant_id"] == primary_tokens["tenant_id"]
        assert default_login.json()["role"] == "admin"

        # Explicit tenant_id login selects the secondary workspace and its viewer role
        explicit_id_login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "multi@acme.io",
                "password": "StrongPassword123!",
                "tenant_id": str(secondary_tenant_id),
            },
        )
        assert explicit_id_login.status_code == 200
        assert explicit_id_login.json()["tenant_id"] == str(secondary_tenant_id)
        assert explicit_id_login.json()["role"] == "viewer"

        # /me lists both memberships
        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {default_login.json()['access_token']}"},
        )
        assert me_resp.status_code == 200
        me_data = me_resp.json()
        assert len(me_data["memberships"]) == 2
        assert {m["tenant_slug"] for m in me_data["memberships"]} == {
            "primary-workspace",
            "secondary-workspace",
        }

        # Switch from primary (admin) -> secondary (viewer)
        switched = await client.post(
            "/api/v1/auth/switch-tenant",
            headers={"Authorization": f"Bearer {default_login.json()['access_token']}"},
            json={"tenant_id": str(secondary_tenant_id)},
        )
        assert switched.status_code == 200
        switched_body = switched.json()
        assert switched_body["tenant_id"] == str(secondary_tenant_id)
        assert switched_body["role"] == "viewer"

        # Verify /me reflects switched workspace
        me_after_switch = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {switched_body['access_token']}"},
        )
        assert me_after_switch.status_code == 200
        assert me_after_switch.json()["tenant_slug"] == "secondary-workspace"
        assert me_after_switch.json()["role"] == "viewer"

        # Cross-tenant switch to unauthorized workspace is blocked (403)
        forbidden_switch = await client.post(
            "/api/v1/auth/switch-tenant",
            headers={"Authorization": f"Bearer {default_login.json()['access_token']}"},
            json={"tenant_id": restricted_tenant_id},
        )
        assert forbidden_switch.status_code == 403

        # Unauthenticated switch is blocked (401)
        unauth_switch = await client.post(
            "/api/v1/auth/switch-tenant",
            json={"tenant_slug": "secondary-workspace"},
        )
        assert unauth_switch.status_code == 401


async def test_login_without_memberships_is_rejected(db_session: AsyncSession) -> None:
    """User with zero active memberships cannot log in."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    orphan = User(
        email="orphan@acme.io",
        password_hash=hash_password("StrongPassword123!"),
        full_name="Orphan User",
        is_active=True,
    )
    db_session.add(orphan)
    await db_session.commit()

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "orphan@acme.io",
                "password": "StrongPassword123!",
            },
        )
        assert resp.status_code == 401
