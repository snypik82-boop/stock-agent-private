# Stock Agent

Private project repository for the stock agent.

This initial commit establishes the repository baseline.

## Finnhub connector

The read-only Finnhub connector uses the `FINNHUB_API_KEY` environment variable
and supports a health check, latest quotes, and historical OHLCV candles. It has
no trading or order-placement methods.

Historical fallback

`HistoricalDataRouter` tries Finnhub history first. If Finnhub history is
access-denied or otherwise unavailable, it uses Alpha Vantage's
`TIME_SERIES_DAILY` endpoint through `ALPHAVANTAGE_API_KEY`.

The router returns exactly one provider's bars. It never merges series from
different providers. Finnhub results are labeled with provider-defined price
semantics; Alpha Vantage daily results are labeled `unadjusted` and preserve the
provider's session dates without fabricating intraday timestamps. Callers must
not compare or combine the two price bases without explicit normalization.

## Provider policy and data contract

Finnhub is the first source for health checks, quotes, and historical candles.
The current Finnhub plan may deny historical-candle access; the router then uses
Alpha Vantage's `TIME_SERIES_DAILY` endpoint as the explicit EOD fallback. The
fallback is used only for classified access-denied, rate-limit, or unavailable
failures. Malformed or otherwise unclassified primary responses fail closed as
`HistoricalDataUnavailable` rather than silently switching sources.

All normalized results retain provenance and timing metadata:

- quotes and candle collections include `source`, UTC `retrieved_at`, freshness,
  and price-basis metadata;
- each historical bar retains its session date, optional timestamp, and
  timestamp timezone; Alpha Vantage session-date bars intentionally have no
  fabricated timestamp;
- historical series include `source`, `price_basis`, `timestamp_semantics`,
  `retrieved_at`, `freshness`, caveats, and any fallback reason;
- `HistoricalSeries.is_stale(max_age=...)` lets callers reject old data before
  calculating technical signals.

If both providers fail, the router raises `HistoricalDataUnavailable`; no
technical signals should be calculated from that result. ValuEdge is not a
runtime provider in this package because no cloud-accessible endpoint or
credential binding is configured.

Run the tests with:

```sh
python3 -m unittest discover -s tests -v
```

Example:

```python
from datetime import date

from stock_agent import FinnhubClient
from stock_agent import AlphaVantageClient, FinnhubHistoryProvider, HistoricalDataRouter

client = FinnhubClient()
health = client.health_check()
quote = client.get_quote("AAPL")
candles = client.get_candles("AAPL", "D", 1700000000, 1701000000)

history = HistoricalDataRouter(
    FinnhubHistoryProvider(client),
    AlphaVantageClient(),
).get_history("AAPL", date(2026, 12, 1), date(2026, 12, 14))
```
