import unittest
from datetime import date, datetime, timezone

from stock_agent.market_calendar import (
    is_trading_day,
    latest_completed_session,
    previous_trading_day,
    trading_days_between,
)


class MarketCalendarTests(unittest.TestCase):
    def test_current_session_is_not_completed_before_market_data_ready_time(self):
        before_close = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
        after_close = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)

        self.assertEqual(latest_completed_session(before_close), date(2026, 12, 14))
        self.assertEqual(latest_completed_session(after_close), date(2026, 12, 15))

    def test_weekend_and_christmas_observed_holiday_are_skipped(self):
        self.assertFalse(is_trading_day(date(2026, 12, 25)))
        self.assertEqual(previous_trading_day(date(2026, 12, 26)), date(2026, 12, 24))

    def test_trading_day_lag_excludes_weekends(self):
        self.assertEqual(trading_days_between(date(2026, 12, 14), date(2026, 12, 18)), 4)


if __name__ == "__main__":
    unittest.main()
