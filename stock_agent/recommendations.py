"""Bounded, read-only recommendation ranking from technical signal snapshots.

This module ranks eligible long-only candidates. It does not place orders,
connect to a broker, or claim to forecast returns.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from .signals import SignalSnapshot


HORIZONS = ("short", "medium", "long")
RISK_PROFILES = ("balanced",)

_HORIZON_WEIGHTS = {
    "short": {"trend": 0.25, "momentum": 0.55, "volatility": 0.20},
    "medium": {"trend": 0.50, "momentum": 0.30, "volatility": 0.20},
    "long": {"trend": 0.65, "momentum": 0.15, "volatility": 0.20},
}
_TREND_SCORE = {"bullish": 1.0, "mixed": 0.5}
_MOMENTUM_SCORE = {"oversold": 0.90, "neutral": 0.80, "overbought": 0.30}
_VOLATILITY_SCORE = {"low": 1.0, "normal": 0.80, "high": 0.30}


class RecommendationError(Exception):
    """Base class for recommendation-policy failures."""


class RecommendationInputError(RecommendationError):
    """Raised when policy configuration or candidate inputs are invalid."""


@dataclass(frozen=True)
class RecommendationExclusion:
    symbol: str
    reason: str


@dataclass(frozen=True)
class Recommendation:
    symbol: str
    horizon: str
    score: float
    rationale: str
    source: str
    source_citation: str
    retrieved_at: datetime
    price_basis: str
    caveats: tuple[str, ...]


@dataclass(frozen=True)
class RecommendationResult:
    status: str
    horizon: str
    risk_profile: str
    requested_count: int
    recommendations: tuple[Recommendation, ...]
    exclusions: tuple[RecommendationExclusion, ...]
    generated_at: datetime
    caveats: tuple[str, ...]


@dataclass(frozen=True)
class RecommendationPolicy:
    """A deterministic, bounded, balanced-risk long-only ranking policy."""

    risk_profile: str = "balanced"
    default_count: int = 5
    max_count: int = 10

    def __post_init__(self) -> None:
        if self.risk_profile not in RISK_PROFILES:
            raise RecommendationInputError(
                f"risk_profile must be one of: {', '.join(RISK_PROFILES)}"
            )
        if isinstance(self.default_count, bool) or not isinstance(self.default_count, int):
            raise TypeError("default_count must be an integer")
        if isinstance(self.max_count, bool) or not isinstance(self.max_count, int):
            raise TypeError("max_count must be an integer")
        if self.default_count < 1 or self.max_count < 1:
            raise ValueError("recommendation counts must be positive")
        if self.default_count > self.max_count or self.max_count > 10:
            raise ValueError("default_count must not exceed max_count, and max_count must be at most 10")

    def rank(
        self,
        snapshots: Iterable[SignalSnapshot],
        *,
        horizon: str = "medium",
        count: int | None = None,
    ) -> RecommendationResult:
        """Rank eligible candidates and return at most the configured maximum."""

        if horizon not in HORIZONS:
            raise RecommendationInputError(f"horizon must be one of: {', '.join(HORIZONS)}")
        requested_count = self.default_count if count is None else count
        if isinstance(requested_count, bool) or not isinstance(requested_count, int):
            raise TypeError("count must be an integer")
        if requested_count < 1 or requested_count > self.max_count:
            raise ValueError(f"count must be between 1 and {self.max_count}")

        scored: list[tuple[float, SignalSnapshot]] = []
        exclusions: list[RecommendationExclusion] = []
        seen_symbols: set[str] = set()
        for snapshot in snapshots:
            if snapshot.symbol in seen_symbols:
                exclusions.append(RecommendationExclusion(snapshot.symbol, "duplicate symbol"))
                continue
            seen_symbols.add(snapshot.symbol)
            if not snapshot.ready:
                exclusions.append(RecommendationExclusion(snapshot.symbol, "signal snapshot is not ready"))
                continue
            if snapshot.trend == "bearish":
                exclusions.append(RecommendationExclusion(snapshot.symbol, "long-only policy excludes bearish trend"))
                continue
            if snapshot.trend not in _TREND_SCORE:
                exclusions.append(RecommendationExclusion(snapshot.symbol, "unsupported trend label"))
                continue
            if snapshot.momentum not in _MOMENTUM_SCORE:
                exclusions.append(RecommendationExclusion(snapshot.symbol, "unsupported momentum label"))
                continue
            if snapshot.volatility not in _VOLATILITY_SCORE:
                exclusions.append(RecommendationExclusion(snapshot.symbol, "unsupported volatility label"))
                continue
            score = self._score(snapshot, horizon)
            scored.append((score, snapshot))

        scored.sort(key=lambda item: (-item[0], item[1].symbol))
        recommendations = tuple(
            self._recommendation(snapshot, horizon, score)
            for score, snapshot in scored[:requested_count]
        )
        status = "ready" if recommendations else "no_eligible_candidates"
        return RecommendationResult(
            status=status,
            horizon=horizon,
            risk_profile=self.risk_profile,
            requested_count=requested_count,
            recommendations=recommendations,
            exclusions=tuple(exclusions),
            generated_at=datetime.now(timezone.utc),
            caveats=(
                "Scores are bounded heuristic rankings, not return forecasts.",
                "No valuation, social, or broker data was used.",
                "Recommendations are long-only and require manual review and execution.",
            ),
        )

    @staticmethod
    def _score(snapshot: SignalSnapshot, horizon: str) -> float:
        weights = _HORIZON_WEIGHTS[horizon]
        raw_score = (
            weights["trend"] * _TREND_SCORE[snapshot.trend]
            + weights["momentum"] * _MOMENTUM_SCORE[snapshot.momentum]
            + weights["volatility"] * _VOLATILITY_SCORE[snapshot.volatility]
        )
        return round(raw_score * 100.0, 2)

    @staticmethod
    def _recommendation(snapshot: SignalSnapshot, horizon: str, score: float) -> Recommendation:
        source_citation = (
            f"{snapshot.source}; retrieved_at={snapshot.retrieved_at.isoformat()}; "
            f"price_basis={snapshot.price_basis}"
        )
        rationale = (
            f"{horizon} horizon: {snapshot.trend} trend, "
            f"{snapshot.momentum} momentum, {snapshot.volatility} volatility."
        )
        return Recommendation(
            symbol=snapshot.symbol,
            horizon=horizon,
            score=score,
            rationale=rationale,
            source=snapshot.source,
            source_citation=source_citation,
            retrieved_at=snapshot.retrieved_at,
            price_basis=snapshot.price_basis,
            caveats=snapshot.caveats,
        )
