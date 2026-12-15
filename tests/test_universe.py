import unittest
from datetime import datetime, timezone

from stock_agent.universe import (
    UniverseCriteria,
    UniverseInputError,
    UniverseMember,
    build_candidate_universe,
)


RETRIEVED_AT = datetime(2026, 12, 14, tzinfo=timezone.utc)


def member(symbol, *, asset_type="stock", country="US", exchange="NASDAQ", **kwargs):
    return UniverseMember(
        symbol=symbol,
        asset_type=asset_type,
        country=country,
        exchange=exchange,
        retrieved_at=RETRIEVED_AT,
        **kwargs,
    )


class CandidateUniverseTests(unittest.TestCase):
    def test_filters_members_and_preserves_provenance(self):
        result = build_candidate_universe(
            [
                member("MSFT", average_daily_dollar_volume=2_000_000),
                member("AAPL", average_daily_dollar_volume=3_000_000),
                member("OTC", exchange="OTC", average_daily_dollar_volume=3_000_000),
                member("DEAD", is_active=False, average_daily_dollar_volume=3_000_000),
                member("ETF1", asset_type="etf", average_daily_dollar_volume=3_000_000),
            ],
            criteria=UniverseCriteria(
                asset_types=frozenset({"stock"}),
                exchanges=frozenset({"NASDAQ"}),
                min_average_daily_dollar_volume=1_000_000,
            ),
            source="configured_watchlist",
        )

        self.assertEqual(result.symbols, ("AAPL", "MSFT"))
        self.assertEqual(result.source, "configured_watchlist")
        self.assertIn("retrieved_at=", result.source_citation)
        self.assertEqual(len(result.exclusions), 3)
        self.assertIn("completeness is not inferred", " ".join(result.caveats))

    def test_limit_is_deterministic_and_excluded(self):
        result = build_candidate_universe(
            [member("ZZZ"), member("AAA"), member("MMM")],
            criteria=UniverseCriteria(limit=2),
        )

        self.assertEqual(result.symbols, ("AAA", "MMM"))
        self.assertEqual(result.exclusions[-1].symbol, "ZZZ")
        self.assertEqual(result.exclusions[-1].reason, "universe limit reached")

    def test_missing_liquidity_fails_closed_when_filter_requested(self):
        result = build_candidate_universe(
            [member("AAPL")],
            criteria=UniverseCriteria(min_average_daily_dollar_volume=1),
        )

        self.assertEqual(result.symbols, ())
        self.assertEqual(result.exclusions[0].reason, "insufficient or missing average dollar volume")

    def test_duplicate_and_invalid_members_are_rejected(self):
        with self.assertRaises(UniverseInputError):
            build_candidate_universe([member("AAPL"), member("aapl")])
        with self.assertRaises(UniverseInputError):
            build_candidate_universe([member("AAPL", asset_type="fund")])

    def test_empty_input_is_explicit_not_fabricated(self):
        result = build_candidate_universe([])

        self.assertEqual(result.symbols, ())
        self.assertEqual(result.exclusions, ())
        self.assertIn("not inferred", " ".join(result.caveats))


if __name__ == "__main__":
    unittest.main()
