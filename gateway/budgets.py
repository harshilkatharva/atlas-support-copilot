"""Per-request, per-tenant daily, global daily, and cumulative project USD budget guards."""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any, NoReturn

from pydantic import BaseModel

from core.config import get_settings
from gateway.exceptions import AtlasError, BudgetExceededError, TenantIsolationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log

_logger = get_logger("atlas.gateway.budgets")
_EPS = 1e-12

BUDGET_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS budget_daily_spend (
    spend_date DATE NOT NULL,
    tenant_id TEXT NOT NULL,
    amount_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (spend_date, tenant_id)
);

CREATE TABLE IF NOT EXISTS budget_project_spend (
    scope TEXT PRIMARY KEY,
    total_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def _normalize_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
    return dsn


class PostgresBudgetStore:
    """PostgreSQL spend ledger persisting daily and cumulative project totals across workers."""

    def __init__(
        self,
        *,
        connection: Any = None,
        connection_pool: Any = None,
        connection_factory: Callable[[], Any] | None = None,
        connection_string: str | None = None,
    ) -> None:
        self._connection = connection
        self._connection_pool = connection_pool
        self._connection_factory = connection_factory
        self._connection_string = (
            _normalize_dsn(connection_string)
            if connection_string is not None
            else (
                get_settings().psycopg_dsn()
                if connection is None and connection_pool is None and connection_factory is None
                else None
            )
        )

    @asynccontextmanager
    async def _get_connection(self) -> AsyncIterator[Any]:
        if self._connection_pool is not None:
            async with self._connection_pool.connection() as conn:
                yield conn
            return

        if self._connection_factory is not None:
            conn = self._connection_factory()
            if inspect.iscoroutine(conn):
                conn = await conn
            if hasattr(conn, "__aenter__"):
                async with conn as ctx_conn:
                    yield ctx_conn
            else:
                yield conn
            return

        if self._connection is not None:
            yield self._connection
            return

        if self._connection_string is not None:
            import psycopg

            async with await psycopg.AsyncConnection.connect(self._connection_string) as conn:
                yield conn
            return

        raise AtlasError("No PostgreSQL connection source configured for budget store.")

    async def _commit_if_supported(self, conn: Any) -> None:
        if hasattr(conn, "commit"):
            res = conn.commit()
            if inspect.iscoroutine(res):
                await res

    def _handle_db_error(self, err: Exception, operation: str) -> NoReturn:
        if isinstance(err, (ValueError, TenantIsolationError, AtlasError)):
            raise err
        raise AtlasError(f"PostgreSQL budget {operation} failed: {err}") from err

    async def initialize_schema(self) -> None:
        """Create persisted budget spend ledger tables."""
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(BUDGET_SCHEMA_SQL)
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "initialize_schema")

    async def load_totals(self, spend_date: date) -> tuple[dict[str, float], float, float]:
        """Return `(tenant_daily_map, global_daily_usd, project_total_usd)` for `spend_date`."""
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT tenant_id, amount_usd FROM budget_daily_spend WHERE spend_date = %s",
                        (spend_date,),
                    )
                    daily_rows = await cur.fetchall()
                    await cur.execute(
                        "SELECT total_usd FROM budget_project_spend WHERE scope = 'project'"
                    )
                    proj_row = await cur.fetchone()
                await self._commit_if_supported(conn)
            tenant_daily = {str(r[0]): round(float(r[1] or 0.0), 10) for r in daily_rows}
            global_daily = round(sum(tenant_daily.values()), 10)
            project_total = round(float(proj_row[0] or 0.0), 10) if proj_row else 0.0
            return tenant_daily, global_daily, project_total
        except Exception as err:
            self._handle_db_error(err, "load_totals")

    async def record_spend(
        self,
        spend_date: date,
        tenant_id: str,
        amount_usd: float,
    ) -> tuple[dict[str, float], float, float]:
        """Atomically increment daily + project spend and return refreshed totals."""
        safe_amount = max(0.0, float(amount_usd))
        daily_sql = """
            INSERT INTO budget_daily_spend (spend_date, tenant_id, amount_usd, updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (spend_date, tenant_id) DO UPDATE SET
                amount_usd = budget_daily_spend.amount_usd + EXCLUDED.amount_usd,
                updated_at = NOW()
        """
        proj_sql = """
            INSERT INTO budget_project_spend (scope, total_usd, updated_at)
            VALUES ('project', %s, NOW())
            ON CONFLICT (scope) DO UPDATE SET
                total_usd = budget_project_spend.total_usd + EXCLUDED.total_usd,
                updated_at = NOW()
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    if safe_amount > 0.0:
                        await cur.execute(daily_sql, (spend_date, tenant_id, safe_amount))
                        await cur.execute(proj_sql, (safe_amount,))
                    await cur.execute(
                        "SELECT tenant_id, amount_usd FROM budget_daily_spend WHERE spend_date = %s",
                        (spend_date,),
                    )
                    daily_rows = await cur.fetchall()
                    await cur.execute(
                        "SELECT total_usd FROM budget_project_spend WHERE scope = 'project'"
                    )
                    proj_row = await cur.fetchone()
                await self._commit_if_supported(conn)
            tenant_daily = {str(r[0]): round(float(r[1] or 0.0), 10) for r in daily_rows}
            global_daily = round(sum(tenant_daily.values()), 10)
            project_total = round(float(proj_row[0] or 0.0), 10) if proj_row else 0.0
            return tenant_daily, global_daily, project_total
        except Exception as err:
            self._handle_db_error(err, "record_spend")


class BudgetStatus(BaseModel):
    """Snapshot of daily and cumulative spend for a tenant and the platform."""

    tenant_id: str
    tenant_daily_usd: float
    global_daily_usd: float
    project_total_usd: float
    tenant_daily_limit_usd: float
    global_daily_limit_usd: float
    project_hard_cap_usd: float | None = None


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
        store: PostgresBudgetStore | None = None,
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
        raw_project_cap = (
            project_spend_hard_cap_usd
            if project_spend_hard_cap_usd is not None
            else settings.project_spend_hard_cap_usd
        )
        self.project_spend_hard_cap_usd: float | None = (
            float(raw_project_cap) if raw_project_cap is not None else None
        )
        self._date_fn: Callable[[], date] = date_fn or (lambda: datetime.now(UTC).date())
        self.store = store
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

        if (
            self.project_spend_hard_cap_usd is not None
            and self._project_total + cost_usd > self.project_spend_hard_cap_usd + _EPS
        ):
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

    def _apply_totals_unlocked(
        self,
        *,
        active_date: date,
        tenant_daily: dict[str, float],
        global_daily: float,
        project_total: float,
    ) -> None:
        self._active_date = active_date
        self._tenant_daily = dict(tenant_daily)
        self._global_daily = global_daily
        self._project_total = project_total

    async def sync_from_store(self) -> None:
        """Hydrate in-memory counters from persisted PostgreSQL budget ledger."""
        if self.store is None:
            return
        today = self._date_fn()
        tenant_daily, global_daily, project_total = await self.store.load_totals(today)
        with self._lock:
            self._apply_totals_unlocked(
                active_date=today,
                tenant_daily=tenant_daily,
                global_daily=global_daily,
                project_total=project_total,
            )

    def check_request_budget(self, tenant_id: str, *, estimated_usd: float = 0.0) -> None:
        """Verify pre-flight request estimate and daily/project spend limits."""
        clean_tenant = self._clean_tenant(tenant_id)
        safe_est = max(0.0, float(estimated_usd))
        with self._lock:
            self._rollover_if_needed()
            if safe_est == 0.0:
                tenant_spent = self._tenant_daily.get(clean_tenant, 0.0)
                if tenant_spent > 0.0 and tenant_spent >= self.tenant_daily_budget_usd - _EPS:
                    self._raise_exceeded(
                        clean_tenant,
                        scope="tenant_daily",
                        spent=tenant_spent,
                        limit=self.tenant_daily_budget_usd,
                    )
                if (
                    self._global_daily > 0.0
                    and self._global_daily >= self.daily_spend_cap_usd - _EPS
                ):
                    self._raise_exceeded(
                        clean_tenant,
                        scope="global_daily",
                        spent=self._global_daily,
                        limit=self.daily_spend_cap_usd,
                    )
                if (
                    self.project_spend_hard_cap_usd is not None
                    and self._project_total > 0.0
                    and self._project_total >= self.project_spend_hard_cap_usd - _EPS
                ):
                    self._raise_exceeded(
                        clean_tenant,
                        scope="project_cap",
                        spent=self._project_total,
                        limit=self.project_spend_hard_cap_usd,
                    )
            self._validate_projected(clean_tenant, cost_usd=safe_est, request_cost_usd=safe_est)

    def _increment_unlocked(self, clean_tenant: str, safe_cost: float) -> None:
        self._tenant_daily[clean_tenant] = round(
            self._tenant_daily.get(clean_tenant, 0.0) + safe_cost, 10
        )
        self._global_daily = round(self._global_daily + safe_cost, 10)
        self._project_total = round(self._project_total + safe_cost, 10)

    def check_and_record(
        self,
        tenant_id: str,
        cost_usd: float,
        *,
        request_cost_usd: float | None = None,
        record_on_exceed: bool = False,
    ) -> BudgetStatus:
        """Verify caps against `cost_usd`, record spend atomically, and return updated `BudgetStatus`."""
        clean_tenant = self._clean_tenant(tenant_id)
        safe_cost = max(0.0, float(cost_usd))
        req_cost = max(0.0, float(request_cost_usd)) if request_cost_usd is not None else safe_cost
        with self._lock:
            self._rollover_if_needed()
            try:
                self._validate_projected(
                    clean_tenant, cost_usd=safe_cost, request_cost_usd=req_cost
                )
            except BudgetExceededError:
                if record_on_exceed and safe_cost > 0.0:
                    self._increment_unlocked(clean_tenant, safe_cost)
                raise
            self._increment_unlocked(clean_tenant, safe_cost)
            return self._build_status_unlocked(clean_tenant)

    async def check_and_record_async(
        self,
        tenant_id: str,
        cost_usd: float,
        *,
        request_cost_usd: float | None = None,
        record_on_exceed: bool = False,
    ) -> BudgetStatus:
        """Record spend atomically in memory and persist increment to PostgreSQL when configured."""
        clean_tenant = self._clean_tenant(tenant_id)
        safe_cost = max(0.0, float(cost_usd))
        today = self._date_fn()
        exceeded_err: BudgetExceededError | None = None
        status_snapshot: BudgetStatus | None = None

        try:
            status_snapshot = self.check_and_record(
                clean_tenant,
                safe_cost,
                request_cost_usd=request_cost_usd,
                record_on_exceed=record_on_exceed,
            )
        except BudgetExceededError as err:
            exceeded_err = err
            if not record_on_exceed or safe_cost <= 0.0:
                raise

        if self.store is not None and safe_cost > 0.0:
            tenant_daily, global_daily, project_total = await self.store.record_spend(
                today, clean_tenant, safe_cost
            )
            with self._lock:
                self._apply_totals_unlocked(
                    active_date=today,
                    tenant_daily=tenant_daily,
                    global_daily=global_daily,
                    project_total=project_total,
                )
                status_snapshot = self._build_status_unlocked(clean_tenant)

        if exceeded_err is not None:
            raise exceeded_err
        assert status_snapshot is not None
        return status_snapshot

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


__all__ = ["BUDGET_SCHEMA_SQL", "BudgetStatus", "BudgetTracker", "PostgresBudgetStore"]
