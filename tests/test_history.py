import unittest
from datetime import date, datetime, timedelta, timezone
import json

from stock_agent.alpha_vantage import AlphaVantageClient
from stock_agent.finnhub import FinnhubAPIError, FinnhubHTTPError
from stock_agent.history import (
    HistoricalBar,
    HistoricalDataRouter,
    HistoricalDataUnavailable,
    HistoricalSeries,
)


def series(source):
    return HistoricalSeries(
        symbol="AAPL",
        bars=(HistoricalBar(date(2026, 12, 12), None, 1, 2, 0, 1.5, 100),),
        source=source,
        price_basis="unadjusted",
        timestamp_semantics="provider_session_date",
    )


class HistoryRouterTests(unittest.TestCase):
    def test_router_reports_both_provider_failures_without_merging(self):
        class Primary:
            def get_history(self, symbol, from_date, to_date):
                raise FinnhubHTTPError(403, "request rejected")

        class Fallback:
            def get_history(self, symbol, from_date, to_date):
                raise RuntimeError("fallback unavailable")

        with self.assertRaises(HistoricalDataUnavailable) as context:
            HistoricalDataRouter(Primary(), Fallback()).get_history(
                "AAPL", date(2026, 12, 12), date(2026, 12, 12)
            )

        self.assertIn("Finnhub=FinnhubHTTPError", str(context.exception))
        self.assertIn("fallback=RuntimeError", str(context.exception))

    def test_fallback_is_used_after_finnhub_access_denied(self):
        class Primary:
            def get_history(self, symbol, from_date, to_date):
                raise FinnhubHTTPError(403, "request rejected")

        class Fallback:
            def get_history(self, symbol, from_date, to_date):
                return series("alpha_vantage")

        result = HistoricalDataRouter(Primary(), Fallback()).get_history(
            "AAPL", date(2026, 12, 12), date(2026, 12, 12)
        )

        self.assertEqual(result.source, "alpha_vantage")
        self.assertIn("Finnhub history was unavailable", result.fallback_reason)
        self.assertIn("access_denied", result.fallback_reason)
        self.assertEqual(len(result.bars), 1)

    def test_router_does_not_fallback_for_unclassified_primary_error(self):
        class Primary:
            def get_history(self, symbol, from_date, to_date):
                raise FinnhubAPIError("malformed response")

        class Fallback:
            def get_history(self, symbol, from_date, to_date):
                raise AssertionError("fallback must not be called")

        with self.assertRaises(HistoricalDataUnavailable) as context:
            HistoricalDataRouter(Primary(), Fallback()).get_history(
                "AAPL", date(2026, 12, 12), date(2026, 12, 12)
            )

        self.assertIsInstance(context.exception.primary_error, FinnhubAPIError)
        self.assertIn("api_error", str(context.exception))

    def test_series_reports_staleness_from_retrieval_time(self):
        result = HistoricalSeries(
            symbol="AAPL",
            bars=(),
            source="alpha_vantage",
            price_basis="unadjusted",
            timestamp_semantics="provider_session_date",
            retrieved_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
            freshness="daily_eod",
        )

        self.assertTrue(
            result.is_stale(
                max_age=timedelta(days=1),
                now=datetime(2026, 12, 14, tzinfo=timezone.utc),
            )
        )
        self.assertFalse(
            result.is_stale(
                max_age=timedelta(days=3),
                now=datetime(2026, 12, 14, tzinfo=timezone.utc),
            )
        )

    def test_successful_primary_does_not_call_fallback(self):
        class Primary:
            def get_history(self, symbol, from_date, to_date):
                return series("finnhub")

        class Fallback:
            def get_history(self, symbol, from_date, to_date):
                raise AssertionError("fallback must not be called")

        result = HistoricalDataRouter(Primary(), Fallback()).get_history(
            "AAPL", date(2026, 12, 12), date(2026, 12, 12)
        )

        self.assertEqual(result.source, "finnhub")
        self.assertIsNone(result.fallback_reason)

    def test_router_accepts_alpha_vantage_client_contract(self):
        class Primary:
            def get_history(self, symbol, from_date, to_date):
                raise FinnhubHTTPError(403, "request rejected")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def read(self):
                return json.dumps(
                    {
                        "Time Series (Daily)": {
                            "2026-12-12": {
                                "1. open": "10",
                                "2. high": "12",
                                "3. low": "9",
                                "4. close": "11",
                                "5. volume": "100",
                            }
                        }
                    }
                ).encode()

        fallback = AlphaVantageClient(api_key="test-secret", opener=lambda request, timeout: Response())
        result = HistoricalDataRouter(Primary(), fallback).get_history(
            "AAPL", date(2026, 12, 12), date(2026, 12, 12)
        )

        self.assertEqual(result.source, "alpha_vantage")
        self.assertEqual(result.price_basis, "unadjusted")


if __name__ == "__main__":
    unittest.main()
