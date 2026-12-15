import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_agent.alpha_vantage import AlphaVantageRateLimitError
from stock_agent.history import HistoricalBar, HistoricalSeries
from stock_agent.history_store import SQLiteHistoryStore
from stock_agent.quota import ProviderQuotaPolicy
from stock_agent.scan_planner import RotatingScanPlanner
from stock_agent.scan_runner import ScanAlreadyRunning, ScanRunner
from stock_agent.universe import UniverseCriteria, UniverseMember, build_candidate_universe


NOW = datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc)


def make_plan(symbols):
    universe = build_candidate_universe(
        tuple(
            UniverseMember(symbol=symbol, asset_type="stock", country="US", exchange="NASDAQ")
            for symbol in symbols
        ),
        criteria=UniverseCriteria(),
    )
    return RotatingScanPlanner(universe, anchor_date=date(2026, 12, 14)).plan_for(date(2026, 12, 14))


class FakeProvider:
    def __init__(self, failures=None, stale_symbols=None):
        self.calls = []
        self.failures = set(failures or ())
        self.stale_symbols = set(stale_symbols or ())

    def get_history(self, symbol, from_date, to_date):
        self.calls.append(symbol)
        if symbol in self.failures:
            raise AlphaVantageRateLimitError("quota reached")
        bar_date = to_date - timedelta(days=1) if symbol in self.stale_symbols else to_date
        return HistoricalSeries(
            symbol=symbol,
            bars=(HistoricalBar(bar_date, None, 10, 12, 9, 11, 100),),
            source="alpha_vantage",
            price_basis="unadjusted",
            timestamp_semantics="provider_session_date",
            retrieved_at=NOW,
            freshness="daily_eod",
        )


class ScanRunnerTests(unittest.TestCase):
    def test_runner_refreshes_and_persists_successes(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            result = ScanRunner(provider, store, clock=lambda: NOW).run(make_plan(["AAPL", "MSFT"]))

            self.assertEqual(result.status, "complete")
            self.assertEqual(result.refreshed_symbols, ("AAPL", "MSFT"))
            self.assertEqual(result.provider_request_count, 2)
            self.assertIsNotNone(store.load("AAPL"))

    def test_runner_skips_fresh_history_on_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            runner = ScanRunner(provider, store, clock=lambda: NOW)
            plan = make_plan(["AAPL", "MSFT"])
            runner.run(plan)
            result = runner.run(plan)

            self.assertEqual(result.skipped_symbols, ("AAPL", "MSFT"))
            self.assertEqual(result.provider_request_count, 0)
            self.assertEqual(provider.calls, ["AAPL", "MSFT"])

    def test_rate_limit_stops_batch_and_defers_remaining_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider(failures={"MSFT"})
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            result = ScanRunner(provider, store, clock=lambda: NOW).run(make_plan(["AAPL", "MSFT", "NVDA"]))

            self.assertEqual(provider.calls, ["AAPL", "MSFT"])
            self.assertEqual(result.refreshed_symbols, ("AAPL",))
            self.assertEqual(result.deferred_symbols, ("NVDA",))
            self.assertEqual(result.failures[0].classification, "rate_limit")
            usage = store.get_provider_usage("alpha_vantage", "2026-12-14")
            self.assertEqual(usage.request_count, 2)

    def test_stale_provider_data_is_not_saved_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider(stale_symbols={"AAPL"})
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            result = ScanRunner(provider, store, clock=lambda: NOW).run(make_plan(["AAPL"]))

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failures[0].classification, "unavailable")
            self.assertIsNone(store.load("AAPL"))

    def test_scan_lock_prevents_concurrent_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            self.assertTrue(store.acquire_scan_lock("other", NOW))
            runner = ScanRunner(FakeProvider(), store, clock=lambda: NOW)

            with self.assertRaises(ScanAlreadyRunning):
                runner.run(make_plan(["AAPL"]))

    def test_persistent_quota_blocks_second_run_on_same_period(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            store = SQLiteHistoryStore(Path(directory) / "history.db")
            runner = ScanRunner(
                provider,
                store,
                max_daily_requests=2,
                quota_policy=ProviderQuotaPolicy(daily_limit=1),
                clock=lambda: NOW,
            )
            plan = make_plan(["AAPL", "MSFT"])

            first = runner.run(plan)
            second = runner.run(plan)

            self.assertEqual(first.refreshed_symbols, ("AAPL",))
            self.assertEqual(second.provider_request_count, 0)
            self.assertEqual(second.deferred_symbols, ("MSFT",))
            self.assertEqual(provider.calls, ["AAPL"])


if __name__ == "__main__":
    unittest.main()
