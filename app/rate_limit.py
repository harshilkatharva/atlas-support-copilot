"""Per-tenant sliding token-bucket rate limiter for FastAPI routes."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from core.config import get_settings
from gateway.exceptions import RateLimitExceededError, TenantIsolationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log

from .auth import TenantContext, resolve_tenant_context

_logger = get_logger("atlas.app.rate_limit")


class TenantRateLimiter:
    """Thread-safe per-tenant token-bucket rate limiter with configurable RPM and burst."""

    def __init__(
        self,
        *,
        rpm_limit: int | None = None,
        burst_limit: int | None = None,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        settings = get_settings()
        self.rpm_limit = max(
            1,
            int(rpm_limit if rpm_limit is not None else settings.tenant_rpm_limit),
        )
        self.burst_limit = max(
            1,
            int(burst_limit if burst_limit is not None else settings.tenant_burst_limit),
        )
        self._refill_per_sec = self.rpm_limit / 60.0
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def check(self, tenant_id: str) -> None:
        """Consume 1 request token for `tenant_id` or raise `RateLimitExceededError`."""
        clean_tenant = tenant_id.strip().lower() if isinstance(tenant_id, str) else ""
        if not clean_tenant:
            raise TenantIsolationError("tenant_id is required for rate limiting.")

        now = self._time_fn()
        with self._lock:
            tokens, last_ts = self._buckets.get(clean_tenant, (float(self.burst_limit), now))
            elapsed = max(0.0, now - last_ts)
            tokens = min(float(self.burst_limit), tokens + elapsed * self._refill_per_sec)
            if tokens < 1.0:
                self._buckets[clean_tenant] = (tokens, now)
                retry_after = max(0.1, (1.0 - tokens) / self._refill_per_sec)
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"Rate limit exceeded for tenant '{clean_tenant}'",
                    event=ObservabilityEvent.RATE_LIMIT_EXCEEDED,
                    tenant_id=clean_tenant,
                    retry_after_seconds=round(retry_after, 3),
                )
                raise RateLimitExceededError(clean_tenant, retry_after_seconds=retry_after)

            self._buckets[clean_tenant] = (tokens - 1.0, now)


def enforce_tenant_rate_limit(
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
) -> None:
    """FastAPI dependency checking the active `TenantRateLimiter` for the request tenant."""
    limiter: TenantRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        limiter.check(ctx.tenant_id)


__all__ = ["TenantRateLimiter", "enforce_tenant_rate_limit"]
