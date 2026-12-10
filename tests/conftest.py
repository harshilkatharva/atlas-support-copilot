"""Shared pytest configuration and fixtures for Atlas Support Copilot."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_TRUTHY_ENV_VALUES = {"1", "true", "yes", "on"}


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the repository root path."""
    return REPO_ROOT


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip integration tests unless INTEGRATION_TEST is enabled."""
    del config
    run_integration = os.getenv("INTEGRATION_TEST", "").strip().lower() in _TRUTHY_ENV_VALUES
    if run_integration:
        return

    skip_integration = pytest.mark.skip(
        reason="Integration tests are skipped unless INTEGRATION_TEST=1"
    )
    for item in items:
        is_in_integration_dir = "integration" in item.path.parts or "/integration" in str(
            item.path
        ).replace("\\", "/")
        if is_in_integration_dir or item.get_closest_marker("integration") is not None:
            item.add_marker(skip_integration)
