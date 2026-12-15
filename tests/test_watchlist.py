import json
import tempfile
import unittest
from pathlib import Path

from stock_agent.watchlist import WatchlistConfigError, load_curated_watchlist


ROOT = Path(__file__).resolve().parents[1]


class CuratedWatchlistTests(unittest.TestCase):
    def test_default_watchlist_has_fifty_symbols_and_sector_diversity(self):
        watchlist = load_curated_watchlist(ROOT / "config" / "watchlist.json")

        self.assertEqual(len(watchlist.symbols), 50)
        self.assertEqual(len(set(watchlist.symbols)), 50)
        self.assertGreaterEqual(len({member.sector for member in watchlist.universe.members}), 8)
        self.assertEqual(watchlist.review_cadence_business_days, 5)

    def test_invalid_member_is_rejected_before_provider_use(self):
        payload = {
            "source": "test",
            "anchor_date": "2026-12-14",
            "review_cadence_business_days": 5,
            "members": [{"symbol": "BAD SYMBOL", "sector": "Technology", "exchange": "NASDAQ"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchlist.json"
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(WatchlistConfigError):
                load_curated_watchlist(path)


if __name__ == "__main__":
    unittest.main()
