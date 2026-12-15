"""Deterministic business-day rotation for quota-bounded universe scans."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .universe import UniverseMember, UniverseSnapshot


class ScanPlannerError(Exception):
    """Raised when a rotating scan cannot be configured."""


@dataclass(frozen=True)
class ScanPlan:
    run_date: date
    is_trading_day: bool
    batch_number: int | None
    batch_count: int
    symbols: tuple[str, ...]
    members: tuple[UniverseMember, ...]
    request_budget: int
    universe_source: str


class RotatingScanPlanner:
    """Rotate a universe through diversified, quota-bounded daily batches."""

    def __init__(
        self,
        universe: UniverseSnapshot,
        *,
        anchor_date: date,
        daily_batch_size: int = 20,
        max_daily_requests: int = 20,
    ) -> None:
        if anchor_date.weekday() >= 5:
            raise ValueError("anchor_date must be a weekday")
        if isinstance(daily_batch_size, bool) or not isinstance(daily_batch_size, int):
            raise TypeError("daily_batch_size must be an integer")
        if isinstance(max_daily_requests, bool) or not isinstance(max_daily_requests, int):
            raise TypeError("max_daily_requests must be an integer")
        if daily_batch_size < 1 or max_daily_requests < 1:
            raise ValueError("scan request limits must be positive")
        if daily_batch_size > max_daily_requests:
            raise ValueError("daily_batch_size must not exceed max_daily_requests")
        self._universe = universe
        self._anchor_date = anchor_date
        self._daily_batch_size = daily_batch_size
        self._max_daily_requests = max_daily_requests
        self._batches = self._build_batches(universe.members, daily_batch_size)

    @property
    def batch_count(self) -> int:
        return len(self._batches)

    @property
    def cycle_length_business_days(self) -> int:
        return len(self._batches)

    def plan_for(self, run_date: date) -> ScanPlan:
        """Return the symbols to refresh for a calendar date.

        Weekends produce an empty plan and never consume request budget.
        """

        if run_date.weekday() >= 5 or not self._batches:
            return ScanPlan(
                run_date=run_date,
                is_trading_day=False,
                batch_number=None,
                batch_count=len(self._batches),
                symbols=(),
                members=(),
                request_budget=0,
                universe_source=self._universe.source,
            )
        if run_date < self._anchor_date:
            raise ValueError("run_date cannot be earlier than anchor_date")
        cycle_index = _business_days_since(self._anchor_date, run_date) % len(self._batches)
        members = tuple(self._batches[cycle_index])
        return ScanPlan(
            run_date=run_date,
            is_trading_day=True,
            batch_number=cycle_index + 1,
            batch_count=len(self._batches),
            symbols=tuple(member.symbol for member in members),
            members=members,
            request_budget=min(len(members), self._max_daily_requests),
            universe_source=self._universe.source,
        )

    @staticmethod
    def _build_batches(
        members: tuple[UniverseMember, ...],
        daily_batch_size: int,
    ) -> tuple[tuple[UniverseMember, ...], ...]:
        if not members:
            return ()
        batch_count = (len(members) + daily_batch_size - 1) // daily_batch_size
        groups: dict[str, list[UniverseMember]] = {}
        for member in members:
            group = (member.sector or member.asset_type).strip().lower()
            groups.setdefault(group, []).append(member)
        batches: list[list[UniverseMember]] = [[] for _ in range(batch_count)]
        cursor = 0
        for group in sorted(groups):
            for member in sorted(groups[group], key=lambda item: item.symbol):
                batches[cursor % batch_count].append(member)
                cursor += 1
        return tuple(tuple(batch) for batch in batches)


def _business_days_since(anchor_date: date, run_date: date) -> int:
    days = (run_date - anchor_date).days
    full_weeks, remainder = divmod(days, 7)
    business_days = full_weeks * 5
    for offset in range(remainder):
        candidate = anchor_date + timedelta(days=full_weeks * 7 + offset)
        if candidate.weekday() < 5:
            business_days += 1
    return business_days
