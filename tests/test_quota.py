import unittest
from datetime import datetime, timezone

from stock_agent.quota import ProviderQuotaPolicy, QuotaConfigError


class ProviderQuotaPolicyTests(unittest.TestCase):
    def test_quota_period_uses_configured_timezone(self):
        policy = ProviderQuotaPolicy(timezone_name="America/New_York")

        self.assertEqual(
            policy.quota_period(datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc)),
            "2026-12-14",
        )
        self.assertEqual(
            policy.quota_period(datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc)),
            "2026-12-15",
        )

    def test_unknown_timezone_is_rejected(self):
        with self.assertRaises(QuotaConfigError):
            ProviderQuotaPolicy(timezone_name="Not/A_Timezone")


if __name__ == "__main__":
    unittest.main()
