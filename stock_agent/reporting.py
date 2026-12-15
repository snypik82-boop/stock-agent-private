"""Coverage-aware daily reports from persisted history."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .history_store import SQLiteHistoryStore
from .market_calendar import trading_days_between
from .recommendations import Recommendation, RecommendationPolicy
from .signals import SignalDataUnavailable, SignalSnapshot, calculate_signal_snapshot


DEFAULT_REPORT_MAX_SESSION_LAG = 3
DEFAULT_REPORT_MIN_COVERAGE = 0.90
DEFAULT_REPORT_WARNING_COVERAGE = 0.70
DEFAULT_REPORT_MIN_HISTORY_BARS = 50


@dataclass(frozen=True)
class DailyReport:
    report_date: date
    status: str
    universe_size: int
    fresh_count: int
    coverage_ratio: float
    ready_signal_count: int
    missing_symbols: tuple[str, ...]
    stale_symbols: tuple[str, ...]
    insufficient_symbols: tuple[str, ...]
    recommendations: tuple[Recommendation, ...]
    generated_at: datetime
    caveats: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "report_date": self.report_date.isoformat(),
            "status": self.status,
            "universe_size": self.universe_size,
            "fresh_count": self.fresh_count,
            "coverage_ratio": self.coverage_ratio,
            "ready_signal_count": self.ready_signal_count,
            "missing_symbols": list(self.missing_symbols),
            "stale_symbols": list(self.stale_symbols),
            "insufficient_symbols": list(self.insufficient_symbols),
            "recommendations": [_recommendation_dict(item) for item in self.recommendations],
            "generated_at": self.generated_at.isoformat(),
            "caveats": list(self.caveats),
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Stock Agent Report — {self.report_date.isoformat()}",
            "",
            f"Status: **{self.status}**  ",
            f"Coverage: **{self.fresh_count}/{self.universe_size} ({self.coverage_ratio:.0%})**  ",
            f"Ready signals: **{self.ready_signal_count}**",
            "",
            "## Recommendations",
            "",
        ]
        if self.recommendations:
            lines.append("| Symbol | Score | Rationale |")
            lines.append("|---|---:|---|")
            for item in self.recommendations:
                lines.append(f"| {item.symbol} | {item.score:.2f} | {item.rationale} |")
        else:
            lines.append("No eligible recommendations were generated.")
        lines.extend(
            [
                "",
                "## Data quality",
                "",
                f"- Missing: {', '.join(self.missing_symbols) or 'none'}",
                f"- Stale: {', '.join(self.stale_symbols) or 'none'}",
                f"- Insufficient history: {', '.join(self.insufficient_symbols) or 'none'}",
                "",
                "## Caveats",
                "",
            ]
        )
        lines.extend(f"- {caveat}" for caveat in self.caveats)
        return "\n".join(lines) + "\n"


def build_daily_report(
    store: SQLiteHistoryStore,
    symbols: tuple[str, ...] | list[str],
    report_date: date,
    *,
    now: datetime | None = None,
    source: str = "alpha_vantage",
    max_session_lag: int = DEFAULT_REPORT_MAX_SESSION_LAG,
    min_coverage: float = DEFAULT_REPORT_MIN_COVERAGE,
    warning_coverage: float = DEFAULT_REPORT_WARNING_COVERAGE,
    min_history_bars: int = DEFAULT_REPORT_MIN_HISTORY_BARS,
    horizon: str = "medium",
    count: int = 5,
) -> DailyReport:
    if max_session_lag < 0:
        raise ValueError("max_session_lag must not be negative")
    if not 0 < warning_coverage <= min_coverage <= 1:
        raise ValueError("coverage thresholds must satisfy 0 < warning <= minimum <= 1")
    if min_history_bars < 1:
        raise ValueError("min_history_bars must be positive")
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")

    normalized_symbols = tuple(dict.fromkeys(symbol.strip().upper() for symbol in symbols))
    loaded = store.load_many(list(normalized_symbols), source=source)
    missing: list[str] = []
    stale: list[str] = []
    insufficient: list[str] = []
    snapshots: list[SignalSnapshot] = []
    fresh_count = 0

    for symbol in normalized_symbols:
        series = loaded.get(symbol)
        if series is None:
            missing.append(symbol)
            continue
        latest_bar_date = max((bar.session_date for bar in series.bars), default=None)
        if latest_bar_date is None or latest_bar_date > report_date:
            stale.append(symbol)
            continue
        session_lag = trading_days_between(latest_bar_date, report_date)
        if session_lag > max_session_lag:
            stale.append(symbol)
            continue
        try:
            snapshot = calculate_signal_snapshot(series, now=current_time)
        except SignalDataUnavailable:
            stale.append(symbol)
            continue
        fresh_count += 1
        if len(series.bars) < min_history_bars:
            insufficient.append(symbol)
            continue
        if not snapshot.ready:
            insufficient.append(symbol)
            continue
        snapshots.append(snapshot)

    coverage_ratio = fresh_count / len(normalized_symbols) if normalized_symbols else 0.0
    if not snapshots:
        status = "blocked"
    elif coverage_ratio >= min_coverage:
        status = "ready"
    elif coverage_ratio >= warning_coverage:
        status = "degraded"
    else:
        status = "blocked"
    recommendations = RecommendationPolicy().rank(snapshots, horizon=horizon, count=count)
    return DailyReport(
        report_date=report_date,
        status=status,
        universe_size=len(normalized_symbols),
        fresh_count=fresh_count,
        coverage_ratio=round(coverage_ratio, 4),
        ready_signal_count=len(snapshots),
        missing_symbols=tuple(missing),
        stale_symbols=tuple(stale),
        insufficient_symbols=tuple(insufficient),
        recommendations=recommendations.recommendations,
        generated_at=current_time,
        caveats=(
            "Coverage is based on the latest stored session date and may contain mixed as-of dates.",
            "Alpha Vantage daily history is unadjusted; corporate actions may affect indicators.",
            "Scores are bounded descriptive rankings, not return forecasts or trading instructions.",
        ),
    )


def write_daily_report(report: DailyReport, directory: str | Path) -> tuple[Path, Path]:
    """Atomically write JSON and Markdown report files."""

    output_directory = Path(directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    stem = output_directory / report.report_date.isoformat()
    json_path = stem.with_suffix(".json")
    markdown_path = stem.with_suffix(".md")
    _atomic_write(json_path, json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n")
    _atomic_write(markdown_path, report.to_markdown())
    return json_path, markdown_path


def _recommendation_dict(item: Recommendation) -> dict[str, object]:
    return {
        "symbol": item.symbol,
        "horizon": item.horizon,
        "score": item.score,
        "rationale": item.rationale,
        "source": item.source,
        "source_citation": item.source_citation,
        "retrieved_at": item.retrieved_at.isoformat(),
        "price_basis": item.price_basis,
        "caveats": list(item.caveats),
    }


def _atomic_write(path: Path, content: str) -> None:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            handle.write(content)
            temporary_path = Path(handle.name)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
