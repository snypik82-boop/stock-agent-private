import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from stock_agent.cli import main


ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def test_scan_dry_run_plans_without_api_key_or_database_write(self):
        with tempfile.TemporaryDirectory() as directory:
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        "scan",
                        "--watchlist",
                        str(ROOT / "config" / "watchlist.json"),
                        "--db",
                        str(Path(directory) / "history.db"),
                        "--run-date",
                        "2026-12-14",
                        "--dry-run",
                    ]
                )

            result = json.loads(output.getvalue())
            self.assertEqual(exit_code, 0)
            self.assertEqual(result["mode"], "dry_run")
            self.assertEqual(result["universe_size"], 50)
            self.assertEqual(result["batch_count"], 3)
            self.assertEqual(len(result["symbols"]), 17)
            self.assertFalse((Path(directory) / "history.db").exists())

    def test_daily_dry_run_uses_completed_session_planning_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        "daily",
                        "--watchlist",
                        str(ROOT / "config" / "watchlist.json"),
                        "--db",
                        str(Path(directory) / "history.db"),
                        "--run-date",
                        "2026-12-14",
                        "--dry-run",
                    ]
                )

            result = json.loads(output.getvalue())
            self.assertEqual(exit_code, 0)
            self.assertEqual(result["mode"], "dry_run")
            self.assertEqual(result["run_date"], "2026-12-14")
            self.assertFalse((Path(directory) / "history.db").exists())


if __name__ == "__main__":
    unittest.main()
