"""Read-only technical signal snapshots from normalized historical bars.

This module describes market data. It does not produce recommendations, orders,
position sizes, or broker actions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .history import HistoricalBar, HistoricalSeries


DEFAULT_FAST_WINDOW = 20
DEFAULT_SLOW_WINDOW = 50
DEFAULT_RSI_PERIOD = 14
DEFAULT_ATR_PERIOD = 14
DEFAULT_MAX_AGE = timedelta(days=7)


class SignalError(Exception):
    """Base class for signal-calculation failures."""


class SignalInputError(SignalError):
    """Raised when historical bars violate the normalized input contract."""


class SignalDataUnavailable(SignalError):
    """Raised when data is empty or too stale to support signal calculations."""


@dataclass(frozen=True)
class SignalSnapshot:
    """A provenance-aware, descriptive snapshot of technical indicators."""

    symbol: str
    source: str
    retrieved_at: datetime
    as_of: date
    price_basis: str
    timestamp_semantics: str
    status: str
    ready: bool
    close: float
    fast_sma: float | None
    slow_sma: float | None
    rsi: float | None
    atr: float | None
    atr_percent: float | None
    trend: str
    momentum: str
    volatility: str
    caveats: tuple[str, ...]


def calculate_signal_snapshot(
    series: HistoricalSeries,
    *,
    fast_window: int = DEFAULT_FAST_WINDOW,
    slow_window: int = DEFAULT_SLOW_WINDOW,
    rsi_period: int = DEFAULT_RSI_PERIOD,
    atr_period: int = DEFAULT_ATR_PERIOD,
    max_age: timedelta = DEFAULT_MAX_AGE,
    now: datetime | None = None,
) -> SignalSnapshot:
    """Calculate descriptive trend, momentum, and volatility indicators.

    A stale or empty series raises ``SignalDataUnavailable``. A fresh series
    with too few bars returns a non-ready snapshot with ``status`` set to
    ``"insufficient_data"``; callers must not treat that snapshot as a trading
    recommendation.
    """

    _validate_windows(fast_window, slow_window, rsi_period, atr_period, max_age)
    bars = series.bars
    if not bars:
        raise SignalDataUnavailable("historical series contains no bars")
    if series.is_stale(max_age=max_age, now=now):
        raise SignalDataUnavailable(
            f"historical series is stale: retrieved_at={series.retrieved_at.isoformat()}"
        )
    _validate_bars(bars)

    closes = [bar.close for bar in bars]
    fast_sma = _simple_moving_average(closes, fast_window)
    slow_sma = _simple_moving_average(closes, slow_window)
    rsi = _relative_strength_index(closes, rsi_period)
    atr = _average_true_range(bars, atr_period)
    close = closes[-1]
    atr_percent = None if atr is None else (atr / close) * 100.0

    trend = _trend_label(close, fast_sma, slow_sma)
    momentum = _momentum_label(rsi)
    volatility = _volatility_label(atr_percent)
    missing = []
    if fast_sma is None:
        missing.append(f"fast SMA ({fast_window} bars)")
    if slow_sma is None:
        missing.append(f"slow SMA ({slow_window} bars)")
    if rsi is None:
        missing.append(f"RSI ({rsi_period} periods)")
    if atr is None:
        missing.append(f"ATR ({atr_period} periods)")

    caveats = list(series.caveats)
    caveats.append("Technical indicators are descriptive only; no recommendation or order intent is produced.")
    if missing:
        caveats.append("Insufficient history for: " + ", ".join(missing) + ".")

    return SignalSnapshot(
        symbol=series.symbol,
        source=series.source,
        retrieved_at=series.retrieved_at,
        as_of=bars[-1].session_date,
        price_basis=series.price_basis,
        timestamp_semantics=series.timestamp_semantics,
        status="ready" if not missing else "insufficient_data",
        ready=not missing,
        close=close,
        fast_sma=fast_sma,
        slow_sma=slow_sma,
        rsi=rsi,
        atr=atr,
        atr_percent=atr_percent,
        trend=trend,
        momentum=momentum,
        volatility=volatility,
        caveats=tuple(caveats),
    )


def _validate_windows(
    fast_window: int,
    slow_window: int,
    rsi_period: int,
    atr_period: int,
    max_age: timedelta,
) -> None:
    windows = {
        "fast_window": fast_window,
        "slow_window": slow_window,
        "rsi_period": rsi_period,
        "atr_period": atr_period,
    }
    if any(isinstance(value, bool) or not isinstance(value, int) for value in windows.values()):
        raise TypeError("indicator windows must be integers")
    if any(value < 1 for value in windows.values()):
        raise ValueError("indicator windows must be positive")
    if fast_window >= slow_window:
        raise ValueError("fast_window must be smaller than slow_window")
    if max_age < timedelta(0):
        raise ValueError("max_age must not be negative")


def _validate_bars(bars: tuple[HistoricalBar, ...]) -> None:
    for index, bar in enumerate(bars):
        if index and bar.session_date <= bars[index - 1].session_date:
            raise SignalInputError("historical bars must be ordered by unique session date")
        values = (bar.open, bar.high, bar.low, bar.close, bar.volume)
        if not all(math.isfinite(value) for value in values):
            raise SignalInputError("historical bars must contain finite numeric values")
        if bar.low <= 0 or bar.high < bar.low:
            raise SignalInputError("historical bars contain an invalid price range")
        if not bar.low <= bar.open <= bar.high or not bar.low <= bar.close <= bar.high:
            raise SignalInputError("open and close must fall within the high-low range")
        if bar.volume < 0:
            raise SignalInputError("historical bars cannot contain negative volume")


def _simple_moving_average(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def _relative_strength_index(values: list[float], period: int) -> float | None:
    if len(values) < period + 1:
        return None
    changes = [values[index] - values[index - 1] for index in range(1, len(values))]
    recent_changes = changes[-period:]
    gains = sum(change for change in recent_changes if change > 0)
    losses = sum(-change for change in recent_changes if change < 0)
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    relative_strength = (gains / period) / (losses / period)
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _average_true_range(bars: tuple[HistoricalBar, ...], period: int) -> float | None:
    if len(bars) < period + 1:
        return None
    true_ranges = []
    start = len(bars) - period
    for index in range(start, len(bars)):
        bar = bars[index]
        previous_close = bars[index - 1].close
        true_ranges.append(
            max(
                bar.high - bar.low,
                abs(bar.high - previous_close),
                abs(bar.low - previous_close),
            )
        )
    return sum(true_ranges) / period


def _trend_label(close: float, fast_sma: float | None, slow_sma: float | None) -> str:
    if fast_sma is None or slow_sma is None:
        return "insufficient_data"
    if close > fast_sma > slow_sma:
        return "bullish"
    if close < fast_sma < slow_sma:
        return "bearish"
    return "mixed"


def _momentum_label(rsi: float | None) -> str:
    if rsi is None:
        return "insufficient_data"
    if rsi >= 70:
        return "overbought"
    if rsi <= 30:
        return "oversold"
    return "neutral"


def _volatility_label(atr_percent: float | None) -> str:
    if atr_percent is None:
        return "insufficient_data"
    if atr_percent < 1:
        return "low"
    if atr_percent > 4:
        return "high"
    return "normal"
