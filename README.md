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

## Signal snapshots

`calculate_signal_snapshot` consumes a single normalized `HistoricalSeries` and
produces a read-only `SignalSnapshot` containing:

- fast and slow simple moving averages for descriptive trend context;
- RSI for descriptive momentum context;
- ATR and ATR percentage for descriptive volatility context;
- source, retrieval time, bar date, price basis, timestamp semantics, and
  caveats copied from the input series.

The default windows are 20 bars, 50 bars, 14 RSI periods, and 14 ATR periods.
Stale or empty history raises `SignalDataUnavailable`; malformed OHLCV data
raises `SignalInputError`. Fresh history with too few bars returns
`status="insufficient_data"` and `ready=False`. The module deliberately does
not create recommendations, orders, position sizes, or broker actions.

## Recommendation policy

`RecommendationPolicy` ranks ready signal snapshots for `short`, `medium`, or
`long` horizons. Its balanced profile uses horizon-specific weights for trend,
momentum, and volatility. It is explicitly long-only: bearish candidates are
excluded, insufficient snapshots are excluded, and unsupported indicator labels
fail closed rather than being scored.

The policy returns five recommendations by default and never more than ten.
Each result includes a bounded score, rationale, provider citation, retrieval
time, price basis, and caveats. An empty eligible set returns
`status="no_eligible_candidates"`; it never fabricates a pick. No valuation,
social, broker, or trading data is used.

## Alpha Vantage request controls

`AlphaVantageClient` caches identical history requests in memory for 15 minutes
and spaces distinct provider requests by 12 seconds by default. This reduces
duplicate calls and stays within common free-tier per-minute limits. Both values
are configurable with `cache_ttl_seconds` and `min_interval_seconds`; tests can
inject `sleep` and `monotonic` implementations. `force_refresh=True` bypasses
the cache but still honors throttling. The cache is process-local and is not a
replacement for the provider's daily quota.

## Candidate universe

`build_candidate_universe` screens an explicitly supplied list of US
`UniverseMember` records. It supports stock/ETF type filters, country and
exchange filters, active/tradable requirements, optional minimum average daily
dollar volume, explicit exclusions, and a deterministic size limit.

The package does not fabricate a complete market listing or liquidity values.
An empty input produces an empty snapshot with caveats, so callers must connect
an authoritative listing source before requesting broad-market recommendations.

## Persistent history and rotating scans

`SQLiteHistoryStore` persists normalized bars and provenance without storing API
keys or raw provider responses. It supports atomic series replacement, filtered
loads, and loading only the symbols already present locally. This store should
be used by scheduled runs because the Alpha Vantage client cache is process
local.

`RotatingScanPlanner` turns a universe snapshot into deterministic business-day
batches. With 50 symbols and a 20-request daily budget, it produces three
sector-distributed batches of 17, 17, and 16 symbols. Weekends produce an empty
plan and do not consume quota.

`ScanRunner` executes one plan sequentially, using a configured historical
provider, persistent scan state, and a SQLite lease. It skips symbols whose
latest stored bar is current, defers symbols in retry backoff, stops on provider
rate limits, records failures without secrets, and saves successful series
atomically. Its persistent provider-quota ledger reserves each request before
the network call, so repeated runs and process restarts cannot bypass the
configured daily cap. The default operational Alpha Vantage cap is 18 requests
per quota period, with the quota period interpreted in `America/New_York`.
Both values are configurable. The current deployment should pass
`AlphaVantageClient` directly for historical scans while Finnhub candle access
remains unavailable.

`latest_completed_session` avoids requesting the current session before the
configured end-of-day readiness time and skips weekends and US full-day market
holidays. The default market timezone is `America/New_York` and the default
readiness time is 18:00 local time.

## Operational daily scanner

The repository includes a versioned 50-stock watchlist at
`config/watchlist.json`. It contains sector labels and a five-business-day
membership-review cadence. Membership is intentionally curated and must be
reviewed by a human; the scanner does not infer a complete market listing or
silently add symbols.

The scanner can be run through the package entrypoint or directly from a
checkout. A dry run never needs an API key and never writes the database:

```sh
python3 -m stock_agent.cli scan --run-date 2026-12-14 --dry-run
```

An operational run uses `ALPHAVANTAGE_API_KEY`, stores normalized history in
`data/history.db` by default, and refreshes one batch of at most 17 symbols:

```sh
export ALPHAVANTAGE_API_KEY="..."
python3 -m stock_agent.cli scan
```

For a durable deployment, point the command at a persistent mount or set
`STOCK_AGENT_DB_PATH`. The quota settings can be configured with
`STOCK_AGENT_ALPHA_DAILY_LIMIT` and `STOCK_AGENT_QUOTA_TIMEZONE`.

The combined workflow scans and writes a coverage-aware report:

```sh
export STOCK_AGENT_DB_PATH="/Users/oleg.freger/Library/Application Support/StockAgent/history.db"
export STOCK_AGENT_REPORT_DIR="/Users/oleg.freger/Library/Application Support/StockAgent/reports"
python3 -m stock_agent.cli daily
```

Report-only mode never makes provider calls:

```sh
python3 -m stock_agent.cli report --run-date 2026-12-14
```

Reports are marked `ready`, `degraded`, or `blocked` based on fresh-history
coverage. Recommendations are not presented as a complete-universe result when
coverage is below the configured threshold. JSON and Markdown files are written
atomically to the report directory.

## Local macOS scheduling

The `ops/` directory contains templates for a local `launchd` job. Copy the
shell wrapper and plist to the application-data directory, replace each
`REPLACE_ME` path, and create a protected environment file outside the
repository:

```sh
mkdir -p "/Users/oleg.freger/Library/Application Support/StockAgent"
chmod 600 "/Users/oleg.freger/.stock-agent-env"
launchctl bootstrap "gui/$(id -u)" "/Users/oleg.freger/Library/LaunchAgents/com.stockagent.daily.plist"
```

The environment file should contain the local `ALPHAVANTAGE_API_KEY` export and
must not be committed. The scheduler runs at 19:00 local time; the Mac must be
awake and connected for the job to run.

The command emits machine-readable JSON. Exit code `0` means the run completed
or had no trading-day work; exit code `1` means a partial or failed scan that a
scheduler should alert on; exit code `2` means invalid configuration or a local
runtime error. A scheduler should invoke this command once per weekday and
retain the SQLite database between runs. Weekends produce a no-op plan.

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
