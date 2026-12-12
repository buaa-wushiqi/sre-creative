"""The exported TwinLab report must show decisions without executing input."""

import unittest
from unittest.mock import patch

from twinlab.report import render_report


def result(availability, failures, burn, cost):
    return {
        "minutes": [
            {"minute": 0, "availability": 1.0, "latency_ms": 40, "failed_requests": 0, "service_metrics": {}},
            {"minute": 1, "availability": availability, "latency_ms": 100, "failed_requests": failures, "service_metrics": {}},
        ],
        "summary": {
            "total_requests": 2000,
            "availability": availability,
            "failed_requests": failures,
            "error_budget_allowed": 2,
            "error_budget_burn_ratio": burn,
            "infrastructure_cost": cost,
            "recovery_minute": None,
        },
    }


class ReportTests(unittest.TestCase):
    @patch("twinlab.report.simulate")
    def test_optimizer_report_renders_counterfactual_chart_and_pareto_table(self, simulate):
        baseline = result(0.8, 400, 200, 10)
        recommended = result(0.98, 40, 20, 12)
        simulate.side_effect = lambda _scenario, actions: recommended if actions else baseline
        scenario = {
            "name": "Checkout resilience",
            "slo_target": 0.999,
            "services": [
                {"name": "gateway", "dependencies": ["checkout"]},
                {"name": "checkout", "dependencies": []},
            ],
        }
        base_plan = {"id": "baseline", "actions": [], "summary": baseline["summary"]}
        scale_plan = {
            "id": "scale-checkout",
            "actions": [{"at": 3, "type": "scale", "service": "checkout", "replicas_delta": 2}],
            "summary": recommended["summary"],
        }
        html = render_report(scenario, {
            "baseline": base_plan,
            "recommended": scale_plan,
            "pareto_frontier": [base_plan, scale_plan],
            "reason": "Capacity recovers before the incident ends.",
        })
        self.assertIn("<svg", html)
        self.assertIn("polyline", html)
        self.assertIn("98.00%", html)
        self.assertIn("80.00%", html)
        self.assertIn("360", html)  # failed requests avoided
        self.assertIn("scale checkout +2 replicas at minute 3", html)
        self.assertIn("Capacity recovers before the incident ends.", html)
        self.assertEqual(simulate.call_count, 2)

    @patch("twinlab.report.simulate")
    def test_untrusted_labels_are_escaped_and_direct_results_need_no_resimulation(self, simulate):
        baseline = result(0.9, 100, 50, 1)
        better = result(1.0, 0, 0, 2)
        html = render_report({
            "name": "<script>alert(1)</script>",
            "services": [{"name": '<img src=x onerror=alert(1)>', "dependencies": ["<b>unsafe</b>"]}],
        }, {
            "baseline": baseline,
            "strategy": {**better, "name": '<svg onload="alert(1)">'},
            "reason": '<a href="javascript:alert(1)">click</a>',
        })
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn('<img src=x onerror=alert(1)>', html)
        self.assertNotIn('<svg onload="alert(1)">', html)
        self.assertNotIn('<a href="javascript:alert(1)">click</a>', html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertIn("&lt;svg onload=&quot;alert(1)&quot;&gt;", html)
        self.assertIn("&lt;a href=&quot;javascript:alert(1)&quot;&gt;click&lt;/a&gt;", html)
        simulate.assert_not_called()

    def test_missing_baseline_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "baseline"):
            render_report({}, {"recommended": {}})


if __name__ == "__main__":
    unittest.main()
