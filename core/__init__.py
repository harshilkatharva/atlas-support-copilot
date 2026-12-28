"""Shared core configuration and utilities for Atlas Support Copilot."""

from .config import Settings, get_settings, reset_settings
from .db import extract_role_from_dsn, grant_runtime_role_privileges

__all__ = [
    "Settings",
    "extract_role_from_dsn",
    "get_settings",
    "grant_runtime_role_privileges",
    "reset_settings",
]
