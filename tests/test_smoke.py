"""Smoke tests verifying Python 3.12+ environment and test runner health."""

from __future__ import annotations

import importlib
import sys


def test_python_version_is_3_12_or_higher() -> None:
    """Verify runtime satisfies the minimum Python 3.12 requirement."""
    assert sys.version_info >= (3, 12), f"Expected Python >= 3.12, got {sys.version}"


def test_package_skeletons_importable() -> None:
    """Verify core backend package skeletons are importable."""
    api_pkg = importlib.import_module("apps.api")
    worker_pkg = importlib.import_module("apps.worker")
    assert api_pkg is not None
    assert worker_pkg is not None


async def test_async_runner_health(test_environment: str) -> None:
    """Verify pytest-asyncio auto mode and shared fixture wiring."""
    assert test_environment == "test"
