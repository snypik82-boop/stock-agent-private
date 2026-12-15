import unittest
from datetime import date

from stock_agent.scan_planner import RotatingScanPlanner
from stock_agent.universe import UniverseCriteria, UniverseMember, build_candidate_universe


def make_universe(count=50):
    sectors = ("technology", "financials", "healthcare", "industrials", "energy")
    members = tuple(
        UniverseMember(
            symbol=f"SYM{index:02d}",
            asset_type="stock" if index % 5 else "etf",
            country="US",
            exchange="NASDAQ",
            sector=sectors[index % len(sectors)],
        )
        for index in range(count)
    )
    return build_candidate_universe(members, criteria=UniverseCriteria())


class RotatingScanPlannerTests(unittest.TestCase):
    def test_rotates_all_symbols_in_three_business_days(self):
        planner = RotatingScanPlanner(
            make_universe(),
            anchor_date=date(2026, 12, 14),
            daily_batch_size=20,
            max_daily_requests=20,
        )

        first = planner.plan_for(date(2026, 12, 14))
        second = planner.plan_for(date(2026, 12, 15))
        third = planner.plan_for(date(2026, 12, 16))

        self.assertEqual(planner.batch_count, 3)
        self.assertEqual([len(plan.symbols) for plan in (first, second, third)], [17, 17, 16])
        self.assertEqual(set(first.symbols) | set(second.symbols) | set(third.symbols), set(make_universe().symbols))
        self.assertEqual(set(first.symbols) & set(second.symbols), set())
        self.assertTrue(all(plan.request_budget <= 20 for plan in (first, second, third)))

    def test_weekends_do_not_consume_a_batch(self):
        planner = RotatingScanPlanner(make_universe(10), anchor_date=date(2026, 12, 14))

        friday = planner.plan_for(date(2026, 12, 18))
        saturday = planner.plan_for(date(2026, 12, 19))
        monday = planner.plan_for(date(2026, 12, 21))

        self.assertTrue(friday.is_trading_day)
        self.assertFalse(saturday.is_trading_day)
        self.assertEqual(saturday.symbols, ())
        self.assertEqual(friday.batch_number, monday.batch_number)

    def test_batches_include_multiple_sectors_when_available(self):
        planner = RotatingScanPlanner(make_universe(), anchor_date=date(2026, 12, 14))

        plan = planner.plan_for(date(2026, 12, 14))

        self.assertGreaterEqual(len({member.sector for member in plan.members}), 4)

    def test_anchor_and_request_limits_are_validated(self):
        with self.assertRaises(ValueError):
            RotatingScanPlanner(make_universe(), anchor_date=date(2026, 12, 19))
        with self.assertRaises(ValueError):
            RotatingScanPlanner(make_universe(), anchor_date=date(2026, 12, 14), daily_batch_size=21, max_daily_requests=20)


if __name__ == "__main__":
    unittest.main()
