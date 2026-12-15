"""Quota-aware execution of planned historical-data scan batches."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from uuid import uuid4

from .history import HistoricalProvider
from .history_store import SQLiteHistoryStore
from .quota import DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT, ProviderQuotaPolicy
from .scan_planner import ScanPlan


class ScanRunnerError(Exception):
    """Base class for scan-runner failures."""


class ScanAlreadyRunning(ScanRunnerError):
    """Raised when another process currently owns the scan lease."""


@dataclass(frozen=True)
class ScanFailure:
    symbol: str
    error_type: str
    classification: str


@dataclass(frozen=True)
class ScanRunResult:
    run_id: str
    run_date: date
    status: str
    requested_symbols: tuple[str, ...]
    refreshed_symbols: tuple[str, ...]
    skipped_symbols: tuple[str, ...]
    deferred_symbols: tuple[str, ...]
    failures: tuple[ScanFailure, ...]
    provider_request_count: int
    started_at: datetime
    completed_at: datetime


class ScanRunner:
    """Execute one plan sequentially and persist every outcome.

    Pass ``AlphaVantageClient`` directly as the provider while Finnhub history
    access is unavailable. The runner deliberately does not retry within a
    run; rate-limit failures stop the batch and defer remaining symbols.
    """

    def __init__(
        self,
        provider: HistoricalProvider,
        store: SQLiteHistoryStore,
        *,
        history_window_days: int = 180,
        max_daily_requests: int = DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT,
        retry_delay: timedelta = timedelta(days=1),
        lease_seconds: int = 3600,
        quota_policy: ProviderQuotaPolicy | None = None,
        expected_bar_date: Callable[[date], date] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if history_window_days < 1:
            raise ValueError("history_window_days must be positive")
        if max_daily_requests < 1:
            raise ValueError("max_daily_requests must be positive")
        if retry_delay < timedelta(0):
            raise ValueError("retry_delay must not be negative")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        self._provider = provider
        self._store = store
        self._history_window_days = history_window_days
        self._max_daily_requests = max_daily_requests
        self._retry_delay = retry_delay
        self._lease_seconds = lease_seconds
        self._quota_policy = quota_policy or ProviderQuotaPolicy(daily_limit=max_daily_requests)
        self._expected_bar_date = expected_bar_date or _latest_weekday
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def run(self, plan: ScanPlan, *, force_refresh: bool = False) -> ScanRunResult:
        started_at = self._clock()
        _require_aware(started_at, "clock")
        run_id = uuid4().hex
        requested_symbols = tuple(plan.symbols)
        if not plan.is_trading_day or not requested_symbols:
            return ScanRunResult(
                run_id=run_id,
                run_date=plan.run_date,
                status="skipped",
                requested_symbols=requested_symbols,
                refreshed_symbols=(),
                skipped_symbols=(),
                deferred_symbols=(),
                failures=(),
                provider_request_count=0,
                started_at=started_at,
                completed_at=started_at,
            )
        if len(requested_symbols) > self._max_daily_requests:
            raise ScanRunnerError("scan plan exceeds the runner request budget")
        if plan.request_budget > self._max_daily_requests:
            raise ScanRunnerError("scan plan request budget exceeds the runner limit")
        if not self._store.acquire_scan_lock(run_id, started_at, self._lease_seconds):
            raise ScanAlreadyRunning("another history scan is already running")

        refreshed: list[str] = []
        skipped: list[str] = []
        deferred: list[str] = []
        failures: list[ScanFailure] = []
        request_count = 0
        status = "complete"
        try:
            self._store.start_scan(run_id, plan.run_date, started_at)
            states = self._store.get_scan_states(list(requested_symbols))
            expected_bar_date = self._expected_bar_date(plan.run_date)
            for index, symbol in enumerate(requested_symbols):
                state = states.get(symbol)
                if not force_refresh and state and state.last_bar_date and state.last_bar_date >= expected_bar_date:
                    skipped.append(symbol)
                    self._store.record_attempt(
                        run_id,
                        symbol,
                        attempted_at=self._clock(),
                        status="skipped",
                        source=state.last_source,
                        latest_bar_date=state.last_bar_date,
                    )
                    continue
                now = self._clock()
                if not force_refresh and state and state.next_retry_at and state.next_retry_at > now:
                    deferred.append(symbol)
                    self._store.record_attempt(
                        run_id,
                        symbol,
                        attempted_at=now,
                        status="deferred",
                        source=state.last_source,
                    )
                    continue
                if request_count >= min(plan.request_budget, self._max_daily_requests):
                    deferred.extend(requested_symbols[index:])
                    break

                request_time = self._clock()
                quota_period = self._quota_policy.quota_period(request_time)
                if not self._store.reserve_provider_request(
                    self._quota_policy.provider,
                    quota_period,
                    now=request_time,
                    daily_limit=self._quota_policy.daily_limit,
                ):
                    deferred.extend(requested_symbols[index:])
                    self._store.record_attempt(
                        run_id,
                        symbol,
                        attempted_at=request_time,
                        status="deferred",
                        error_type="ProviderQuotaExhausted",
                        error_classification="rate_limit",
                    )
                    break

                request_count += 1
                try:
                    series = self._provider.get_history(
                        symbol,
                        plan.run_date - timedelta(days=self._history_window_days),
                        plan.run_date,
                    )
                    latest_bar_date = max((bar.session_date for bar in series.bars), default=None)
                    if latest_bar_date is None:
                        raise ScanRunnerError("provider returned no historical bars")
                    if latest_bar_date < expected_bar_date:
                        raise ScanRunnerError(
                            f"provider data is stale: latest_bar_date={latest_bar_date.isoformat()}"
                        )
                    self._store.save(series)
                    self._store.record_attempt(
                        run_id,
                        symbol,
                        attempted_at=self._clock(),
                        status="success",
                        source=series.source,
                        latest_bar_date=latest_bar_date,
                    )
                    refreshed.append(symbol)
                except Exception as exc:
                    classification = getattr(exc, "failure_classification", "unavailable")
                    failures.append(ScanFailure(symbol, type(exc).__name__, classification))
                    failure_time = self._clock()
                    self._store.record_attempt(
                        run_id,
                        symbol,
                        attempted_at=failure_time,
                        status="failure",
                        error_type=type(exc).__name__,
                        error_classification=classification,
                        next_retry_at=failure_time + self._retry_delay,
                    )
                    if classification == "rate_limit" or type(exc).__name__.endswith("ConfigError"):
                        deferred.extend(requested_symbols[index + 1 :])
                        break

            if failures or deferred:
                status = "partial" if refreshed or skipped else "failed"
            if not refreshed and not skipped and not failures and not deferred:
                status = "empty"
            completed_at = self._clock()
            self._store.complete_scan(
                run_id,
                completed_at=completed_at,
                status=status,
                requested_count=len(requested_symbols),
                success_count=len(refreshed),
                failure_count=len(failures),
                skipped_count=len(skipped),
                deferred_count=len(deferred),
            )
            return ScanRunResult(
                run_id=run_id,
                run_date=plan.run_date,
                status=status,
                requested_symbols=requested_symbols,
                refreshed_symbols=tuple(refreshed),
                skipped_symbols=tuple(skipped),
                deferred_symbols=tuple(deferred),
                failures=tuple(failures),
                provider_request_count=request_count,
                started_at=started_at,
                completed_at=completed_at,
            )
        finally:
            self._store.release_scan_lock(run_id)


def _latest_weekday(value: date) -> date:
    while value.weekday() >= 5:
        value -= timedelta(days=1)
    return value


def _require_aware(value: datetime, label: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")
