"""Command-line entrypoint for the read-only operational scanner."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .alpha_vantage import AlphaVantageClient
from .history_store import HistoryStoreError, SQLiteHistoryStore
from .scan_planner import RotatingScanPlanner
from .scan_runner import ScanRunner, ScanRunnerError
from .quota import DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT, DEFAULT_QUOTA_TIMEZONE, ProviderQuotaPolicy
from .watchlist import WatchlistConfigError, load_curated_watchlist


def main(argv: list[str] | None = None) -> int:
    try:
        parser = _build_parser()
        args = parser.parse_args(argv)
        return _run_scan(args)
    except (HistoryStoreError, OSError, ScanRunnerError, ValueError, WatchlistConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _run_scan(args: argparse.Namespace) -> int:
    watchlist = load_curated_watchlist(args.watchlist)
    run_date = date.fromisoformat(args.run_date) if args.run_date else datetime.now(timezone.utc).date()
    anchor_date = date.fromisoformat(args.anchor_date) if args.anchor_date else watchlist.anchor_date
    max_daily_requests = args.max_daily_requests
    daily_batch_size = args.daily_batch_size or min(17, max_daily_requests)
    planner = RotatingScanPlanner(
        watchlist.universe,
        anchor_date=anchor_date,
        daily_batch_size=daily_batch_size,
        max_daily_requests=max_daily_requests,
    )
    plan = planner.plan_for(run_date)
    if args.dry_run:
        _print_json(
            {
                "mode": "dry_run",
                "run_date": run_date.isoformat(),
                "universe_source": watchlist.source,
                "universe_size": len(watchlist.symbols),
                "review_cadence_business_days": watchlist.review_cadence_business_days,
                "batch_number": plan.batch_number,
                "batch_count": plan.batch_count,
                "is_trading_day": plan.is_trading_day,
                "symbols": list(plan.symbols),
                "request_budget": plan.request_budget,
            }
        )
        return 0

    runner = ScanRunner(
        AlphaVantageClient(),
        SQLiteHistoryStore(args.db),
        history_window_days=args.history_window_days,
        max_daily_requests=max_daily_requests,
        quota_policy=ProviderQuotaPolicy(
            daily_limit=max_daily_requests,
            timezone_name=args.quota_timezone,
        ),
    )
    result = runner.run(plan, force_refresh=args.force_refresh)
    _print_json(
        {
            "mode": "scan",
            "run_id": result.run_id,
            "run_date": result.run_date.isoformat(),
            "status": result.status,
            "requested_count": len(result.requested_symbols),
            "refreshed_symbols": list(result.refreshed_symbols),
            "skipped_symbols": list(result.skipped_symbols),
            "deferred_symbols": list(result.deferred_symbols),
            "failures": [failure.__dict__ for failure in result.failures],
            "provider_request_count": result.provider_request_count,
        }
    )
    return 0 if result.status in {"complete", "skipped", "empty"} else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the read-only stock history scanner")
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan = subparsers.add_parser("scan", help="refresh one quota-bounded watchlist batch")
    scan.add_argument("--watchlist", type=Path, default=Path("config/watchlist.json"))
    scan.add_argument(
        "--db",
        type=Path,
        default=Path(os.environ.get("STOCK_AGENT_DB_PATH", "data/history.db")),
        help="SQLite path; defaults to STOCK_AGENT_DB_PATH or data/history.db",
    )
    scan.add_argument("--run-date", help="calendar date in YYYY-MM-DD format; defaults to UTC today")
    scan.add_argument("--anchor-date", help="override the watchlist anchor date")
    scan.add_argument(
        "--max-daily-requests",
        type=_positive_int,
        default=_env_positive_int("STOCK_AGENT_ALPHA_DAILY_LIMIT", DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT),
    )
    scan.add_argument(
        "--quota-timezone",
        default=os.environ.get("STOCK_AGENT_QUOTA_TIMEZONE", DEFAULT_QUOTA_TIMEZONE),
    )
    scan.add_argument("--daily-batch-size", type=_positive_int)
    scan.add_argument("--history-window-days", type=_positive_int, default=180)
    scan.add_argument("--force-refresh", action="store_true")
    scan.add_argument("--dry-run", action="store_true", help="plan the batch without provider calls or database writes")
    return parser


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def _env_positive_int(name: str, fallback: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return fallback
    try:
        return _positive_int(value)
    except argparse.ArgumentTypeError as exc:
        raise ValueError(f"{name} must be positive") from exc


def _print_json(payload: dict[str, object]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
