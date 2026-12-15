import unittest
from datetime import date, datetime, timedelta, timezone

from stock_agent.history import HistoricalBar, HistoricalSeries
from stock_agent.signals import (
    SignalDataUnavailable,
    SignalInputError,
    calculate_signal_snapshot,
)


def make_series(count=60, retrieved_at=None):
    bars = []
    for index in range(count):
        close = 100.0 + index
        bars.append(
            HistoricalBar(
                session_date=date(2026, 1, 1) + timedelta(days=index),
                timestamp=None,
                open=close - 0.5,
                high=close + 1.0,
                low=close - 1.0,
                close=close,
                volume=1000.0,
            )
        )
    return HistoricalSeries(
        symbol="AAPL",
        bars=tuple(bars),
        source="alpha_vantage",
        price_basis="unadjusted",
        timestamp_semantics="provider_session_date",
        retrieved_at=retrieved_at or datetime.now(timezone.utc),
        freshness="daily_eod",
    )


class SignalSnapshotTests(unittest.TestCase):
    def test_ready_snapshot_preserves_provenance_and_indicators(self):
        series = make_series()

        result = calculate_signal_snapshot(series)

        self.assertTrue(result.ready)
        self.assertEqual(result.status, "ready")
        self.assertEqual(result.source, "alpha_vantage")
        self.assertEqual(result.price_basis, "unadjusted")
        self.assertEqual(result.trend, "bullish")
        self.assertEqual(result.momentum, "overbought")
        self.assertEqual(result.volatility, "normal")
        self.assertAlmostEqual(result.fast_sma, 149.5)
        self.assertAlmostEqual(result.slow_sma, 134.5)
        self.assertAlmostEqual(result.rsi, 100.0)
        self.assertAlmostEqual(result.atr, 2.0)
        self.assertIn("descriptive only", " ".join(result.caveats))

    def test_insufficient_history_is_explicit_and_non_ready(self):
        result = calculate_signal_snapshot(make_series(count=10))

        self.assertFalse(result.ready)
        self.assertEqual(result.status, "insufficient_data")
        self.assertEqual(result.trend, "insufficient_data")
        self.assertIn("Insufficient history", " ".join(result.caveats))

    def test_stale_history_is_rejected(self):
        stale_time = datetime(2026, 12, 1, tzinfo=timezone.utc)

        with self.assertRaises(SignalDataUnavailable):
            calculate_signal_snapshot(
                make_series(retrieved_at=stale_time),
                now=datetime(2026, 12, 14, tzinfo=timezone.utc),
            )

    def test_invalid_bars_are_rejected(self):
        invalid = make_series(count=2)
        bars = list(invalid.bars)
        bars[1] = HistoricalBar(
            session_date=bars[0].session_date,
            timestamp=None,
            open=2,
            high=1,
            low=1,
            close=1,
            volume=1,
        )
        invalid = HistoricalSeries(
            symbol=invalid.symbol,
            bars=tuple(bars),
            source=invalid.source,
            price_basis=invalid.price_basis,
            timestamp_semantics=invalid.timestamp_semantics,
        )

        with self.assertRaises(SignalInputError):
            calculate_signal_snapshot(invalid)

    def test_invalid_window_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_signal_snapshot(make_series(), fast_window=20, slow_window=20)


if __name__ == "__main__":
    unittest.main()
