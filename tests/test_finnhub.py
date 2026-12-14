import io
import json
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

from stock_agent.finnhub import (
    FinnhubAPIError,
    FinnhubClient,
    FinnhubConfigError,
    FinnhubNoDataError,
    FinnhubRateLimitError,
    FinnhubTransportError,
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


class FinnhubClientTests(unittest.TestCase):
    def test_health_check_reports_missing_configuration(self):
        client = FinnhubClient(api_key="", opener=lambda *args, **kwargs: None)

        result = client.health_check()

        self.assertFalse(result.ok)
        self.assertIn("FINNHUB_API_KEY", result.detail)

    def test_quote_is_parsed_and_token_is_sent_without_logging_it(self):
        requests = []

        def opener(request, timeout):
            requests.append(request)
            return FakeResponse(
                {"c": 101.25, "d": 1.5, "dp": 1.5, "h": 103, "l": 99, "o": 100, "pc": 99.75, "t": 1700000000}
            )

        client = FinnhubClient(api_key="test-secret", opener=opener)
        quote = client.get_quote("aapl")

        self.assertEqual(quote.symbol, "AAPL")
        self.assertEqual(quote.current, 101.25)
        self.assertEqual(quote.source, "finnhub")
        self.assertEqual(quote.timestamp_timezone, "UTC")
        self.assertIsNotNone(quote.retrieved_at.tzinfo)
        query = parse_qs(urlparse(requests[0].full_url).query)
        self.assertEqual(query["symbol"], ["AAPL"])
        self.assertEqual(query["token"], ["test-secret"])

    def test_candles_are_parsed(self):
        def opener(request, timeout):
            return FakeResponse(
                {"s": "ok", "t": [10, 20], "o": [1, 2], "h": [3, 4], "l": [0, 1], "c": [2, 3], "v": [100, 200]}
            )

        client = FinnhubClient(api_key="test-secret", opener=opener)
        candles = client.get_candles("MSFT", "D", 1, 100)

        self.assertEqual(candles.symbol, "MSFT")
        self.assertEqual(candles.resolution, "D")
        self.assertEqual(candles.candles[1].close, 3.0)
        self.assertEqual(candles.price_basis, "provider_defined")
        self.assertEqual(candles.candles[0].timestamp_timezone, "UTC")

    def test_invalid_symbol_is_rejected_before_request(self):
        client = FinnhubClient(api_key="test-secret", opener=lambda *args, **kwargs: None)

        with self.assertRaises(ValueError):
            client.get_quote("AAPL/INVALID")

    def test_no_data_is_classified_as_fallback_eligible(self):
        client = FinnhubClient(
            api_key="test-secret",
            opener=lambda request, timeout: FakeResponse({"s": "no_data"}),
        )

        with self.assertRaises(FinnhubNoDataError) as context:
            client.get_candles("AAPL", "D", 1, 2)
        self.assertEqual(context.exception.failure_classification, "unavailable")
        self.assertTrue(context.exception.fallback_allowed)

    def test_transport_error_is_classified_as_unavailable(self):
        def opener(request, timeout):
            raise URLError("offline")

        client = FinnhubClient(api_key="test-secret", opener=opener)

        with self.assertRaises(FinnhubTransportError) as context:
            client.get_quote("AAPL")
        self.assertEqual(context.exception.failure_classification, "unavailable")
        self.assertTrue(context.exception.fallback_allowed)

    def test_api_error_is_exposed_without_the_api_key(self):
        def opener(request, timeout):
            return FakeResponse({"error": "invalid API key"})

        client = FinnhubClient(api_key="test-secret", opener=opener)

        with self.assertRaises(FinnhubAPIError) as context:
            client.get_quote("AAPL")
        self.assertNotIn("test-secret", str(context.exception))

    def test_http_429_includes_retry_after(self):
        def opener(request, timeout):
            raise HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                {"Retry-After": "3"},
                io.BytesIO(b'{"error":"rate limit"}'),
            )

        client = FinnhubClient(api_key="test-secret", opener=opener)

        with self.assertRaises(FinnhubRateLimitError) as context:
            client.get_quote("AAPL")
        self.assertEqual(context.exception.retry_after, 3.0)
        self.assertNotIn("test-secret", str(context.exception))

    def test_client_throttles_requests(self):
        now = [0.0]
        sleeps = []

        def monotonic():
            return now[0]

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        def opener(request, timeout):
            return FakeResponse({"c": 1})

        client = FinnhubClient(
            api_key="test-secret",
            opener=opener,
            min_interval_seconds=1.0,
            sleep=sleep,
            monotonic=monotonic,
        )
        client.get_quote("AAPL")
        client.get_quote("MSFT")

        self.assertEqual(sleeps, [1.0])


if __name__ == "__main__":
    unittest.main()
