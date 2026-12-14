"""Read-only integrations for the stock agent."""

from .finnhub import (
    Candle,
    Candles,
    FinnhubAPIError,
    FinnhubClient,
    FinnhubConfigError,
    FinnhubError,
    FinnhubHTTPError,
    FinnhubNoDataError,
    FinnhubRateLimitError,
    FinnhubTransportError,
    HealthCheck,
    Quote,
)
from .alpha_vantage import (
    AlphaVantageAPIError,
    AlphaVantageClient,
    AlphaVantageConfigError,
    AlphaVantageError,
    AlphaVantageHTTPError,
    AlphaVantageRateLimitError,
    AlphaVantageTransportError,
)
from .history import (
    FinnhubHistoryProvider,
    HistoricalBar,
    HistoricalDataRouter,
    HistoricalDataUnavailable,
    HistoricalSeries,
)

__all__ = [
    "Candle",
    "Candles",
    "FinnhubAPIError",
    "FinnhubClient",
    "FinnhubConfigError",
    "FinnhubError",
    "FinnhubHTTPError",
    "FinnhubNoDataError",
    "FinnhubRateLimitError",
    "FinnhubTransportError",
    "HealthCheck",
    "Quote",
    "AlphaVantageAPIError",
    "AlphaVantageClient",
    "AlphaVantageConfigError",
    "AlphaVantageError",
    "AlphaVantageHTTPError",
    "AlphaVantageRateLimitError",
    "AlphaVantageTransportError",
    "FinnhubHistoryProvider",
    "HistoricalBar",
    "HistoricalDataRouter",
    "HistoricalDataUnavailable",
    "HistoricalSeries",
]
