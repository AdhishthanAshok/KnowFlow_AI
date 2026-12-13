"""Shared pytest configuration and isolated PostgreSQL test fixtures."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import asyncpg  # type: ignore[import-untyped]
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from apps.api.core.config import get_settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEST_DATABASE_URL = (
    "postgresql+asyncpg://knowflow:knowflow_dev_password@localhost:5432/knowflow_test"
)


@pytest.fixture(scope="session")
def test_environment() -> str:
    """Return the active test environment identifier."""
    return "test"


def _resolve_test_database_url() -> str:
    """Resolve an isolated test database URL and refuse non-test database names."""
    env_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if env_url:
        url = env_url
    else:
        settings = get_settings()
        if settings.TEST_DATABASE_URL is not None:
            configured = settings.TEST_DATABASE_URL.get_secret_value().strip()
            url = configured or DEFAULT_TEST_DATABASE_URL
        else:
            url = DEFAULT_TEST_DATABASE_URL

    db_name = urlparse(url).path.lstrip("/")
    if not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run DB tests against non-test database '{db_name}'. "
            "TEST_DATABASE_URL must target a *_test database."
        )
    return url


async def _ensure_database_exists(database_url: str) -> None:
    """Create the target *_test database if it does not already exist."""
    raw_dsn = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(raw_dsn)
    target_db = parsed.path.lstrip("/")
    admin_dsn = urlunparse(parsed._replace(path="/postgres"))

    conn = await asyncpg.connect(dsn=admin_dsn)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            target_db,
        )
        if not exists:
            safe_ident = target_db.replace('"', '""')
            await conn.execute(f'CREATE DATABASE "{safe_ident}"')
    finally:
        await conn.close()


def make_alembic_config(database_url: str) -> Config:
    """Build an Alembic Config pointing at the project's alembic.ini and given DB URL."""
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "apps" / "api" / "migrations"))
    # Escape '%' for configparser BasicInterpolation when URL-encoded credentials are present.
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Return the validated isolated test database URL."""
    return _resolve_test_database_url()


@pytest.fixture(scope="session")
def migrated_test_db(test_database_url: str) -> str:
    """Ensure the isolated test database exists and is migrated to Alembic head."""
    asyncio.run(_ensure_database_exists(test_database_url))
    command.upgrade(make_alembic_config(test_database_url), "head")
    return test_database_url


@pytest.fixture
async def db_session(migrated_test_db: str) -> AsyncGenerator[AsyncSession, None]:
    """Yield an AsyncSession wrapped in an outer transaction that always rolls back."""
    engine = create_async_engine(migrated_test_db, poolclass=NullPool)
    async with engine.connect() as conn:
        outer_tx = await conn.begin()
        session = AsyncSession(
            bind=conn,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        )
        try:
            yield session
        finally:
            await session.close()
            await outer_tx.rollback()
            await engine.dispose()
