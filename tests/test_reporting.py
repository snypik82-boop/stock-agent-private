import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_agent.history import HistoricalBar, HistoricalSeries
from stock_agent.history_store import SQLiteHistoryStore
from stock_agent.reporting import build_daily_report, write_daily_report


NOW = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)


def make_series(symbol: str) -> HistoricalSeries:
    start = date(2026, 10, 17)
    bars = tuple(
        HistoricalBar(
            session_date=start + timedelta(days=index),
            timestamp=None,
            open=10 + index / 100,
            high=12 + index / 100,
            low=9 + index / 100,
            close=11 + index / 100,
            volume=100,
        )
        for index in range(60)
    )
    return HistoricalSeries(
        symbol=symbol,
        bars=bars,
        source="alpha_vantage",
        price_basis="unadjusted",
        timestamp_semantics="provider_session_date",
        retrieved_at=NOW,
        freshness="daily_eod",
    )


class DailyReportTests(unittest.TestCase):
    def test_report_marks_missing_symbols_and_writes_atomic_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            store.save(make_series("AAPL"))

            report = build_daily_report(
                store,
                ("AAPL", "MSFT"),
                date(2026, 12, 15),
                now=NOW,
            )
            json_path, markdown_path = write_daily_report(report, Path(directory) / "reports")

            self.assertEqual(report.status, "blocked")
            self.assertEqual(report.missing_symbols, ("MSFT",))
            self.assertEqual(report.fresh_count, 1)
            self.assertEqual(report.ready_signal_count, 1)
            self.assertTrue(json_path.exists())
            self.assertTrue(markdown_path.exists())

    def test_report_can_be_ready_with_full_fresh_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            store.save(make_series("AAPL"))

            report = build_daily_report(
                store,
                ("AAPL",),
                date(2026, 12, 15),
                now=NOW,
            )

            self.assertEqual(report.status, "ready")
            self.assertEqual(len(report.recommendations), 1)

    def test_stale_retrieval_is_not_counted_as_fresh_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            stale = make_series("AAPL")
            store.save(replace(stale, retrieved_at=NOW - timedelta(days=8)))

            report = build_daily_report(
                store,
                ("AAPL",),
                date(2026, 12, 15),
                now=NOW,
            )

            self.assertEqual(report.status, "blocked")
            self.assertEqual(report.fresh_count, 0)
            self.assertEqual(report.stale_symbols, ("AAPL",))


if __name__ == "__main__":
    unittest.main()
