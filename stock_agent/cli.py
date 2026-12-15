"""Command-line entrypoints for the read-only operational scanner."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .alpha_vantage import AlphaVantageClient
from .history_store import HistoryStoreError, SQLiteHistoryStore
from .market_calendar import DEFAULT_MARKET_TIMEZONE, latest_completed_session
from .quota import DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT, DEFAULT_QUOTA_TIMEZONE, ProviderQuotaPolicy
from .reporting import build_daily_report, write_daily_report
from .scan_planner import RotatingScanPlanner
from .scan_runner import ScanRunResult, ScanRunner, ScanRunnerError
from .watchlist import WatchlistConfigError, load_curated_watchlist


def main(argv: list[str] | None = None) -> int:
    try:
        parser = _build_parser()
        args = parser.parse_args(argv)
        if args.command == "scan":
            return _run_scan(args)
        if args.command == "report":
            return _run_report(args)
        return _run_daily(args)
    except (HistoryStoreError, OSError, ScanRunnerError, ValueError, WatchlistConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _run_scan(args: argparse.Namespace) -> int:
    watchlist, plan = _build_plan(args)
    if args.dry_run:
        _print_plan(plan, watchlist)
        return 0
    store = SQLiteHistoryStore(args.db)
    result = _run_provider_scan(args, store, plan)
    _print_json({"mode": "scan", **_scan_dict(result)})
    return _scan_exit_code(result)


def _run_report(args: argparse.Namespace) -> int:
    watchlist = load_curated_watchlist(args.watchlist)
    report_date = _resolve_run_date(args)
    store = SQLiteHistoryStore(args.db)
    report = build_daily_report(
        store,
        watchlist.symbols,
        report_date,
        max_session_lag=args.max_session_lag,
        min_coverage=args.min_coverage,
        warning_coverage=args.warning_coverage,
        min_history_bars=args.min_history_bars,
        horizon=args.horizon,
        count=args.report_count,
    )
    json_path, markdown_path = write_daily_report(report, args.report_dir)
    _print_json(
        {
            "mode": "report",
            "report": report.to_dict(),
            "json_path": str(json_path),
            "markdown_path": str(markdown_path),
        }
    )
    return 0 if report.status == "ready" else 1


def _run_daily(args: argparse.Namespace) -> int:
    watchlist, plan = _build_plan(args)
    if args.dry_run:
        _print_plan(plan, watchlist)
        return 0
    store = SQLiteHistoryStore(args.db)
    scan_result = _run_provider_scan(args, store, plan)
    report = build_daily_report(
        store,
        watchlist.symbols,
        plan.run_date,
        max_session_lag=args.max_session_lag,
        min_coverage=args.min_coverage,
        warning_coverage=args.warning_coverage,
        min_history_bars=args.min_history_bars,
        horizon=args.horizon,
        count=args.report_count,
    )
    json_path, markdown_path = write_daily_report(report, args.report_dir)
    _print_json(
        {
            "mode": "daily",
            "scan": _scan_dict(scan_result),
            "report": report.to_dict(),
            "json_path": str(json_path),
            "markdown_path": str(markdown_path),
        }
    )
    return 0 if _scan_exit_code(scan_result) == 0 and report.status == "ready" else 1


def _build_plan(args: argparse.Namespace):
    watchlist = load_curated_watchlist(args.watchlist)
    run_date = _resolve_run_date(args)
    anchor_date = date.fromisoformat(args.anchor_date) if args.anchor_date else watchlist.anchor_date
    max_daily_requests = args.max_daily_requests
    daily_batch_size = args.daily_batch_size or min(17, max_daily_requests)
    planner = RotatingScanPlanner(
        watchlist.universe,
        anchor_date=anchor_date,
        daily_batch_size=daily_batch_size,
        max_daily_requests=max_daily_requests,
    )
    return watchlist, planner.plan_for(run_date)


def _resolve_run_date(args: argparse.Namespace) -> date:
    if args.run_date:
        return date.fromisoformat(args.run_date)
    return latest_completed_session(
        datetime.now(timezone.utc),
        market_timezone=getattr(args, "market_timezone", DEFAULT_MARKET_TIMEZONE),
    )


def _run_provider_scan(args: argparse.Namespace, store: SQLiteHistoryStore, plan) -> ScanRunResult:
    runner = ScanRunner(
        AlphaVantageClient(),
        store,
        history_window_days=args.history_window_days,
        max_daily_requests=args.max_daily_requests,
        quota_policy=ProviderQuotaPolicy(
            daily_limit=args.max_daily_requests,
            timezone_name=args.quota_timezone,
        ),
    )
    return runner.run(plan, force_refresh=args.force_refresh)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the read-only stock history scanner")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="refresh one quota-bounded watchlist batch")
    _add_scan_options(scan)
    scan.add_argument("--dry-run", action="store_true", help="plan without provider calls or database writes")

    report = subparsers.add_parser("report", help="build a report from persisted history without provider calls")
    _add_report_options(report)

    daily = subparsers.add_parser("daily", help="run one scan and build its daily report")
    _add_scan_options(daily)
    _add_report_options(daily, include_watchlist=False, include_db=False, include_run_date=False)
    daily.add_argument("--dry-run", action="store_true", help="plan without provider calls or database writes")
    return parser


def _add_scan_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--watchlist", type=Path, default=Path("config/watchlist.json"))
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.environ.get("STOCK_AGENT_DB_PATH", "data/history.db")),
        help="SQLite path; defaults to STOCK_AGENT_DB_PATH or data/history.db",
    )
    parser.add_argument("--run-date", help="completed session date in YYYY-MM-DD format")
    parser.add_argument("--anchor-date", help="override the watchlist anchor date")
    parser.add_argument(
        "--max-daily-requests",
        type=_positive_int,
        default=_env_positive_int("STOCK_AGENT_ALPHA_DAILY_LIMIT", DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT),
    )
    parser.add_argument(
        "--quota-timezone",
        default=os.environ.get("STOCK_AGENT_QUOTA_TIMEZONE", DEFAULT_QUOTA_TIMEZONE),
    )
    parser.add_argument("--market-timezone", default=DEFAULT_MARKET_TIMEZONE)
    parser.add_argument("--daily-batch-size", type=_positive_int)
    parser.add_argument("--history-window-days", type=_positive_int, default=180)
    parser.add_argument("--force-refresh", action="store_true")


def _add_report_options(
    parser: argparse.ArgumentParser,
    *,
    include_watchlist: bool = True,
    include_db: bool = True,
    include_run_date: bool = True,
) -> None:
    if include_watchlist:
        parser.add_argument("--watchlist", type=Path, default=Path("config/watchlist.json"))
    if include_db:
        parser.add_argument(
            "--db",
            type=Path,
            default=Path(os.environ.get("STOCK_AGENT_DB_PATH", "data/history.db")),
        )
    if include_run_date:
        parser.add_argument("--run-date", help="completed session date in YYYY-MM-DD format")
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=Path(os.environ.get("STOCK_AGENT_REPORT_DIR", "data/reports")),
    )
    parser.add_argument("--max-session-lag", type=_nonnegative_int, default=3)
    parser.add_argument("--min-coverage", type=_coverage, default=0.90)
    parser.add_argument("--warning-coverage", type=_coverage, default=0.70)
    parser.add_argument("--min-history-bars", type=_positive_int, default=50)
    parser.add_argument("--horizon", choices=("short", "medium", "long"), default="medium")
    parser.add_argument("--report-count", type=_positive_int, default=5)


def _scan_dict(result: ScanRunResult) -> dict[str, object]:
    return {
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


def _scan_exit_code(result: ScanRunResult) -> int:
    return 0 if result.status in {"complete", "skipped", "empty"} else 1


def _print_plan(plan, watchlist) -> None:
    _print_json(
        {
            "mode": "dry_run",
            "run_date": plan.run_date.isoformat(),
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


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return parsed


def _coverage(value: str) -> float:
    parsed = float(value)
    if not 0 < parsed <= 1:
        raise argparse.ArgumentTypeError("must be greater than 0 and at most 1")
    return parsed


def _env_positive_int(name: str, fallback: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return fallback
    try:
        return _positive_int(value)
    except (argparse.ArgumentTypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive") from exc


def _print_json(payload: dict[str, object]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
