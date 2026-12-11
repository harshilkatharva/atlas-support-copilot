"""Shared pytest configuration and fixtures for Atlas Support Copilot."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.config import reset_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
_TRUTHY_ENV_VALUES = {"1", "true", "yes", "on"}


def _load_dotenv_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ without overriding existing vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, raw_value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


def pytest_configure(config: pytest.Config) -> None:
    """Populate environment defaults from .env and refresh cached settings."""
    del config
    _load_dotenv_file(REPO_ROOT / ".env")
    reset_settings()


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
