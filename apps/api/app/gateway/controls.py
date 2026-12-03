"""The gateway's shared controls in the application database (plan Phase 5 task 5.10 "daily budget hard stop"; plan L
"Stop on a payload violation, secret in logs or budget breach."; 7.5 "shared verdict cache and rate-limit store";
Phase 5 spec 4.4, 4.5; PD-26, PD-28).

Every API instance and worker of an environment reads and writes the same rows, as the rate-limit counters do (task
1.6, P1-D-06), so neither a scale event nor a new revision resets them:
  DatabaseBudget     the registry's spend for the UTC day (gateway_budget_days). reserve(cost) is one atomic UPDATE that
                     refuses a cost the day's remaining units cannot cover, and the first reservation that reaches 4/5 of
                     the day's units, across every instance, logs gateway.budget_alert. With package v9's windows
                     (BudgetWindows; Phase 11 design E22c, PD-82) it also spends the provider's UTC day and the
                     registry's UTC month (gateway_budget_windows), in the SAME transaction as the registry-day row: a
                     reservation that any of the three cannot cover spends nothing anywhere. Whenever a reservation or
                     an eligibility check finds a window with units > 0 whose remainder is below the cost, that
                     window's exhausted flag is set once, across every instance, and that one reservation or check
                     logs gateway.budget_exhausted (WARNING; the alerted pattern); a window of 0 is configuration
                     and logs nothing.
  ProviderCallRate   the shared provider call-rate limit (Phase 11 design E22d; PD-82): calls a minute per registry and
                     provider, counted under the key gateway:<registry>:<provider> in the rate-limit counters
                     (core.rate_limit_storage.DatabaseStorage), ALWAYS, whatever RATE_LIMIT_STORAGE says, so every
                     instance on one database shares one limit (Q-13, the instance count, is open).
  DatabaseStopStore  the registry's stop (gateway_stops): the first stop guard to fire writes its reason, every instance's
                     gateway reads it before each eligibility decision and call, and the row lasts until an operator
                     clears it (python -m app.workers.gateway_stop --clear; infra/cloudrun/deployment.md, Phase 5). A
                     gateway that stopped never reopens, so clearing the row lets only processes started afterwards
                     open (service resumes with a new revision).
A window or call rate the loaded package object does not name (an absent provider_daily_units, monthly_units or
provider_calls_per_minute entry) is 0, which refuses (design E22c "an absent window value is treated as 0"): the lookup
never defaults to unlimited or to the registry-day value. The loader already refuses such a package (fail closed); the
run-time rule covers a package object built without the loader. A package before v9 has no windows (the three maps are
None) and none of them is in force.
No row holds learner data: a registry name, a UTC date or month, a provider name, counts, a stop reason and its time.
Package v4 names the scope (gateway.budgets.scope and gateway.stop.scope "database"); get_gateway builds these for the
process gateway (build_gateway), and a test or the fixture runner may pass the per-process DailyBudget, with no
windows and no call-rate limit, instead.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
import logging
from typing import Any

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.structured_logging import FIELDS
from app.gateway.budget import utc_date

LOGGER = logging.getLogger("qcai.gateway")
# gateway_budget_windows.scope: the provider-day window is "provider:<provider>", the registry-month window "registry".
REGISTRY_SCOPE = "registry"
# The shared provider call-rate limit's window: a fixed minute.
CALL_RATE_WINDOW_SECONDS = 60
# The rate-limit counter keys this process's ProviderCallRate objects used (clear_shared_controls, the test seam).
_CALL_RATE_KEYS: set[str] = set()


def provider_scope(provider: str) -> str:
    return f"provider:{provider}"


@dataclass(frozen=True)
class BudgetWindows:
    """One registry's package v9 windows (design E22c; PD-82): each provider's daily units and the registry's monthly
    units. A provider the map does not name has 0 units (refuses)."""

    provider_daily_units: Mapping[str, int]
    monthly_units: int

    def provider_units(self, provider: str) -> int:
        return int(self.provider_daily_units.get(provider, 0))

    def zero_for(self, provider: str) -> bool:
        """Whether a window of this provider's calls is 0 (configuration: the call is refused, nothing is spent)."""
        return self.provider_units(provider) == 0 or self.monthly_units == 0


def _windows_in_force(gateway: Any) -> bool:
    return any(getattr(gateway, key, None) is not None for key in ("provider_daily_units", "monthly_units", "provider_calls_per_minute"))


def budget_windows_for(gateway: Any, registry: str) -> BudgetWindows | None:
    """The registry's windows from the package's gateway parameters, or None before package v9 (no window). An absent
    registry or provider entry is 0."""
    if not _windows_in_force(gateway):
        return None
    monthly = (gateway.monthly_units or {}).get(registry, 0)
    providers = (gateway.provider_daily_units or {}).get(registry) or {}
    return BudgetWindows(provider_daily_units=dict(providers), monthly_units=int(monthly))


def call_rates_for(gateway: Any, registry: str) -> dict[str, int] | None:
    """The registry's provider calls a minute from the package's gateway parameters, or None before package v9 (no
    limit). An absent registry or provider entry is 0."""
    if not _windows_in_force(gateway):
        return None
    return dict((gateway.provider_calls_per_minute or {}).get(registry) or {})


def _engine():
    from app.core.db import engine

    return engine


def _insert(table):
    return (postgresql_insert if _engine().dialect.name == "postgresql" else sqlite_insert)(table)


def _budget_table():
    from app.db_models import GatewayBudgetDay

    return GatewayBudgetDay.__table__


def _stop_table():
    from app.db_models import GatewayStop

    return GatewayStop.__table__


def _window_table():
    from app.db_models import GatewayBudgetWindow

    return GatewayBudgetWindow.__table__


@dataclass(frozen=True)
class _Window:
    """One window a reservation spends from: its name in the logs, its row's table and key, and its units."""

    name: str                    # "day" (the registry's UTC day), "provider_day" or "month"
    provider: str | None
    table: Any
    key: Mapping[str, str]
    units: int

    def where(self):
        return tuple(self.table.c[column] == value for column, value in self.key.items())


class _Crossed(Exception):
    """A window cannot cover the reservation: the transaction rolls back, so no window is spent."""


@dataclass(frozen=True)
class BudgetCharge:
    """What one reservation charged (DatabaseBudget.reserve_charge): the registry and the UTC day whose row it spent.
    Every later release or overrun of that reservation names this day, so a call that settles after midnight gives back
    to (or charges) the day it reserved from, never the day it settles on."""

    registry: str
    day: date


class DatabaseBudget:
    """A daily budget shared by every instance of one registry (the DailyBudget interface), with package v9's provider
    day and registry month windows when windows is given (the module docstring)."""

    def __init__(self, registry: str, daily_units: int, *, alert: tuple[int, int] = (4, 5), today: Callable[[], date] = utc_date,
                 windows: BudgetWindows | None = None) -> None:
        if daily_units < 0:
            raise ValueError("a daily budget is not negative")
        self.registry = registry
        self.daily_units = int(daily_units)
        self.alert = alert
        self.today = today
        self.windows = windows

    def _spent(self, connection, day: str) -> tuple[int, bool]:
        table = _budget_table()
        row = connection.execute(select(table.c.spent, table.c.alerted).where(table.c.registry == self.registry, table.c.day == day)).first()
        return (int(row.spent), bool(row.alerted)) if row else (0, False)

    def _windows_for(self, provider: str | None, day: date | None = None) -> list[_Window]:
        """The windows a cost of this provider spends from: the registry's day, then (with windows) the provider's day
        (when a provider is named) and the registry's month. day is the UTC day (today unless a charge names one)."""
        day = day if day is not None else self.today()
        found = [_Window("day", None, _budget_table(), {"registry": self.registry, "day": day.isoformat()}, self.daily_units)]
        if self.windows is not None:
            windows = _window_table()
            if provider is not None:
                found.append(_Window("provider_day", provider, windows,
                                     {"registry": self.registry, "scope": provider_scope(provider), "window_key": day.isoformat()},
                                     self.windows.provider_units(provider)))
            found.append(_Window("month", None, windows,
                                 {"registry": self.registry, "scope": REGISTRY_SCOPE, "window_key": day.strftime("%Y-%m")},
                                 self.windows.monthly_units))
        return found

    @staticmethod
    def _ensure(connection, window: _Window) -> None:
        connection.execute(_insert(window.table).values(**window.key, spent=0, alerted=False, exhausted=False)
                           .on_conflict_do_nothing(index_elements=[window.table.c[column] for column in window.key]))

    def remaining(self, provider: str | None = None) -> int:
        """What is left today: the registry's day, or with a provider and windows, the least of its windows."""
        with _engine().connect() as connection:
            left = []
            for window in self._windows_for(provider):
                spent = connection.execute(select(window.table.c.spent).where(*window.where())).scalar_one_or_none()
                left.append(window.units - int(spent or 0))
        return max(min(left), 0)

    def reserve(self, cost: int, provider: str | None = None) -> bool:
        """Spend cost from every window of the provider's calls in one transaction, or from none: a window the cost
        would cross refuses the reservation (False), and its exhausted flag is set (mark_exhausted)."""
        return self._reserve(cost, provider, self.today())

    def reserve_charge(self, cost: int) -> BudgetCharge | None:
        """reserve(cost) on the registry's day, returning the charge (the day it spent) or None when refused. A caller
        that later releases or overruns part of the cost passes the charge, so the same day's row is adjusted."""
        day = self.today()
        return BudgetCharge(self.registry, day) if self._reserve(cost, None, day) else None

    def _reserve(self, cost: int, provider: str | None, day: date) -> bool:
        windows = self._windows_for(provider, day)
        try:
            with _engine().begin() as connection:
                alerted = self._reserve_windows(connection, windows, cost)
        except _Crossed:
            self._mark(cost, windows)
            return False
        self.report_alert(alerted)
        return True

    def reserve_charge_in(self, connection, cost: int, day: date) -> tuple[bool, int | None]:
        """Reserve the tutor's day in the caller's transaction with its slot and attempt."""
        if self.windows is not None or cost <= 0:
            raise ValueError("provider attempts require a positive single-day charge")
        try:
            return True, self._reserve_windows(connection, self._windows_for(None, day), cost)
        except _Crossed:
            return False, None

    def _reserve_windows(self, connection, windows, cost):
        for window in windows:
            self._ensure(connection, window)
        for window in windows:
            spent = connection.execute(update(window.table).where(*window.where(), window.table.c.spent + cost <= window.units)
                                       .values(spent=window.table.c.spent + cost).returning(window.table.c.spent)).scalar_one_or_none()
            if spent is None:
                raise _Crossed(window.name)
        if self.daily_units == 0:
            return None
        table = _budget_table()
        numerator, denominator = self.alert
        return connection.execute(update(table).where(*windows[0].where(), table.c.alerted.is_(False),
                                                      table.c.spent * denominator >= self.daily_units * numerator)
                                  .values(alerted=True).returning(table.c.spent)).scalar_one_or_none()

    def report_alert(self, alerted) -> None:
        if alerted is not None:
            numerator, denominator = self.alert
            LOGGER.warning("The gateway has spent 4/5 of its daily budget",
                           extra={FIELDS: {"event": "gateway.budget_alert", "share": f"{numerator}/{denominator}",
                                           "daily_units": self.daily_units, "spent": int(alerted)}})

    def _charged_day(self, charge: BudgetCharge | None) -> date:
        if charge is None:
            return self.today()
        if charge.registry != self.registry:
            raise ValueError("a charge is released only by its own registry's budget")
        return charge.day

    def release(self, units: int, charge: BudgetCharge | None = None) -> None:
        """Give back units a reservation did not use (the Claude tutor settles its worst-case reservation to the
        reported usage; app.gateway.claude_tutor): the registry's row of the charge's day (today when no charge is
        named), never below 0. A budget with package windows never releases (their reservations are exact), so this
        refuses one."""
        if self.windows is not None:
            raise ValueError("a budget with windows does not release units")
        if int(units) <= 0:
            self._charged_day(charge)
            return
        with _engine().begin() as connection:
            self.release_in(connection, units, charge)

    def release_in(self, connection, units: int, charge: BudgetCharge | None) -> None:
        if self.windows is not None:
            raise ValueError("a budget with windows does not release units")
        units = int(units)
        day = self._charged_day(charge)
        if units <= 0:
            return
        table = _budget_table()
        where = self._windows_for(None, day)[0].where()
        connection.execute(update(table).where(*where)
                               .values(spent=case((table.c.spent > units, table.c.spent - units), else_=0)))

    def post_billing_delta_in(self, connection, delta: int, charge: BudgetCharge) -> None:
        """Post the signed provider amount against an existing original-day charge in the caller's transaction."""
        if self.windows is not None:
            raise ValueError("Tutor reconciliation requires a single-day registry")
        table = _budget_table()
        where = self._windows_for(None, self._charged_day(charge))[0].where()
        result = connection.execute(update(table).where(*where, table.c.spent + delta >= 0)
                                    .values(spent=table.c.spent + delta).returning(table.c.spent)).scalar_one_or_none()
        if result is None:
            raise ValueError("Original-day spend is missing or cannot support this adjustment")

    def overrun(self, units: int, charge: BudgetCharge) -> None:
        """Record units a call used beyond its reservation on the charge's day, whatever the cap, and close that day:
        its spent becomes at least daily_units, so no further reservation of the day succeeds (the Claude tutor's
        accounting-overrun stop). Logs gateway.budget_exhausted for the day."""
        with _engine().begin() as connection:
            spent = self.overrun_in(connection, units, charge)
        self.report_overrun(spent)

    def overrun_in(self, connection, units: int, charge: BudgetCharge) -> int:
        if self.windows is not None:
            raise ValueError("a budget with windows does not record an overrun")
        units = max(int(units), 0)
        day = self._charged_day(charge)
        table = _budget_table()
        window = self._windows_for(None, day)[0]
        self._ensure(connection, window)
        raised = table.c.spent + units
        spent = connection.execute(update(table).where(*window.where())
                                   .values(spent=case((raised > self.daily_units, raised), else_=self.daily_units),
                                           exhausted=True)
                                   .returning(table.c.spent)).scalar_one()
        return int(spent)

    def report_overrun(self, spent: int) -> None:
        LOGGER.warning("A gateway budget window is spent; calls that it cannot cover are refused",
                       extra={FIELDS: {"event": "gateway.budget_exhausted", "registry": self.registry, "window": "day",
                                       "provider": None, "units": self.daily_units, "spent": int(spent)}})

    def mark_exhausted(self, cost: int, provider: str | None = None) -> int:
        """An eligibility check found a remainder below cost: set the exhausted flag of each window with units > 0 that
        cannot cover it, once across every instance, and log gateway.budget_exhausted for each flag this call set.
        Returns how many it set."""
        return self._mark(cost, self._windows_for(provider))

    def _mark(self, cost: int, windows: list[_Window]) -> int:
        flagged = []
        with _engine().begin() as connection:
            for window in windows:
                if window.units <= 0:
                    continue  # a zero window is configuration: it refuses every cost and logs nothing
                self._ensure(connection, window)
                column = window.table.c
                spent = connection.execute(update(window.table)
                                           .where(*window.where(), or_(column.exhausted.is_(None), column.exhausted.is_(False)),
                                                  column.spent + cost > window.units)
                                           .values(exhausted=True).returning(column.spent)).scalar_one_or_none()
                if spent is not None:
                    flagged.append((window, int(spent)))
        for window, spent in flagged:
            # provider is null for the registry's day and month windows.
            LOGGER.warning("A gateway budget window is spent; calls that it cannot cover are refused",
                           extra={FIELDS: {"event": "gateway.budget_exhausted", "registry": self.registry, "window": window.name,
                                           "provider": window.provider, "units": window.units, "spent": spent}})
        return len(flagged)

    def snapshot(self) -> dict:
        with _engine().connect() as connection:
            spent, alerted = self._spent(connection, self.today().isoformat())
        return {"daily_units": self.daily_units, "spent_today": spent, "alerted": alerted}


class ProviderCallRate:
    """The shared provider call-rate limit of one registry (design E22d): at most per_minute[provider] calls in each
    fixed minute, counted in the application database's rate-limit counters under gateway:<registry>:<provider>, so
    every instance on one database spends from one count. The store is ALWAYS DatabaseStorage: RATE_LIMIT_STORAGE
    (memory keeps the HTTP limits per process) never reaches it. A provider with no entry, or 0, is refused. allows()
    reads the count (eligibility, nothing is consumed); take() consumes one call. A store fault raises (the gateway's
    rate_limit_unavailable)."""

    def __init__(self, registry: str, per_minute: Mapping[str, int]) -> None:
        from app.core.rate_limit_storage import DatabaseStorage

        self.registry = registry
        self.per_minute = {provider: int(rate) for provider, rate in per_minute.items()}
        self.storage = DatabaseStorage()

    def key(self, provider: str) -> str:
        key = f"gateway:{self.registry}:{provider}"
        _CALL_RATE_KEYS.add(key)
        return key

    def rate(self, provider: str) -> int:
        return self.per_minute.get(provider, 0)

    def allows(self, provider: str) -> bool:
        rate = self.rate(provider)
        return rate > 0 and self.storage.get(self.key(provider)) < rate

    def take(self, provider: str) -> bool:
        rate = self.rate(provider)
        return rate > 0 and self.storage.incr(self.key(provider), CALL_RATE_WINDOW_SECONDS) <= rate


class DatabaseStopStore:
    """The registry's durable stop, shared by every instance: the first reason written stands until it is cleared."""

    def __init__(self, registry: str) -> None:
        self.registry = registry

    def read(self) -> str | None:
        table = _stop_table()
        with _engine().connect() as connection:
            return connection.execute(select(table.c.reason).where(table.c.registry == self.registry)).scalar_one_or_none()

    def write(self, reason: str) -> None:
        table = _stop_table()
        with _engine().begin() as connection:
            connection.execute(_insert(table).values(registry=self.registry, reason=reason, stopped_at=datetime.now(UTC))
                               .on_conflict_do_nothing(index_elements=[table.c.registry]))

    def clear(self) -> str | None:
        """Remove the stop (an operator's step); returns the reason it held, or None."""
        table = _stop_table()
        with _engine().begin() as connection:
            reason = connection.execute(select(table.c.reason).where(table.c.registry == self.registry)).scalar_one_or_none()
            connection.execute(delete(table).where(table.c.registry == self.registry))
        return reason


def stop_rows() -> list[dict]:
    """Every registry's stop: {registry, reason, stopped_at} (the operator's status read)."""
    table = _stop_table()
    with _engine().connect() as connection:
        rows = connection.execute(select(table.c.registry, table.c.reason, table.c.stopped_at).order_by(table.c.registry)).all()
    return [{"registry": row.registry, "reason": row.reason, "stopped_at": row.stopped_at.isoformat() if row.stopped_at else None} for row in rows]


def clear_shared_controls() -> None:
    """The test seam (conftest's autouse fixture, with reset_process_gateway): no budget day, no budget window, no stop
    and no provider call count this process made."""
    from app.core.rate_limit_storage import DatabaseStorage

    with _engine().begin() as connection:
        connection.execute(delete(_budget_table()))
        connection.execute(delete(_window_table()))
        connection.execute(delete(_stop_table()))
    storage = DatabaseStorage()
    for key in sorted(_CALL_RATE_KEYS):
        storage.clear(key)
