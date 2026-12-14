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
