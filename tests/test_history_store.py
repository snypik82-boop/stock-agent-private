import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from stock_agent.history import HistoricalBar, HistoricalSeries
from stock_agent.history_store import SQLiteHistoryStore


class SQLiteHistoryStoreTests(unittest.TestCase):
    def test_round_trip_preserves_metadata_and_bars(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            series = HistoricalSeries(
                symbol="AAPL",
                bars=(
                    HistoricalBar(
                        session_date=date(2026, 12, 12),
                        timestamp=None,
                        open=10.0,
                        high=12.0,
                        low=9.0,
                        close=11.0,
                        volume=100.0,
                    ),
                ),
                source="alpha_vantage",
                price_basis="unadjusted",
                timestamp_semantics="provider_session_date",
                caveats=("test caveat",),
                fallback_reason="Finnhub access denied",
                retrieved_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
                freshness="daily_eod",
            )

            store.save(series)
            loaded = store.load("aapl")

            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.symbol, "AAPL")
            self.assertEqual(loaded.bars, series.bars)
            self.assertEqual(loaded.caveats, series.caveats)
            self.assertEqual(loaded.fallback_reason, series.fallback_reason)
            self.assertEqual(loaded.retrieved_at, series.retrieved_at)

    def test_load_can_filter_bars_without_provider_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            series = HistoricalSeries(
                symbol="MSFT",
                bars=tuple(
                    HistoricalBar(date(2026, 12, day), None, 10, 12, 9, 11, 100)
                    for day in (10, 11, 12)
                ),
                source="alpha_vantage",
                price_basis="unadjusted",
                timestamp_semantics="provider_session_date",
            )
            store.save(series)

            loaded = store.load("MSFT", from_date=date(2026, 12, 11), to_date=date(2026, 12, 12))

            self.assertEqual([bar.session_date.day for bar in loaded.bars], [11, 12])

    def test_load_many_returns_only_available_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            store.save(
                HistoricalSeries(
                    symbol="AAPL",
                    bars=(),
                    source="alpha_vantage",
                    price_basis="unadjusted",
                    timestamp_semantics="provider_session_date",
                )
            )

            self.assertEqual(tuple(store.load_many(["AAPL", "MSFT"])), ("AAPL",))

    def test_scan_state_and_lock_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            now = datetime(2026, 12, 14, tzinfo=timezone.utc)
            store.start_scan("run-1", date(2026, 12, 14), now)
            store.record_attempt(
                "run-1",
                "AAPL",
                attempted_at=now,
                status="success",
                source="alpha_vantage",
                latest_bar_date=date(2026, 12, 12),
            )
            self.assertTrue(store.acquire_scan_lock("owner-1", now))
            self.assertFalse(store.acquire_scan_lock("owner-2", now))
            store.release_scan_lock("owner-1")
            self.assertTrue(store.acquire_scan_lock("owner-2", now))

            state = store.get_scan_states(["AAPL"])["AAPL"]
            self.assertEqual(state.last_bar_date, date(2026, 12, 12))
            self.assertEqual(state.last_source, "alpha_vantage")


if __name__ == "__main__":
    unittest.main()
