"""RBAC dependency and multi-tenant isolation integration tests."""

from __future__ import annotations

import json
import logging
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
from apps.api.core.logging import JsonFormatter
from apps.api.core.security import decode_token
from apps.api.db.session import get_db_session
from apps.api.main import create_app
from apps.api.models.audit_log import AuditLog
from apps.api.models.user import User

_TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-bytes-long"


def _test_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        LOG_LEVEL="INFO",
        JWT_SECRET_KEY=SecretStr(_TEST_JWT_SECRET),
        JWT_ALGORITHM="HS256",
        JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15,
        JWT_REFRESH_TOKEN_EXPIRE_DAYS=7,
    )


def _make_test_app(db_session: AsyncSession, settings: Settings | None = None) -> FastAPI:
    app = create_app(settings or _test_settings())

    async def _override_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db_session] = _override_db
    return app


async def _register_tenant(
    client: AsyncClient,
    *,
    email: str,
    tenant_name: str,
    full_name: str = "Tenant Admin",
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "full_name": full_name,
            "tenant_name": tenant_name,
        },
    )
    assert resp.status_code == 201
    data: dict[str, str] = resp.json()
    return data


async def _login_user(
    client: AsyncClient,
    *,
    email: str,
    tenant_slug: str,
    password: str = "StrongPassword123!",
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password,
            "tenant_slug": tenant_slug,
        },
    )
    assert resp.status_code == 200
    data: dict[str, str] = resp.json()
    return data


async def test_protected_routes_reject_missing_invalid_expired_and_refresh_tokens(
    db_session: AsyncSession,
) -> None:
    """Missing, malformed, expired, non-Bearer, or refresh-as-access tokens return 401."""
    settings = _test_settings()
    app = _make_test_app(db_session, settings=settings)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg = await _register_tenant(
            client,
            email="admin@alpha-auth.io",
            tenant_name="Alpha Auth",
        )
        claims = decode_token(reg["access_token"], expected_type="access", settings=settings)

        missing = await client.get("/api/v1/tenants/current")
        assert missing.status_code == 401
        assert missing.json()["error_code"] == "UNAUTHORIZED"

        non_bearer = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": f"Basic {reg['access_token']}"},
        )
        assert non_bearer.status_code == 401

        malformed = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": "Bearer not-a-valid-jwt"},
        )
        assert malformed.status_code == 401

        refresh_as_access = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": f"Bearer {reg['refresh_token']}"},
        )
        assert refresh_as_access.status_code == 401

        expired_token = jwt.encode(
            {
                "sub": str(claims.user_id),
                "tenant_id": str(claims.tenant_id),
                "role": "admin",
                "type": "access",
                "jti": str(uuid.uuid4()),
                "iat": int((datetime.now(UTC) - timedelta(minutes=30)).timestamp()),
                "exp": int((datetime.now(UTC) - timedelta(minutes=5)).timestamp()),
            },
            _TEST_JWT_SECRET,
            algorithm="HS256",
        )
        expired_resp = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert expired_resp.status_code == 401

        forged_token = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "tenant_id": str(claims.tenant_id),
                "role": "admin",
                "type": "access",
                "jti": str(uuid.uuid4()),
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=15)).timestamp()),
            },
            "wrong-signing-secret-0000000000000000",
            algorithm="HS256",
        )
        forged_resp = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": f"Bearer {forged_token}"},
        )
        assert forged_resp.status_code == 401


async def test_inactive_user_rejected_with_403(db_session: AsyncSession) -> None:
    """Deactivating a user in PostgreSQL immediately blocks their active access token."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reg = await _register_tenant(
            client,
            email="inactive@gamma.io",
            tenant_name="Gamma Org",
        )
        user = (
            await db_session.execute(select(User).where(User.email == "inactive@gamma.io"))
        ).scalar_one()
        user.is_active = False
        await db_session.commit()

        resp = await client.get(
            "/api/v1/tenants/current",
            headers={"Authorization": f"Bearer {reg['access_token']}"},
        )
        assert resp.status_code == 403
        assert resp.json()["error_code"] == "FORBIDDEN"


async def test_rbac_matrix_member_and_viewer_denied_admin_endpoints(
    db_session: AsyncSession,
) -> None:
    """viewer and member can read /current (200) but receive 403 on all admin-only routes."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        admin_auth = await _register_tenant(
            client,
            email="admin@rbac.io",
            tenant_name="RBAC Corp",
        )
        admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

        member_invite = await client.post(
            "/api/v1/tenants/members",
            headers=admin_headers,
            json={
                "email": "member@rbac.io",
                "full_name": "Mary Member",
                "password": "StrongPassword123!",
                "role": "member",
            },
        )
        assert member_invite.status_code == 201
        member_id = member_invite.json()["user_id"]

        viewer_invite = await client.post(
            "/api/v1/tenants/members",
            headers=admin_headers,
            json={
                "email": "viewer@rbac.io",
                "full_name": "Vic Viewer",
                "password": "StrongPassword123!",
                "role": "viewer",
            },
        )
        assert viewer_invite.status_code == 201

        member_auth = await _login_user(client, email="member@rbac.io", tenant_slug="rbac-corp")
        viewer_auth = await _login_user(client, email="viewer@rbac.io", tenant_slug="rbac-corp")

        for role_name, token in (
            ("member", member_auth["access_token"]),
            ("viewer", viewer_auth["access_token"]),
        ):
            headers = {"Authorization": f"Bearer {token}"}

            current_resp = await client.get("/api/v1/tenants/current", headers=headers)
            assert current_resp.status_code == 200
            assert current_resp.json()["current_role"] == role_name

            list_resp = await client.get("/api/v1/tenants/members", headers=headers)
            assert list_resp.status_code == 200
            list_payload = list_resp.json()
            assert list_payload["total"] == 3
            assert {item["tenant_id"] for item in list_payload["items"]} == {
                admin_auth["tenant_id"]
            }
            assert all(
                "password" not in item and "password_hash" not in item
                for item in list_payload["items"]
            )

            invite_resp = await client.post(
                "/api/v1/tenants/members",
                headers=headers,
                json={
                    "email": f"blocked-{role_name}@rbac.io",
                    "full_name": "Blocked User",
                    "password": "StrongPassword123!",
                    "role": "viewer",
                },
            )
            assert invite_resp.status_code == 403

            patch_resp = await client.patch(
                f"/api/v1/tenants/members/{member_id}",
                headers=headers,
                json={"role": "admin"},
            )
            assert patch_resp.status_code == 403

            delete_resp = await client.delete(
                f"/api/v1/tenants/members/{member_id}",
                headers=headers,
            )
            assert delete_resp.status_code == 403


async def test_cross_tenant_isolation_blocks_read_mutate_and_client_tenant_override(
    db_session: AsyncSession,
) -> None:
    """Tenant A admin cannot view or mutate Tenant B resources or override tenant_id."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tenant_a = await _register_tenant(
            client,
            email="admin@tenanta-iso.io",
            tenant_name="Tenant A Iso",
        )
        tenant_b = await _register_tenant(
            client,
            email="admin@tenantb-iso.io",
            tenant_name="Tenant B Iso",
        )

        headers_a = {"Authorization": f"Bearer {tenant_a['access_token']}"}
        headers_b = {"Authorization": f"Bearer {tenant_b['access_token']}"}

        b_members = await client.get("/api/v1/tenants/members", headers=headers_b)
        assert b_members.status_code == 200
        b_admin_user_id = b_members.json()["items"][0]["user_id"]

        # Client-supplied X-Tenant-ID header and ?tenant_id= query param must be ignored.
        spoof_current = await client.get(
            f"/api/v1/tenants/current?tenant_id={tenant_b['tenant_id']}",
            headers={**headers_a, "X-Tenant-ID": tenant_b["tenant_id"]},
        )
        assert spoof_current.status_code == 200
        assert spoof_current.json()["id"] == tenant_a["tenant_id"]

        spoof_members = await client.get(
            f"/api/v1/tenants/members?tenant_id={tenant_b['tenant_id']}",
            headers={**headers_a, "X-Tenant-ID": tenant_b["tenant_id"]},
        )
        assert spoof_members.status_code == 200
        returned_tenant_ids = {item["tenant_id"] for item in spoof_members.json()["items"]}
        assert returned_tenant_ids == {tenant_a["tenant_id"]}
        assert all(item["user_id"] != b_admin_user_id for item in spoof_members.json()["items"])

        # Client-supplied tenant_id in request body is rejected by extra="forbid".
        spoof_body = await client.post(
            "/api/v1/tenants/members",
            headers=headers_a,
            json={
                "email": "intruder@tenanta-iso.io",
                "full_name": "Intruder",
                "password": "StrongPassword123!",
                "role": "admin",
                "tenant_id": tenant_b["tenant_id"],
            },
        )
        assert spoof_body.status_code == 422

        # Tenant A admin cannot update or delete Tenant B's user membership.
        cross_patch = await client.patch(
            f"/api/v1/tenants/members/{b_admin_user_id}",
            headers=headers_a,
            json={"role": "viewer"},
        )
        assert cross_patch.status_code == 404
        assert cross_patch.json()["error_code"] == "NOT_FOUND"

        cross_delete = await client.delete(
            f"/api/v1/tenants/members/{b_admin_user_id}",
            headers=headers_a,
        )
        assert cross_delete.status_code == 404

        # Verify Tenant B's admin is still intact and still an admin.
        b_verify = await client.get("/api/v1/tenants/current", headers=headers_b)
        assert b_verify.status_code == 200
        assert b_verify.json()["current_role"] == "admin"


async def test_admin_membership_lifecycle_live_role_check_and_audit_logs(
    db_session: AsyncSession,
) -> None:
    """Admin can invite, promote/demote (enforced live in DB), remove, and emit audit/JSON logs."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    captured_lines: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_lines.append(self.format(record))

    capture_handler = _CaptureHandler()
    capture_handler.setFormatter(JsonFormatter(service="api"))
    service_logger = logging.getLogger("apps.api.services.tenant_service")
    service_logger.disabled = False
    service_logger.setLevel(logging.INFO)
    service_logger.addHandler(capture_handler)

    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            admin_auth = await _register_tenant(
                client,
                email="owner@lifecycle.io",
                tenant_name="Lifecycle Org",
            )
            admin_headers = {
                "Authorization": f"Bearer {admin_auth['access_token']}",
                "X-Request-ID": "req-rbac-lifecycle-001",
            }

            invited = await client.post(
                "/api/v1/tenants/members",
                headers=admin_headers,
                json={
                    "email": "user@lifecycle.io",
                    "full_name": "Lia Lifecycle",
                    "password": "StrongPassword123!",
                    "role": "viewer",
                },
            )
            assert invited.status_code == 201
            target_user_id = invited.json()["user_id"]

            user_auth = await _login_user(
                client,
                email="user@lifecycle.io",
                tenant_slug="lifecycle-org",
            )
            user_headers = {"Authorization": f"Bearer {user_auth['access_token']}"}

            # Initially viewer -> 403 on admin mutation route.
            denied_resp = await client.post(
                "/api/v1/tenants/members",
                headers=user_headers,
                json={
                    "email": "blocked-by-viewer@lifecycle.io",
                    "full_name": "Blocked User",
                    "password": "StrongPassword123!",
                    "role": "member",
                },
            )
            assert denied_resp.status_code == 403

            # Promote to admin -> existing token immediately gains admin access via live DB check.
            promoted = await client.patch(
                f"/api/v1/tenants/members/{target_user_id}",
                headers=admin_headers,
                json={"role": "admin"},
            )
            assert promoted.status_code == 200
            assert promoted.json()["role"] == "admin"

            promote_self_check = await client.patch(
                f"/api/v1/tenants/members/{target_user_id}",
                headers=user_headers,
                json={"role": "admin"},
            )
            assert promote_self_check.status_code == 200

            # Cannot remove or demote the last admin when only one admin remains.
            remove_user = await client.delete(
                f"/api/v1/tenants/members/{target_user_id}",
                headers=admin_headers,
            )
            assert remove_user.status_code == 204

            # Removed user's existing token is immediately rejected with 401.
            revoked_resp = await client.get("/api/v1/tenants/current", headers=user_headers)
            assert revoked_resp.status_code == 401

            admin_claims = decode_token(
                admin_auth["access_token"],
                expected_type="access",
                settings=_test_settings(),
            )
            demote_last_admin = await client.patch(
                f"/api/v1/tenants/members/{admin_claims.user_id}",
                headers=admin_headers,
                json={"role": "member"},
            )
            assert demote_last_admin.status_code == 409
            assert demote_last_admin.json()["error_code"] == "CONFLICT"

            audit_rows = (
                (
                    await db_session.execute(
                        select(AuditLog)
                        .where(AuditLog.tenant_id == admin_claims.tenant_id)
                        .order_by(AuditLog.created_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert {row.action for row in audit_rows} == {
                "member_invited",
                "member_role_updated",
                "member_removed",
            }
            assert len(audit_rows) == 4
    finally:
        service_logger.removeHandler(capture_handler)

    # Verify structured JSON logs include request_id, tenant_id, and user_id.
    formatted_logs = [json.loads(line) for line in captured_lines]
    invited_logs = [
        entry
        for entry in formatted_logs
        if entry.get("event") == "tenant_member_invited"
        and entry.get("request_id") == "req-rbac-lifecycle-001"
    ]
    assert len(invited_logs) == 1
    assert invited_logs[0]["tenant_id"] == admin_auth["tenant_id"]
    assert invited_logs[0]["user_id"] is not None


async def test_admin_provisions_member_who_logs_in_and_fetches_auth_me(
    db_session: AsyncSession,
) -> None:
    """Admin-provisioned team member can log in via /auth/login and inspect /auth/me."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        admin_auth = await _register_tenant(
            client,
            email="founder@acme-team.io",
            tenant_name="Acme Team",
        )
        admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

        created = await client.post(
            "/api/v1/tenants/members",
            headers=admin_headers,
            json={
                "email": "employee@acme-team.io",
                "full_name": "Elena Employee",
                "password": "TempPassword123!",
                "role": "member",
            },
        )
        assert created.status_code == 201
        created_data = created.json()
        assert created_data["email"] == "employee@acme-team.io"
        assert created_data["full_name"] == "Elena Employee"
        assert created_data["role"] == "member"
        assert created_data["tenant_id"] == admin_auth["tenant_id"]
        assert created_data["is_active"] is True
        assert "password" not in created_data
        assert "password_hash" not in created_data

        # Employee logs in without needing to know tenant_slug upfront.
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "employee@acme-team.io",
                "password": "TempPassword123!",
            },
        )
        assert login_resp.status_code == 200
        login_data = login_resp.json()
        assert login_data["tenant_id"] == admin_auth["tenant_id"]
        assert login_data["role"] == "member"

        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_data['access_token']}"},
        )
        assert me_resp.status_code == 200
        me_data = me_resp.json()
        assert me_data["email"] == "employee@acme-team.io"
        assert me_data["tenant_id"] == admin_auth["tenant_id"]
        assert me_data["tenant_slug"] == "acme-team"
        assert me_data["role"] == "member"
        assert len(me_data["memberships"]) == 1


async def test_existing_user_added_to_second_tenant_without_leakage_and_last_admin_delete_blocked(
    db_session: AsyncSession,
) -> None:
    """Existing user joins a second tenant without leakage; last admin delete blocked."""
    app = _make_test_app(db_session)
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tenant_a = await _register_tenant(
            client,
            email="shared.user@alpha-multi.io",
            tenant_name="Alpha Multi",
            full_name="Shared User",
        )
        tenant_b = await _register_tenant(
            client,
            email="owner@beta-multi.io",
            tenant_name="Beta Multi",
            full_name="Beta Owner",
        )

        headers_a = {"Authorization": f"Bearer {tenant_a['access_token']}"}
        headers_b = {"Authorization": f"Bearer {tenant_b['access_token']}"}

        # Add an extra member solely to Tenant A to verify Tenant B never sees them.
        a_only = await client.post(
            "/api/v1/tenants/members",
            headers=headers_a,
            json={
                "email": "secret-a@alpha-multi.io",
                "full_name": "Alpha Secret Member",
                "password": "StrongPassword123!",
                "role": "viewer",
            },
        )
        assert a_only.status_code == 201

        # Tenant B admin adds the existing user from Tenant A into Tenant B.
        added_to_b = await client.post(
            "/api/v1/tenants/members",
            headers=headers_b,
            json={
                "email": "shared.user@alpha-multi.io",
                "role": "member",
            },
        )
        assert added_to_b.status_code == 201
        assert added_to_b.json()["tenant_id"] == tenant_b["tenant_id"]
        assert added_to_b.json()["role"] == "member"

        # Duplicate add to same tenant returns 409 Conflict.
        duplicate_add = await client.post(
            "/api/v1/tenants/members",
            headers=headers_b,
            json={
                "email": "shared.user@alpha-multi.io",
                "role": "viewer",
            },
        )
        assert duplicate_add.status_code == 409
        assert duplicate_add.json()["error_code"] == "CONFLICT"

        # Tenant B member directory contains only Tenant B members (no Tenant A leakage).
        b_members = await client.get("/api/v1/tenants/members", headers=headers_b)
        assert b_members.status_code == 200
        b_emails = {item["email"] for item in b_members.json()["items"]}
        assert b_emails == {"owner@beta-multi.io", "shared.user@alpha-multi.io"}
        assert "secret-a@alpha-multi.io" not in b_emails

        # Deleting the last active admin of Tenant A is rejected with 409 Conflict.
        a_me = await client.get("/api/v1/auth/me", headers=headers_a)
        assert a_me.status_code == 200
        a_admin_user_id = a_me.json()["user_id"]

        delete_last_admin = await client.delete(
            f"/api/v1/tenants/members/{a_admin_user_id}",
            headers=headers_a,
        )
        assert delete_last_admin.status_code == 409
        assert delete_last_admin.json()["error_code"] == "CONFLICT"
