"""Historical-data models and explicit Finnhub-to-fallback routing."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

from .finnhub import FinnhubClient, FinnhubError


@dataclass(frozen=True)
class HistoricalBar:
    session_date: date
    timestamp: int | None
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp_timezone: str | None = None


@dataclass(frozen=True)
class HistoricalSeries:
    symbol: str
    bars: tuple[HistoricalBar, ...]
    source: str
    price_basis: str
    timestamp_semantics: str
    caveats: tuple[str, ...] = ()
    fallback_reason: str | None = None
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    freshness: str = "unknown"

    def __post_init__(self) -> None:
        if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
            raise ValueError("retrieved_at must be timezone-aware")

    def is_stale(self, *, max_age: timedelta, now: datetime | None = None) -> bool:
        """Return whether the dataset is older than the supplied freshness window."""

        if max_age < timedelta(0):
            raise ValueError("max_age must not be negative")
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        return current_time - self.retrieved_at > max_age


class HistoricalProvider(Protocol):
    def get_history(
        self,
        symbol: str,
        from_date: date,
        to_date: date,
    ) -> HistoricalSeries: ...


class HistoricalDataUnavailable(Exception):
    """Raised when both the primary and fallback providers fail."""

    def __init__(
        self,
        message: str,
        *,
        primary_error: Exception | None = None,
        fallback_error: Exception | None = None,
    ) -> None:
        self.primary_error = primary_error
        self.fallback_error = fallback_error
        super().__init__(message)


class FinnhubHistoryProvider:
    """Adapt raw Finnhub candles to the source-labelled history model."""

    def __init__(self, client: FinnhubClient):
        self._client = client

    def get_history(self, symbol: str, from_date: date, to_date: date) -> HistoricalSeries:
        if from_date > to_date:
            raise ValueError("from_date must be earlier than or equal to to_date")
        from_timestamp = int(datetime.combine(from_date, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        to_timestamp = int(datetime.combine(to_date, datetime.max.time(), tzinfo=timezone.utc).timestamp())
        candles = self._client.get_candles(symbol, "D", from_timestamp, to_timestamp)
        bars = tuple(
            HistoricalBar(
                session_date=datetime.fromtimestamp(candle.timestamp, tz=timezone.utc).date(),
                timestamp=candle.timestamp,
                timestamp_timezone=candle.timestamp_timezone,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                volume=candle.volume,
            )
            for candle in candles.candles
        )
        return HistoricalSeries(
            symbol=candles.symbol,
            bars=bars,
            source="finnhub",
            price_basis="provider_defined",
            timestamp_semantics="unix_seconds",
            caveats=(
                "Finnhub candle adjustment semantics are provider-defined for this endpoint.",
                "Do not merge these bars with Alpha Vantage unadjusted bars without explicit normalization.",
            ),
            retrieved_at=candles.retrieved_at,
            freshness="daily_eod",
        )


class HistoricalDataRouter:
    """Use Finnhub history first, then one explicit fallback provider.

    The router never concatenates or silently merges bars from different
    providers. A fallback result carries its own source and caveats.
    """

    def __init__(self, primary: HistoricalProvider, fallback: HistoricalProvider):
        self._primary = primary
        self._fallback = fallback

    def get_history(self, symbol: str, from_date: date, to_date: date) -> HistoricalSeries:
        try:
            return self._primary.get_history(symbol, from_date, to_date)
        except FinnhubError as primary_error:
            if not primary_error.fallback_allowed:
                raise HistoricalDataUnavailable(
                    "Historical data unavailable from Finnhub: "
                    f"{type(primary_error).__name__} ({primary_error.failure_classification})",
                    primary_error=primary_error,
                ) from primary_error
            try:
                fallback_result = self._fallback.get_history(symbol, from_date, to_date)
            except Exception as fallback_error:
                raise HistoricalDataUnavailable(
                    "Historical data unavailable from Finnhub and fallback provider: "
                    f"Finnhub={type(primary_error).__name__} ({primary_error.failure_classification}); "
                    f"fallback={type(fallback_error).__name__}",
                    primary_error=primary_error,
                    fallback_error=fallback_error,
                ) from fallback_error
            return replace(
                fallback_result,
                fallback_reason=(
                    "Finnhub history was unavailable "
                    f"({primary_error.failure_classification}); used {fallback_result.source}."
                ),
            )
