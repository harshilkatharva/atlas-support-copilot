"""Shared PostgreSQL utility helpers for role extraction and privilege grants."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import psycopg


def extract_role_from_dsn(dsn: str) -> str | None:
    """Return the PostgreSQL role/username from a connection URI, if present."""
    try:
        return urlparse(dsn).username
    except Exception:
        return None


async def grant_runtime_role_privileges(admin_dsn: str, runtime_role: str | None) -> None:
    """Ensure a non-superuser runtime role holds DML grants across public tables and sequences."""
    if not runtime_role or runtime_role == "atlas":
        return
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", runtime_role):
        return
    sql = (
        f"GRANT USAGE ON SCHEMA public TO {runtime_role}; "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {runtime_role}; "
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {runtime_role};"
    )
    async with await psycopg.AsyncConnection.connect(admin_dsn, connect_timeout=3) as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql)
        await conn.commit()


__all__ = [
    "extract_role_from_dsn",
    "grant_runtime_role_privileges",
]
