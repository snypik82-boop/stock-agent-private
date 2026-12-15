import unittest
from datetime import date, datetime, timezone

from stock_agent.recommendations import RecommendationInputError, RecommendationPolicy
from stock_agent.signals import SignalSnapshot


def snapshot(symbol, trend="bullish", momentum="neutral", volatility="normal", ready=True):
    return SignalSnapshot(
        symbol=symbol,
        source="alpha_vantage",
        retrieved_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        as_of=date(2026, 12, 13),
        price_basis="unadjusted",
        timestamp_semantics="provider_session_date",
        status="ready" if ready else "insufficient_data",
        ready=ready,
        close=100.0,
        fast_sma=99.0 if ready else None,
        slow_sma=98.0 if ready else None,
        rsi=50.0 if ready else None,
        atr=2.0 if ready else None,
        atr_percent=2.0 if ready else None,
        trend=trend,
        momentum=momentum,
        volatility=volatility,
        caveats=("test data",),
    )


class RecommendationPolicyTests(unittest.TestCase):
    def test_policy_ranks_long_only_candidates_with_provenance(self):
        policy = RecommendationPolicy()
        result = policy.rank(
            [
                snapshot("AAPL", momentum="neutral"),
                snapshot("MSFT", momentum="oversold", volatility="low"),
                snapshot("TSLA", trend="bearish"),
                snapshot("NVDA", ready=False),
            ],
            horizon="medium",
        )

        self.assertEqual(result.status, "ready")
        self.assertEqual([item.symbol for item in result.recommendations], ["MSFT", "AAPL"])
        self.assertEqual(result.recommendations[0].horizon, "medium")
        self.assertEqual(result.recommendations[0].source, "alpha_vantage")
        self.assertIn("retrieved_at=", result.recommendations[0].source_citation)
        self.assertIn("long-only", " ".join(result.caveats))
        self.assertEqual(len(result.exclusions), 2)

    def test_policy_supports_three_horizons_and_caps_results(self):
        policy = RecommendationPolicy()
        candidates = [snapshot(f"SYM{index:02d}") for index in range(12)]

        for horizon in ("short", "medium", "long"):
            result = policy.rank(candidates, horizon=horizon, count=10)
            self.assertEqual(result.horizon, horizon)
            self.assertEqual(len(result.recommendations), 10)
            self.assertLessEqual(max(item.score for item in result.recommendations), 100.0)

    def test_no_eligible_candidates_returns_explicit_empty_result(self):
        result = RecommendationPolicy().rank(
            [snapshot("AAPL", trend="bearish"), snapshot("MSFT", ready=False)]
        )

        self.assertEqual(result.status, "no_eligible_candidates")
        self.assertEqual(result.recommendations, ())
        self.assertEqual(len(result.exclusions), 2)

    def test_invalid_policy_inputs_are_rejected(self):
        with self.assertRaises(RecommendationInputError):
            RecommendationPolicy(risk_profile="aggressive")
        with self.assertRaises(RecommendationInputError):
            RecommendationPolicy().rank([snapshot("AAPL")], horizon="intraday")
        with self.assertRaises(ValueError):
            RecommendationPolicy().rank([snapshot("AAPL")], count=11)

    def test_duplicate_symbols_are_excluded_deterministically(self):
        result = RecommendationPolicy().rank([snapshot("AAPL"), snapshot("AAPL")])

        self.assertEqual(len(result.recommendations), 1)
        self.assertEqual(result.exclusions[0].reason, "duplicate symbol")

    def test_unsupported_indicator_labels_are_excluded(self):
        result = RecommendationPolicy().rank([snapshot("AAPL", momentum="unknown")])

        self.assertEqual(result.status, "no_eligible_candidates")
        self.assertEqual(result.exclusions[0].reason, "unsupported momentum label")


if __name__ == "__main__":
    unittest.main()
