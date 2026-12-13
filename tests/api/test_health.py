"""Tests for settings, structured JSON logging, domain error handling, and health probes."""

from __future__ import annotations

import io
import json
import logging
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError

from apps.api.core.config import Settings
from apps.api.core.exceptions import ForbiddenError, NotFoundError
from apps.api.core.logging import (
    JsonFormatter,
    clear_log_context,
    set_log_context,
)
from apps.api.main import create_app
from apps.api.routers.health import (
    check_postgres_ready,
    check_redis_ready,
    get_postgres_checker,
    get_redis_checker,
)


def _test_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        LOG_LEVEL="INFO",
        HEALTHCHECK_TIMEOUT_SECONDS=0.2,
    )


async def test_healthz_returns_ok_and_request_id() -> None:
    """GET /healthz returns 200 OK and echoes or generates X-Request-ID."""
    app = create_app(_test_settings())
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/healthz", headers={"X-Request-ID": "req-health-123"})
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        assert resp.headers["X-Request-ID"] == "req-health-123"

        resp_auto = await client.get("/healthz")
        assert resp_auto.status_code == 200
        generated_id = resp_auto.headers["X-Request-ID"]
        assert uuid.UUID(generated_id)


@pytest.mark.parametrize(
    ("pg_up", "redis_up", "expected_status", "expected_body"),
    [
        (True, True, 200, {"status": "ready", "postgres": "ok", "redis": "ok"}),
        (False, True, 503, {"status": "not_ready", "postgres": "error", "redis": "ok"}),
        (True, False, 503, {"status": "not_ready", "postgres": "ok", "redis": "error"}),
        (False, False, 503, {"status": "not_ready", "postgres": "error", "redis": "error"}),
    ],
)
async def test_readyz_dependency_matrix(
    pg_up: bool,
    redis_up: bool,
    expected_status: int,
    expected_body: dict[str, str],
) -> None:
    """GET /readyz returns 200 when Postgres and Redis are healthy, else 503."""
    app = create_app(_test_settings())

    async def _pg() -> bool:
        return pg_up

    async def _redis() -> bool:
        return redis_up

    app.dependency_overrides[get_postgres_checker] = lambda: _pg
    app.dependency_overrides[get_redis_checker] = lambda: _redis

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/readyz")

    assert resp.status_code == expected_status
    assert resp.json() == expected_body


async def test_readiness_checkers_return_false_without_leaking_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unreachable Postgres/Redis return False and never log connection passwords."""
    settings = Settings(
        APP_ENV="test",
        POSTGRES_HOST="127.0.0.1",
        POSTGRES_PORT=59999,
        POSTGRES_PASSWORD=SecretStr("super_secret_pg_pw"),
        DATABASE_URL=None,
        REDIS_HOST="127.0.0.1",
        REDIS_PORT=59998,
        REDIS_URL=None,
        HEALTHCHECK_TIMEOUT_SECONDS=0.1,
    )
    with caplog.at_level(logging.WARNING):
        pg_ok = await check_postgres_ready(settings)
        redis_ok = await check_redis_ready(settings)

    assert pg_ok is False
    assert redis_ok is False
    assert "super_secret_pg_pw" not in caplog.text


async def test_domain_error_handler_returns_structured_json() -> None:
    """Domain AppError subclasses return consistent error_code, message, and request_id."""
    app = create_app(_test_settings())

    @app.get("/_test/not-found")
    async def _raise_not_found() -> None:
        raise NotFoundError("Document not found.")

    @app.get("/_test/forbidden")
    async def _raise_forbidden() -> None:
        raise ForbiddenError("Blocked token Bearer topsecret123")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp_404 = await client.get("/_test/not-found", headers={"X-Request-ID": "req-err-404"})
        assert resp_404.status_code == 404
        assert resp_404.json() == {
            "error_code": "NOT_FOUND",
            "message": "Document not found.",
            "request_id": "req-err-404",
        }

        resp_403 = await client.get("/_test/forbidden", headers={"X-Request-ID": "req-err-403"})
        assert resp_403.status_code == 403
        body_403 = resp_403.json()
        assert body_403["error_code"] == "FORBIDDEN"
        assert body_403["request_id"] == "req-err-403"
        assert "topsecret123" not in body_403["message"]
        assert "[REDACTED]" in body_403["message"]


def test_json_logger_fields_defaults_and_secret_redaction() -> None:
    """Logger emits single-line JSON with required fields, clean defaults, and redaction."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(service="api"))

    test_logger = logging.getLogger("knowflow.test.json")
    test_logger.handlers.clear()
    test_logger.addHandler(handler)
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False

    clear_log_context()
    test_logger.info("startup_check")

    set_log_context(
        request_id="req-1",
        tenant_id="tenant-1",
        user_id="user-1",
        job_id="job-1",
    )
    try:
        test_logger.info(
            "auth_attempt Bearer my.jwt.token postgresql+asyncpg://u:my_db_pw@db:5432/kf",
            extra={
                "event": "auth_attempt",
                "password": "raw-password-value",
                "api_key": "AIzaSyFakeGeminiKey1234567890123",
                "authorization": "Bearer secret-header",
                "document_payload": "sensitive doc text",
                "safe_count": 3,
            },
        )
    finally:
        clear_log_context()

    lines = stream.getvalue().strip().splitlines()
    assert len(lines) == 2

    first = json.loads(lines[0])
    assert first["event"] == "startup_check"
    assert first["service"] == "api"
    assert first["level"] == "INFO"
    assert first["request_id"] is None
    assert first["tenant_id"] is None
    assert first["user_id"] is None
    assert first["job_id"] is None
    assert "timestamp" in first

    second = json.loads(lines[1])
    assert second["request_id"] == "req-1"
    assert second["tenant_id"] == "tenant-1"
    assert second["user_id"] == "user-1"
    assert second["job_id"] == "job-1"
    assert second["event"] == "auth_attempt"
    assert second["password"] == "[REDACTED]"
    assert second["api_key"] == "[REDACTED]"
    assert second["authorization"] == "[REDACTED]"
    assert second["document_payload"] == "[REDACTED]"
    assert second["safe_count"] == 3
    assert "raw-password-value" not in lines[1]
    assert "AIzaSyFakeGeminiKey1234567890123" not in lines[1]


def test_settings_production_requires_jwt_secret() -> None:
    """Production environment rejects empty or placeholder JWT_SECRET_KEY."""
    with pytest.raises(ValidationError):
        Settings(APP_ENV="production", JWT_SECRET_KEY=SecretStr(""))

    with pytest.raises(ValidationError):
        Settings(
            APP_ENV="production",
            JWT_SECRET_KEY=SecretStr("replace-with-a-64-char-random-secret-for-local-dev-only"),
        )

    prod = Settings(APP_ENV="production", JWT_SECRET_KEY=SecretStr("a" * 64))
    assert prod.APP_ENV == "production"
