"""Persistent provider-quota policy for operational scans."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT = 18
DEFAULT_QUOTA_TIMEZONE = "America/New_York"


class QuotaConfigError(ValueError):
    """Raised when provider quota configuration is invalid."""


@dataclass(frozen=True)
class ProviderQuotaPolicy:
    """Define the provider, daily cap, and timezone used for quota periods."""

    provider: str = "alpha_vantage"
    daily_limit: int = DEFAULT_ALPHA_VANTAGE_DAILY_LIMIT
    timezone_name: str = DEFAULT_QUOTA_TIMEZONE

    def __post_init__(self) -> None:
        if not self.provider.strip():
            raise QuotaConfigError("provider must be non-empty")
        if isinstance(self.daily_limit, bool) or not isinstance(self.daily_limit, int):
            raise TypeError("daily_limit must be an integer")
        if self.daily_limit < 1:
            raise QuotaConfigError("daily_limit must be positive")
        try:
            ZoneInfo(self.timezone_name)
        except (ZoneInfoNotFoundError, TypeError) as exc:
            raise QuotaConfigError(f"unknown quota timezone: {self.timezone_name}") from exc

    def quota_period(self, now: datetime) -> str:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        return now.astimezone(ZoneInfo(self.timezone_name)).date().isoformat()
