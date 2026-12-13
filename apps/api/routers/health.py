"""Liveness (/healthz) and dependency-checked readiness (/readyz) endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated

import asyncpg  # type: ignore[import-untyped]
import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from apps.api.core.config import Settings, get_settings
from apps.api.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["health"])

DependencyChecker = Callable[[], Awaitable[bool]]


def _to_asyncpg_dsn(database_url: str) -> str:
    """Convert SQLAlchemy asyncpg URL scheme to a raw asyncpg DSN."""
    if database_url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+asyncpg://")
    return database_url


async def check_postgres_ready(settings: Settings) -> bool:
    """Verify PostgreSQL connectivity via SELECT 1 within configured timeout."""
    conn: asyncpg.Connection | None = None
    try:
        dsn = _to_asyncpg_dsn(settings.effective_database_url)
        conn = await asyncio.wait_for(
            asyncpg.connect(dsn=dsn, timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS),
            timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS,
        )
        if conn is None:
            return False
        result = await asyncio.wait_for(
            conn.fetchval("SELECT 1"),
            timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS,
        )
        return bool(result == 1)
    except Exception as exc:
        logger.warning(
            "readiness_check_failed",
            extra={
                "event": "readiness_check_failed",
                "dependency": "postgres",
                "error_type": type(exc).__name__,
            },
        )
        return False
    finally:
        if conn is not None:
            await conn.close()


async def check_redis_ready(settings: Settings) -> bool:
    """Verify Redis connectivity via PING within configured timeout."""
    client: redis_async.Redis | None = None
    try:
        client = redis_async.from_url(  # type: ignore[no-untyped-call]
            settings.effective_redis_url,
            socket_connect_timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS,
            socket_timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS,
        )
        pong = await asyncio.wait_for(
            client.ping(),
            timeout=settings.HEALTHCHECK_TIMEOUT_SECONDS,
        )
        return bool(pong)
    except Exception as exc:
        logger.warning(
            "readiness_check_failed",
            extra={
                "event": "readiness_check_failed",
                "dependency": "redis",
                "error_type": type(exc).__name__,
            },
        )
        return False
    finally:
        if client is not None:
            await client.aclose()


def get_postgres_checker(
    settings: Annotated[Settings, Depends(get_settings)],
) -> DependencyChecker:
    """Dependency provider for the PostgreSQL readiness check."""

    async def _check() -> bool:
        return await check_postgres_ready(settings)

    return _check


def get_redis_checker(
    settings: Annotated[Settings, Depends(get_settings)],
) -> DependencyChecker:
    """Dependency provider for the Redis readiness check."""

    async def _check() -> bool:
        return await check_redis_ready(settings)

    return _check


@router.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    """Fast process liveness probe."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(
    postgres_checker: Annotated[DependencyChecker, Depends(get_postgres_checker)],
    redis_checker: Annotated[DependencyChecker, Depends(get_redis_checker)],
) -> JSONResponse:
    """Readiness probe verifying PostgreSQL (SELECT 1) and Redis (PING)."""
    postgres_ok, redis_ok = await asyncio.gather(
        postgres_checker(),
        redis_checker(),
    )
    all_ready = postgres_ok and redis_ok
    payload = {
        "status": "ready" if all_ready else "not_ready",
        "postgres": "ok" if postgres_ok else "error",
        "redis": "ok" if redis_ok else "error",
    }
    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload,
    )
