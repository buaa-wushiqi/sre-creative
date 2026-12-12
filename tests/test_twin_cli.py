"""The public TwinLab commands should exercise the bundled scenario end to end."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from twinlab.cli import main


SCENARIO = Path(__file__).resolve().parents[1] / "twinlab" / "scenarios" / "checkout.json"


class TwinCliTests(unittest.TestCase):
    def test_validate_and_compare_expose_replayable_results(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["validate", str(SCENARIO)]), 0)
        self.assertEqual(json.loads(output.getvalue())["services"], 6)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["compare", str(SCENARIO)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(set(result["strategies"]), {"observe_only", "scale_inventory", "failover_inventory"})
        self.assertLess(
            result["strategies"]["scale_inventory"]["summary"]["failed_requests"],
            result["baseline"]["summary"]["failed_requests"],
        )

    def test_demo_writes_standalone_report(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.html"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["demo", "-o", str(path)]), 0)
            html = path.read_text(encoding="utf-8")
            self.assertIn("<svg", html)
            self.assertIn("inventory", html)
            self.assertNotIn("<script src=", html)


if __name__ == "__main__":
    unittest.main()
