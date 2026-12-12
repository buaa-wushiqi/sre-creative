"""Behavioral checks for incident detection and evidence."""

import unittest

from sre_agent import analyze


def sample(minute, metric, value, service="checkout"):
    return {
        "timestamp": f"2026-12-12T10:{minute:02d}:00Z",
        "service": service,
        "metric": metric,
        "value": value,
    }


class AnalyzeTests(unittest.TestCase):
    def test_correlates_related_signals_and_explains_a_baseline_spike(self):
        report = analyze(
            {
                "samples": [
                    sample(0, "latency_ms", 100),
                    sample(1, "latency_ms", 110),
                    sample(2, "latency_ms", 90),
                    sample(3, "latency_ms", 640),
                    sample(4, "cpu_percent", 92),
                ]
            }
        )

        self.assertEqual(report["summary"], {
            "samples_analyzed": 5,
            "anomalies_detected": 2,
            "incidents_created": 1,
        })
        incident = report["incidents"][0]
        self.assertEqual(incident["service"], "checkout")
        self.assertEqual(incident["severity"], "warning")
        self.assertIn("CPU saturation", incident["probable_cause"])
        self.assertEqual({item["metric"] for item in incident["evidence"]}, {"latency_ms", "cpu_percent"})
        latency = incident["evidence"][0]
        self.assertEqual(latency["baseline"], 100.0)
        self.assertEqual(latency["threshold"], 500.0)
        self.assertTrue(incident["recommendations"])

    def test_cold_start_error_rate_has_critical_incident(self):
        report = analyze({"samples": [sample(0, "error_rate", 0.25)]})
        self.assertEqual(report["summary"]["incidents_created"], 1)
        incident = report["incidents"][0]
        self.assertEqual(incident["severity"], "critical")
        self.assertIsNone(incident["evidence"][0]["baseline"])
        self.assertEqual(incident["evidence"][0]["threshold"], 0.05)

    def test_service_and_time_windows_separate_incidents(self):
        report = analyze({"samples": [
            sample(0, "cpu_percent", 90, "checkout"),
            sample(1, "cpu_percent", 90, "billing"),
            sample(7, "error_rate", 0.1, "checkout"),
        ]})
        self.assertEqual(report["summary"]["incidents_created"], 3)
        self.assertEqual([i["service"] for i in report["incidents"]], ["checkout", "billing", "checkout"])

    def test_normal_samples_do_not_create_incidents(self):
        report = analyze({"samples": [sample(0, "latency_ms", 100), sample(1, "cpu_percent", 40)]})
        self.assertEqual(report["summary"]["incidents_created"], 0)
        self.assertEqual(report["incidents"], [])

    def test_normal_baseline_raises_threshold_for_moderate_spike(self):
        report = analyze({"samples": [
            sample(0, "latency_ms", 300),
            sample(1, "latency_ms", 310),
            sample(2, "latency_ms", 290),
            sample(3, "latency_ms", 550),
        ]})
        self.assertEqual(report["summary"]["anomalies_detected"], 0)

    def test_rejects_invalid_samples_and_naive_times(self):
        bad_samples = [
            {**sample(0, "latency_ms", 100), "timestamp": "2026-12-12T10:00:00"},
            sample(0, "error_rate", 4),
            sample(0, "cpu_percent", True),
            sample(0, "cpu_percent", 10**1000),
            sample(0, [], 5),
        ]
        for bad_sample in bad_samples:
            with self.subTest(bad_sample=bad_sample), self.assertRaises(ValueError):
                analyze({"samples": [bad_sample]})


if __name__ == "__main__":
    unittest.main()
