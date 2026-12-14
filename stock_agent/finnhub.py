"""Small, read-only Finnhub API client.

The client intentionally implements no order or trading operations. API keys are
read from ``FINNHUB_API_KEY`` and are never included in exception messages.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


DEFAULT_BASE_URL = "https://finnhub.io/api/v1"
SUPPORTED_RESOLUTIONS = frozenset({"1", "5", "15", "30", "60", "D", "W", "M"})
SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]{0,19}$")


class FinnhubError(Exception):
    """Base class for expected Finnhub client failures."""

    failure_classification = "unknown"
    fallback_allowed = False


class FinnhubConfigError(FinnhubError):
    """Raised when the required API configuration is missing or invalid."""

    failure_classification = "unavailable"
    fallback_allowed = True


class FinnhubTransportError(FinnhubError):
    """Raised when the Finnhub request could not reach the service."""

    failure_classification = "unavailable"
    fallback_allowed = True


class FinnhubHTTPError(FinnhubError):
    """Raised for an HTTP response outside the successful range."""

    def __init__(self, status_code: int, detail: str, retry_after: float | None = None):
        self.status_code = status_code
        self.retry_after = retry_after
        if status_code in {401, 403}:
            self.failure_classification = "access_denied"
        elif status_code == 429:
            self.failure_classification = "rate_limit"
        elif status_code >= 500:
            self.failure_classification = "unavailable"
        else:
            self.failure_classification = "http_error"
        self.fallback_allowed = self.failure_classification in {
            "access_denied",
            "rate_limit",
            "unavailable",
        }
        super().__init__(f"Finnhub HTTP {status_code}: {detail}")


class FinnhubRateLimitError(FinnhubHTTPError):
    """Raised when Finnhub asks the caller to slow down."""


class FinnhubAPIError(FinnhubError):
    """Raised when Finnhub returns an application-level error."""

    failure_classification = "api_error"


class FinnhubNoDataError(FinnhubAPIError):
    """Raised when Finnhub has no history for the requested range."""

    failure_classification = "unavailable"
    fallback_allowed = True


@dataclass(frozen=True)
class HealthCheck:
    ok: bool
    detail: str


@dataclass(frozen=True)
class Quote:
    symbol: str
    current: float
    change: float | None
    percent_change: float | None
    high: float | None
    low: float | None
    open: float | None
    previous_close: float | None
    timestamp: int | None
    source: str = "finnhub"
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    timestamp_timezone: str = "UTC"
    freshness: str = "latest_quote"


@dataclass(frozen=True)
class Candle:
    timestamp: int
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    timestamp_timezone: str = "UTC"


@dataclass(frozen=True)
class Candles:
    symbol: str
    resolution: str
    candles: tuple[Candle, ...]
    source: str = "finnhub"
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    price_basis: str = "provider_defined"
    freshness: str = "historical_candle"


def _redact(value: object, api_key: str | None = None) -> str:
    text = str(value).replace("\n", " ").strip()
    if api_key:
        text = text.replace(api_key, "<redacted>")
    return text[:240]


def _optional_float(payload: Mapping[str, Any], key: str) -> float | None:
    value = payload.get(key)
    return None if value is None else float(value)


class FinnhubClient:
    """A throttled, read-only client for the Finnhub REST API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 10.0,
        min_interval_seconds: float = 0.0,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("FINNHUB_API_KEY")
        self._api_key = key.strip() if key else ""
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._min_interval_seconds = max(0.0, min_interval_seconds)
        self._opener = opener
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: float | None = None
        self._rate_lock = threading.Lock()

    def health_check(self, symbol: str = "AAPL") -> HealthCheck:
        """Check API reachability with a single quote request."""

        try:
            self.get_quote(symbol)
        except FinnhubError as exc:
            return HealthCheck(ok=False, detail=str(exc))
        return HealthCheck(ok=True, detail="Finnhub API is reachable")

    def get_quote(self, symbol: str) -> Quote:
        """Return the latest quote for a ticker symbol."""

        normalized_symbol = self._validate_symbol(symbol)
        payload = self._request_json("/quote", {"symbol": normalized_symbol})
        current = payload.get("c")
        if current is None:
            raise FinnhubAPIError("Finnhub quote response did not include a current price")
        return Quote(
            symbol=normalized_symbol,
            current=float(current),
            change=_optional_float(payload, "d"),
            percent_change=_optional_float(payload, "dp"),
            high=_optional_float(payload, "h"),
            low=_optional_float(payload, "l"),
            open=_optional_float(payload, "o"),
            previous_close=_optional_float(payload, "pc"),
            timestamp=int(payload["t"]) if payload.get("t") is not None else None,
        )

    def get_candles(
        self,
        symbol: str,
        resolution: str,
        from_timestamp: int,
        to_timestamp: int,
    ) -> Candles:
        """Return historical OHLCV candles for an epoch-second time range."""

        normalized_symbol = self._validate_symbol(symbol)
        normalized_resolution = str(resolution).upper()
        if normalized_resolution not in SUPPORTED_RESOLUTIONS:
            allowed = ", ".join(sorted(SUPPORTED_RESOLUTIONS))
            raise ValueError(f"resolution must be one of: {allowed}")
        if isinstance(from_timestamp, bool) or isinstance(to_timestamp, bool):
            raise TypeError("timestamps must be integers")
        if not isinstance(from_timestamp, int) or not isinstance(to_timestamp, int):
            raise TypeError("timestamps must be integers")
        if from_timestamp >= to_timestamp:
            raise ValueError("from_timestamp must be earlier than to_timestamp")

        payload = self._request_json(
            "/stock/candle",
            {
                "symbol": normalized_symbol,
                "resolution": normalized_resolution,
                "from": from_timestamp,
                "to": to_timestamp,
            },
        )
        if payload.get("s") == "no_data":
            raise FinnhubNoDataError("Finnhub returned no candle data for the requested range")
        if payload.get("s") != "ok":
            raise FinnhubAPIError("Finnhub candle response was not successful")

        timestamps = payload.get("t") or []
        opens = payload.get("o") or []
        highs = payload.get("h") or []
        lows = payload.get("l") or []
        closes = payload.get("c") or []
        volumes = payload.get("v") or []
        fields = (timestamps, opens, highs, lows, closes, volumes)
        if not all(len(field) == len(timestamps) for field in fields):
            raise FinnhubAPIError("Finnhub candle response had inconsistent series lengths")

        candles = tuple(
            Candle(
                timestamp=int(timestamps[index]),
                open=float(opens[index]),
                high=float(highs[index]),
                low=float(lows[index]),
                close=float(closes[index]),
                volume=float(volumes[index]),
            )
            for index in range(len(timestamps))
        )
        return Candles(
            symbol=normalized_symbol,
            resolution=normalized_resolution,
            candles=candles,
            retrieved_at=datetime.now(timezone.utc),
        )

    def _validate_symbol(self, symbol: str) -> str:
        if not isinstance(symbol, str):
            raise TypeError("symbol must be a string")
        normalized = symbol.strip().upper()
        if not normalized or not SYMBOL_PATTERN.fullmatch(normalized):
            raise ValueError("symbol contains unsupported characters")
        return normalized

    def _throttle(self) -> None:
        with self._rate_lock:
            now = self._monotonic()
            if self._last_request_at is not None:
                wait_for = self._min_interval_seconds - (now - self._last_request_at)
                if wait_for > 0:
                    self._sleep(wait_for)
                    now = self._monotonic()
            self._last_request_at = now

    def _request_json(self, path: str, params: Mapping[str, object]) -> Mapping[str, Any]:
        if not self._api_key:
            raise FinnhubConfigError("FINNHUB_API_KEY is not configured")
        self._throttle()
        query = dict(params)
        query["token"] = self._api_key
        request = Request(
            f"{self._base_url}/{path.lstrip('/')}?{urlencode(query)}",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                body = response.read()
        except HTTPError as exc:
            detail = self._error_detail(exc.read())
            retry_after = self._retry_after(exc.headers)
            if exc.code == 429:
                raise FinnhubRateLimitError(exc.code, detail, retry_after) from exc
            raise FinnhubHTTPError(exc.code, detail, retry_after) from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise FinnhubTransportError(
                f"Finnhub request failed: {_redact(exc, self._api_key)}"
            ) from exc

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FinnhubAPIError("Finnhub returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise FinnhubAPIError("Finnhub returned an unexpected response")
        if payload.get("error"):
            raise FinnhubAPIError(_redact(payload["error"], self._api_key))
        return payload

    def _error_detail(self, body: bytes) -> str:
        try:
            payload = json.loads(body.decode("utf-8"))
            if isinstance(payload, dict) and payload.get("error"):
                return _redact(payload["error"], self._api_key)
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        return "request rejected"

    @staticmethod
    def _retry_after(headers: Mapping[str, str] | None) -> float | None:
        if not headers:
            return None
        value = headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value).timestamp()
                return max(0.0, retry_at - time.time())
            except (TypeError, ValueError, OverflowError):
                return None
