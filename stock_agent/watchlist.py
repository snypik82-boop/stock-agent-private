"""Load the versioned curated watchlist used by operational scans."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .universe import (
    UniverseCriteria,
    UniverseError,
    UniverseMember,
    UniverseSnapshot,
    build_candidate_universe,
)


class WatchlistConfigError(ValueError):
    """Raised when the curated watchlist configuration is invalid."""


@dataclass(frozen=True)
class CuratedWatchlist:
    """A validated, provenance-aware watchlist configuration."""

    source: str
    anchor_date: date
    review_cadence_business_days: int
    universe: UniverseSnapshot

    @property
    def symbols(self) -> tuple[str, ...]:
        return self.universe.symbols


def load_curated_watchlist(path: str | Path) -> CuratedWatchlist:
    """Load and validate a JSON watchlist without making provider calls."""

    config_path = Path(path)
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WatchlistConfigError(f"could not read watchlist: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise WatchlistConfigError(f"watchlist is not valid JSON: {config_path}") from exc
    if not isinstance(payload, dict):
        raise WatchlistConfigError("watchlist root must be an object")

    source = _required_string(payload, "source")
    anchor_date = _parse_date(payload.get("anchor_date"), "anchor_date")
    review_cadence = payload.get("review_cadence_business_days")
    if isinstance(review_cadence, bool) or not isinstance(review_cadence, int) or review_cadence < 1:
        raise WatchlistConfigError("review_cadence_business_days must be a positive integer")
    members_payload = payload.get("members")
    if not isinstance(members_payload, list) or not members_payload:
        raise WatchlistConfigError("members must be a non-empty list")

    retrieved_at = datetime.now(timezone.utc)
    members: list[UniverseMember] = []
    for index, item in enumerate(members_payload):
        if not isinstance(item, dict):
            raise WatchlistConfigError(f"members[{index}] must be an object")
        try:
            members.append(
                UniverseMember(
                    symbol=_required_string(item, "symbol", index).upper(),
                    asset_type=str(item.get("asset_type", "stock")).lower(),
                    country=str(item.get("country", "US")).upper(),
                    exchange=_required_string(item, "exchange", index).upper(),
                    name=item.get("name"),
                    sector=_required_string(item, "sector", index),
                    exposure_group=item.get("exposure_group"),
                    source=source,
                    retrieved_at=retrieved_at,
                )
            )
        except (TypeError, ValueError) as exc:
            raise WatchlistConfigError(f"invalid members[{index}]") from exc

    try:
        universe = build_candidate_universe(
            members,
            criteria=UniverseCriteria(asset_types=frozenset({"stock"}), country="US"),
            source=source,
        )
    except (TypeError, ValueError, UniverseError) as exc:
        raise WatchlistConfigError(f"watchlist members failed validation: {exc}") from exc
    if universe.exclusions:
        reasons = ", ".join(f"{item.symbol}: {item.reason}" for item in universe.exclusions)
        raise WatchlistConfigError(f"watchlist contains ineligible members: {reasons}")

    return CuratedWatchlist(
        source=source,
        anchor_date=anchor_date,
        review_cadence_business_days=review_cadence,
        universe=universe,
    )


def _required_string(payload: dict[str, Any], key: str, index: int | None = None) -> str:
    value = payload.get(key)
    label = f"members[{index}].{key}" if index is not None else key
    if not isinstance(value, str) or not value.strip():
        raise WatchlistConfigError(f"{label} must be a non-empty string")
    return value.strip()


def _parse_date(value: object, label: str) -> date:
    if not isinstance(value, str):
        raise WatchlistConfigError(f"{label} must be an ISO date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise WatchlistConfigError(f"{label} must be an ISO date") from exc
