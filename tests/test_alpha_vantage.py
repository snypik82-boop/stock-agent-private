import json
import unittest
from datetime import date
from urllib.parse import parse_qs, urlparse

from stock_agent.alpha_vantage import (
    AlphaVantageAPIError,
    AlphaVantageConfigError,
    AlphaVantageClient,
    AlphaVantageRateLimitError,
)


class FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self.body


class AlphaVantageClientTests(unittest.TestCase):
    def test_missing_configuration_is_explicit(self):
        client = AlphaVantageClient(api_key="", opener=lambda *args, **kwargs: None)

        with self.assertRaises(AlphaVantageConfigError):
            client.get_daily_history("AAPL")

    def test_daily_history_preserves_dates_and_marks_unadjusted_basis(self):
        requests = []

        def opener(request, timeout):
            requests.append(request)
            return FakeResponse(
                {
                    "Time Series (Daily)": {
                        "2026-12-12": {"1. open": "10", "2. high": "12", "3. low": "9", "4. close": "11", "5. volume": "100"},
                        "2026-12-11": {"1. open": "8", "2. high": "10", "3. low": "7", "4. close": "9", "5. volume": "90"},
                    }
                }
            )

        client = AlphaVantageClient(api_key="test-secret", opener=opener)
        result = client.get_daily_history("aapl", date(2026, 12, 11), date(2026, 12, 12))

        self.assertEqual(result.source, "alpha_vantage")
        self.assertEqual(result.price_basis, "unadjusted")
        self.assertEqual(result.bars[0].session_date, date(2026, 12, 11))
        self.assertIsNone(result.bars[0].timestamp)
        self.assertIsNone(result.bars[0].timestamp_timezone)
        self.assertEqual(result.freshness, "daily_eod")
        self.assertIsNotNone(result.retrieved_at.tzinfo)
        query = parse_qs(urlparse(requests[0].full_url).query)
        self.assertEqual(query["function"], ["TIME_SERIES_DAILY"])
        self.assertEqual(query["symbol"], ["AAPL"])
        self.assertEqual(query["apikey"], ["test-secret"])

    def test_alpha_vantage_rate_limit_is_explicit(self):
        client = AlphaVantageClient(
            api_key="test-secret",
            opener=lambda request, timeout: FakeResponse({"Note": "slow down"}),
        )

        with self.assertRaises(AlphaVantageRateLimitError):
            client.get_daily_history("AAPL")

    def test_alpha_vantage_api_error_is_explicit(self):
        client = AlphaVantageClient(
            api_key="test-secret",
            opener=lambda request, timeout: FakeResponse({"Error Message": "bad symbol"}),
        )

        with self.assertRaises(AlphaVantageAPIError):
            client.get_daily_history("AAPL")

    def test_history_cache_avoids_duplicate_provider_request(self):
        requests = []

        def opener(request, timeout):
            requests.append(request)
            return FakeResponse(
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
            )

        client = AlphaVantageClient(api_key="test-secret", opener=opener)
        first = client.get_daily_history("AAPL")
        second = client.get_daily_history("AAPL")

        self.assertIs(first, second)
        self.assertEqual(len(requests), 1)

    def test_force_refresh_bypasses_history_cache(self):
        requests = []

        def opener(request, timeout):
            requests.append(request)
            return FakeResponse(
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
            )

        client = AlphaVantageClient(
            api_key="test-secret",
            opener=opener,
            min_interval_seconds=0.0,
        )
        client.get_daily_history("AAPL")
        client.get_daily_history("AAPL", force_refresh=True)

        self.assertEqual(len(requests), 2)

    def test_distinct_requests_are_throttled(self):
        now = [0.0]
        sleeps = []

        def monotonic():
            return now[0]

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        def opener(request, timeout):
            return FakeResponse(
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
            )

        client = AlphaVantageClient(
            api_key="test-secret",
            opener=opener,
            min_interval_seconds=5.0,
            cache_ttl_seconds=0.0,
            sleep=sleep,
            monotonic=monotonic,
        )
        client.get_daily_history("AAPL")
        client.get_daily_history("MSFT")

        self.assertEqual(sleeps, [5.0])


if __name__ == "__main__":
    unittest.main()
