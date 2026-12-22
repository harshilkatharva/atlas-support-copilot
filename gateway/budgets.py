"""Per-request, per-tenant daily, global daily, and cumulative project USD budget guards."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime

from pydantic import BaseModel

from core.config import get_settings
from gateway.exceptions import BudgetExceededError, TenantIsolationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log

_logger = get_logger("atlas.gateway.budgets")
_EPS = 1e-12


class BudgetStatus(BaseModel):
    """Snapshot of daily and cumulative spend for a tenant and the platform."""

    tenant_id: str
    tenant_daily_usd: float
    global_daily_usd: float
    project_total_usd: float
    tenant_daily_limit_usd: float
    global_daily_limit_usd: float
    project_hard_cap_usd: float


class BudgetTracker:
    """Thread-safe spend tracker enforcing per-request, tenant daily, and global USD caps."""

    def __init__(
        self,
        *,
        max_request_budget_usd: float | None = None,
        tenant_daily_budget_usd: float | None = None,
        daily_spend_cap_usd: float | None = None,
        project_spend_hard_cap_usd: float | None = None,
        date_fn: Callable[[], date] | None = None,
    ) -> None:
        settings = get_settings()
        self.max_request_budget_usd = float(
            max_request_budget_usd
            if max_request_budget_usd is not None
            else settings.max_request_budget_usd
        )
        self.tenant_daily_budget_usd = float(
            tenant_daily_budget_usd
            if tenant_daily_budget_usd is not None
            else settings.tenant_daily_budget_usd
        )
        self.daily_spend_cap_usd = float(
            daily_spend_cap_usd if daily_spend_cap_usd is not None else settings.daily_spend_cap_usd
        )
        self.project_spend_hard_cap_usd = float(
            project_spend_hard_cap_usd
            if project_spend_hard_cap_usd is not None
            else settings.project_spend_hard_cap_usd
        )
        self._date_fn: Callable[[], date] = date_fn or (lambda: datetime.now(UTC).date())
        self._lock = threading.Lock()
        self._active_date: date = self._date_fn()
        self._tenant_daily: dict[str, float] = {}
        self._global_daily: float = 0.0
        self._project_total: float = 0.0

    @staticmethod
    def _clean_tenant(tenant_id: str) -> str:
        clean = tenant_id.strip() if isinstance(tenant_id, str) else ""
        if not clean:
            raise TenantIsolationError("tenant_id is required for budget tracking.")
        return clean

    def _rollover_if_needed(self) -> None:
        today = self._date_fn()
        if today != self._active_date:
            self._active_date = today
            self._tenant_daily.clear()
            self._global_daily = 0.0

    def _validate_projected(
        self,
        clean_tenant: str,
        *,
        cost_usd: float,
        request_cost_usd: float,
    ) -> None:
        if request_cost_usd > self.max_request_budget_usd + _EPS:
            self._raise_exceeded(
                clean_tenant,
                scope="request",
                spent=request_cost_usd,
                limit=self.max_request_budget_usd,
            )

        tenant_spent = self._tenant_daily.get(clean_tenant, 0.0)
        if tenant_spent + cost_usd > self.tenant_daily_budget_usd + _EPS:
            self._raise_exceeded(
                clean_tenant,
                scope="tenant_daily",
                spent=tenant_spent + cost_usd,
                limit=self.tenant_daily_budget_usd,
            )

        if self._global_daily + cost_usd > self.daily_spend_cap_usd + _EPS:
            self._raise_exceeded(
                clean_tenant,
                scope="global_daily",
                spent=self._global_daily + cost_usd,
                limit=self.daily_spend_cap_usd,
            )

        if self._project_total + cost_usd > self.project_spend_hard_cap_usd + _EPS:
            self._raise_exceeded(
                clean_tenant,
                scope="project_cap",
                spent=self._project_total + cost_usd,
                limit=self.project_spend_hard_cap_usd,
            )

    @staticmethod
    def _raise_exceeded(clean_tenant: str, *, scope: str, spent: float, limit: float) -> None:
        safe_log(
            _logger,
            logging.WARNING,
            f"Budget cap exceeded for scope={scope}",
            event=ObservabilityEvent.BUDGET_EXCEEDED,
            tenant_id=clean_tenant,
            scope=scope,
            spent_usd=round(spent, 8),
            limit_usd=round(limit, 8),
        )
        raise BudgetExceededError(scope=scope, spent_usd=round(spent, 8), limit_usd=limit)

    def check_request_budget(self, tenant_id: str, *, estimated_usd: float = 0.0) -> None:
        """Verify pre-flight request estimate and daily/project spend limits."""
        clean_tenant = self._clean_tenant(tenant_id)
        safe_est = max(0.0, float(estimated_usd))
        with self._lock:
            self._rollover_if_needed()
            if (
                self._tenant_daily.get(clean_tenant, 0.0) >= self.tenant_daily_budget_usd - _EPS
                and safe_est == 0.0
            ):
                tenant_spent = self._tenant_daily.get(clean_tenant, 0.0)
                if tenant_spent > 0.0:
                    self._raise_exceeded(
                        clean_tenant,
                        scope="tenant_daily",
                        spent=tenant_spent,
                        limit=self.tenant_daily_budget_usd,
                    )
            self._validate_projected(clean_tenant, cost_usd=safe_est, request_cost_usd=safe_est)

    def check_and_record(
        self,
        tenant_id: str,
        cost_usd: float,
        *,
        request_cost_usd: float | None = None,
    ) -> BudgetStatus:
        """Verify caps against `cost_usd`, record spend atomically, and return updated `BudgetStatus`."""
        clean_tenant = self._clean_tenant(tenant_id)
        safe_cost = max(0.0, float(cost_usd))
        req_cost = max(0.0, float(request_cost_usd)) if request_cost_usd is not None else safe_cost
        with self._lock:
            self._rollover_if_needed()
            self._validate_projected(clean_tenant, cost_usd=safe_cost, request_cost_usd=req_cost)
            self._tenant_daily[clean_tenant] = round(
                self._tenant_daily.get(clean_tenant, 0.0) + safe_cost, 10
            )
            self._global_daily = round(self._global_daily + safe_cost, 10)
            self._project_total = round(self._project_total + safe_cost, 10)
            return self._build_status_unlocked(clean_tenant)

    def get_status(self, tenant_id: str) -> BudgetStatus:
        """Return current daily and cumulative spend status for `tenant_id`."""
        clean_tenant = self._clean_tenant(tenant_id)
        with self._lock:
            self._rollover_if_needed()
            return self._build_status_unlocked(clean_tenant)

    def _build_status_unlocked(self, clean_tenant: str) -> BudgetStatus:
        return BudgetStatus(
            tenant_id=clean_tenant,
            tenant_daily_usd=round(self._tenant_daily.get(clean_tenant, 0.0), 8),
            global_daily_usd=round(self._global_daily, 8),
            project_total_usd=round(self._project_total, 8),
            tenant_daily_limit_usd=self.tenant_daily_budget_usd,
            global_daily_limit_usd=self.daily_spend_cap_usd,
            project_hard_cap_usd=self.project_spend_hard_cap_usd,
        )


__all__ = ["BudgetStatus", "BudgetTracker"]
