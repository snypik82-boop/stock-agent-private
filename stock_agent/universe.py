"""Configuration-driven US stock and ETF candidate universes.

The module intentionally does not claim to provide a complete market-wide
listing. Callers must supply members from an authoritative source or explicit
configuration before screening begins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable


SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.:-]{0,19}$")
ASSET_TYPES = frozenset({"stock", "etf"})


class UniverseError(Exception):
    """Base class for candidate-universe failures."""


class UniverseInputError(UniverseError):
    """Raised when configured universe members or criteria are invalid."""


@dataclass(frozen=True)
class UniverseMember:
    """A single explicitly sourced US stock or ETF candidate."""

    symbol: str
    asset_type: str
    country: str
    exchange: str
    name: str | None = None
    sector: str | None = None
    exposure_group: str | None = None
    is_active: bool = True
    is_tradable: bool = True
    average_daily_dollar_volume: float | None = None
    source: str = "configuration"
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class UniverseCriteria:
    """Eligibility filters for a candidate-universe snapshot."""

    asset_types: frozenset[str] = frozenset(ASSET_TYPES)
    exchanges: frozenset[str] = frozenset()
    country: str = "US"
    require_active: bool = True
    require_tradable: bool = True
    min_average_daily_dollar_volume: float | None = None
    excluded_symbols: frozenset[str] = frozenset()
    limit: int | None = None

    def __post_init__(self) -> None:
        normalized_asset_types = frozenset(value.lower() for value in self.asset_types)
        normalized_exchanges = frozenset(value.upper() for value in self.exchanges)
        normalized_exclusions = frozenset(value.upper() for value in self.excluded_symbols)
        object.__setattr__(self, "asset_types", normalized_asset_types)
        object.__setattr__(self, "exchanges", normalized_exchanges)
        object.__setattr__(self, "excluded_symbols", normalized_exclusions)
        if not normalized_asset_types.issubset(ASSET_TYPES):
            raise UniverseInputError("asset_types must contain only stock or etf")
        if not isinstance(self.country, str) or not self.country:
            raise UniverseInputError("country must be a non-empty string")
        if self.min_average_daily_dollar_volume is not None and self.min_average_daily_dollar_volume < 0:
            raise ValueError("min_average_daily_dollar_volume must not be negative")
        if self.limit is not None:
            if isinstance(self.limit, bool) or not isinstance(self.limit, int):
                raise TypeError("limit must be an integer")
            if self.limit < 1:
                raise ValueError("limit must be positive")


@dataclass(frozen=True)
class UniverseExclusion:
    symbol: str
    reason: str


@dataclass(frozen=True)
class UniverseSnapshot:
    """The screened, provenance-aware set of eligible candidates."""

    source: str
    retrieved_at: datetime
    criteria: UniverseCriteria
    members: tuple[UniverseMember, ...]
    exclusions: tuple[UniverseExclusion, ...]
    caveats: tuple[str, ...]

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(member.symbol for member in self.members)

    @property
    def source_citation(self) -> str:
        return f"{self.source}; retrieved_at={self.retrieved_at.isoformat()}"


def build_candidate_universe(
    members: Iterable[UniverseMember],
    *,
    criteria: UniverseCriteria | None = None,
    source: str = "configuration",
) -> UniverseSnapshot:
    """Validate and screen an explicitly supplied US stock/ETF member list."""

    if not isinstance(source, str) or not source.strip():
        raise UniverseInputError("source must be a non-empty string")
    selected_criteria = criteria or UniverseCriteria()
    retrieved_at = datetime.now(timezone.utc)
    normalized_members: list[UniverseMember] = []
    exclusions: list[UniverseExclusion] = []
    seen_symbols: set[str] = set()

    for member in members:
        _validate_member(member)
        symbol = member.symbol.strip().upper()
        if symbol in seen_symbols:
            raise UniverseInputError(f"duplicate universe symbol: {symbol}")
        seen_symbols.add(symbol)
        normalized_member = UniverseMember(
            symbol=symbol,
            asset_type=member.asset_type.lower(),
            country=member.country.upper(),
            exchange=member.exchange.upper(),
            name=member.name,
            sector=member.sector,
            exposure_group=member.exposure_group,
            is_active=member.is_active,
            is_tradable=member.is_tradable,
            average_daily_dollar_volume=member.average_daily_dollar_volume,
            source=member.source,
            retrieved_at=member.retrieved_at,
        )
        reason = _exclusion_reason(normalized_member, selected_criteria)
        if reason:
            exclusions.append(UniverseExclusion(symbol, reason))
        else:
            normalized_members.append(normalized_member)

    normalized_members.sort(key=lambda member: member.symbol)
    if selected_criteria.limit is not None:
        overflow = normalized_members[selected_criteria.limit :]
        normalized_members = normalized_members[: selected_criteria.limit]
        exclusions.extend(
            UniverseExclusion(member.symbol, "universe limit reached") for member in overflow
        )

    return UniverseSnapshot(
        source=source.strip(),
        retrieved_at=retrieved_at,
        criteria=selected_criteria,
        members=tuple(normalized_members),
        exclusions=tuple(exclusions),
        caveats=(
            "Universe membership is configuration/provider supplied; completeness is not inferred.",
            "No market-cap, liquidity, valuation, or corporate-action data is fabricated.",
        ),
    )


def _validate_member(member: UniverseMember) -> None:
    if not isinstance(member, UniverseMember):
        raise TypeError("members must contain UniverseMember values")
    symbol = member.symbol.strip().upper() if isinstance(member.symbol, str) else ""
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise UniverseInputError(f"invalid universe symbol: {member.symbol!r}")
    if member.asset_type.lower() not in ASSET_TYPES:
        raise UniverseInputError(f"unsupported asset type for {symbol}: {member.asset_type!r}")
    if not isinstance(member.country, str) or not member.country.strip():
        raise UniverseInputError(f"missing country for {symbol}")
    if not isinstance(member.exchange, str) or not member.exchange.strip():
        raise UniverseInputError(f"missing exchange for {symbol}")
    if member.average_daily_dollar_volume is not None and member.average_daily_dollar_volume < 0:
        raise UniverseInputError(f"negative average dollar volume for {symbol}")
    if member.retrieved_at.tzinfo is None or member.retrieved_at.utcoffset() is None:
        raise UniverseInputError(f"retrieved_at must be timezone-aware for {symbol}")


def _exclusion_reason(member: UniverseMember, criteria: UniverseCriteria) -> str | None:
    if member.symbol in criteria.excluded_symbols:
        return "explicitly excluded"
    if member.country != criteria.country.upper():
        return "not in the configured country"
    if member.asset_type not in criteria.asset_types:
        return "asset type not allowed"
    if criteria.exchanges and member.exchange not in criteria.exchanges:
        return "exchange not allowed"
    if criteria.require_active and not member.is_active:
        return "inactive security"
    if criteria.require_tradable and not member.is_tradable:
        return "not tradable"
    if (
        criteria.min_average_daily_dollar_volume is not None
        and (
            member.average_daily_dollar_volume is None
            or member.average_daily_dollar_volume < criteria.min_average_daily_dollar_volume
        )
    ):
        return "insufficient or missing average dollar volume"
    return None
