"""Read-only Alpha Vantage daily-history client."""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .history import HistoricalBar, HistoricalSeries


DEFAULT_ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]{0,19}$")


class AlphaVantageError(Exception):
    """Base class for expected Alpha Vantage failures."""


class AlphaVantageConfigError(AlphaVantageError):
    """Raised when the Alpha Vantage key is missing."""


class AlphaVantageTransportError(AlphaVantageError):
    """Raised when Alpha Vantage could not be reached."""


class AlphaVantageHTTPError(AlphaVantageError):
    """Raised for an HTTP response outside the successful range."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        super().__init__(f"Alpha Vantage HTTP {status_code}: {detail}")


class AlphaVantageRateLimitError(AlphaVantageError):
    """Raised when Alpha Vantage reports a rate or entitlement limit."""


class AlphaVantageAPIError(AlphaVantageError):
    """Raised when Alpha Vantage returns an application-level error."""


class AlphaVantageClient:
    """Fetch daily OHLCV data using ``TIME_SERIES_DAILY``.

    Alpha Vantage's daily endpoint returns session dates rather than intraday
    timestamps. The client preserves those dates and does not fabricate a
    timestamp at midnight.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_ALPHA_VANTAGE_URL,
        outputsize: str = "compact",
        timeout: float = 10.0,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("ALPHAVANTAGE_API_KEY")
        self._api_key = key.strip() if key else ""
        self._base_url = base_url
        if outputsize not in {"compact", "full"}:
            raise ValueError("outputsize must be 'compact' or 'full'")
        self._outputsize = outputsize
        self._timeout = timeout
        self._opener = opener

    def get_daily_history(
        self,
        symbol: str,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> HistoricalSeries:
        """Return unadjusted daily OHLCV bars in the inclusive date range."""

        normalized_symbol = self._validate_symbol(symbol)
        if from_date and to_date and from_date > to_date:
            raise ValueError("from_date must be earlier than or equal to to_date")
        payload = self._request_json(
            {
                "function": "TIME_SERIES_DAILY",
                "symbol": normalized_symbol,
                "outputsize": self._outputsize,
            }
        )
        retrieved_at = datetime.now(timezone.utc)
        series_payload = payload.get("Time Series (Daily)")
        if not isinstance(series_payload, dict):
            raise AlphaVantageAPIError("Alpha Vantage daily series was missing")

        bars = []
        for session_date_text, values in series_payload.items():
            try:
                session_date = date.fromisoformat(session_date_text)
            except ValueError as exc:
                raise AlphaVantageAPIError("Alpha Vantage returned an invalid session date") from exc
            if from_date and session_date < from_date:
                continue
            if to_date and session_date > to_date:
                continue
            if not isinstance(values, dict):
                raise AlphaVantageAPIError("Alpha Vantage returned an invalid daily bar")
            try:
                bars.append(
                    HistoricalBar(
                        session_date=session_date,
                        timestamp=None,
                        open=float(values["1. open"]),
                        high=float(values["2. high"]),
                        low=float(values["3. low"]),
                        close=float(values["4. close"]),
                        volume=float(values["5. volume"]),
                        timestamp_timezone=None,
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise AlphaVantageAPIError("Alpha Vantage returned an incomplete daily bar") from exc

        if not bars:
            raise AlphaVantageAPIError("Alpha Vantage returned no bars for the requested range")
        bars.sort(key=lambda bar: bar.session_date)
        return HistoricalSeries(
            symbol=normalized_symbol,
            bars=tuple(bars),
            source="alpha_vantage",
            price_basis="unadjusted",
            timestamp_semantics="provider_session_date",
            caveats=(
                "TIME_SERIES_DAILY provides unadjusted daily OHLCV data.",
                "Alpha Vantage supplies session dates, not intraday timestamps; no timestamp was fabricated.",
            ),
            retrieved_at=retrieved_at,
            freshness="daily_eod",
        )

    def get_history(self, symbol: str, from_date: date, to_date: date) -> HistoricalSeries:
        """Provider-compatible alias used by ``HistoricalDataRouter``."""

        return self.get_daily_history(symbol, from_date, to_date)

    def _validate_symbol(self, symbol: str) -> str:
        if not isinstance(symbol, str):
            raise TypeError("symbol must be a string")
        normalized = symbol.strip().upper()
        if not normalized or not SYMBOL_PATTERN.fullmatch(normalized):
            raise ValueError("symbol contains unsupported characters")
        return normalized

    def _request_json(self, params: Mapping[str, object]) -> Mapping[str, Any]:
        if not self._api_key:
            raise AlphaVantageConfigError("ALPHAVANTAGE_API_KEY is not configured")
        query = dict(params)
        query["apikey"] = self._api_key
        request = Request(
            f"{self._base_url}?{urlencode(query)}",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                body = response.read()
        except HTTPError as exc:
            raise AlphaVantageHTTPError(exc.code, "request rejected") from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise AlphaVantageTransportError("Alpha Vantage request failed") from exc
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AlphaVantageAPIError("Alpha Vantage returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise AlphaVantageAPIError("Alpha Vantage returned an unexpected response")
        if payload.get("Note"):
            raise AlphaVantageRateLimitError("Alpha Vantage rate limit reached")
        if payload.get("Information"):
            raise AlphaVantageRateLimitError("Alpha Vantage access limit reached")
        if payload.get("Error Message"):
            raise AlphaVantageAPIError("Alpha Vantage rejected the request")
        return payload
