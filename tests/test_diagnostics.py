"""Diagnosis must be tied to observed signals and remain conservative."""

import unittest

from sre_agent.diagnostics import diagnose_snapshot


class DiagnosticsTests(unittest.TestCase):
    def test_correlates_pressure_blocking_replica_and_pod_churn(self):
        snapshot = {
            "collected_at": "2026-12-12T00:00:00Z",
            "postgres": {
                "total_connections": 96,
                "max_connections": 100,
                "blocking": [
                    {"blocker_pid": 42, "blocked_pid": 43, "wait_seconds": 70},
                    {"blocker_pid": 42, "blocked_pid": 44, "wait_seconds": 10},
                ],
                "long_running_queries": [{"pid": 42, "age_seconds": 420, "wait_event_type": None}],
                "idle_in_transaction": [],
                "replication": [{"application_name": "replica-1", "state": "streaming", "replay_lag_bytes": 70 * 1024 * 1024}],
            },
            "kubernetes": {"pods": [{"name": "db-0", "restart_count": 3, "phase": "Running"}]},
        }
        result = diagnose_snapshot(snapshot)
        codes = {finding["code"] for finding in result["findings"]}
        self.assertEqual(codes, {"connection_pressure", "lock_blocker", "long_query", "replica_lag", "pod_restarts"})
        self.assertEqual(result["status"], "critical")
        self.assertEqual(result["risk_score"], 100)
        blocker = next(f for f in result["findings"] if f["code"] == "lock_blocker")
        self.assertEqual(blocker["evidence"]["blocked_pids"], [43, 44])
        self.assertEqual(blocker["skill"], "postgres-lock-storm")

    def test_cumulative_counters_alone_do_not_indicate_an_incident(self):
        snapshot = {"postgres": {
            "total_connections": 2,
            "max_connections": 100,
            "stats": {"deadlocks": 100, "xact_rollback": 5000},
            "blocking": [],
            "long_running_queries": [],
            "idle_in_transaction": [],
            "replication": [],
        }}
        result = diagnose_snapshot(snapshot)
        self.assertEqual(result["status"], "healthy")
        self.assertEqual(result["findings"], [])

    def test_partial_collection_is_reported_as_degraded(self):
        result = diagnose_snapshot({"postgres": {"collection_errors": ["replication: insufficient privilege"]}})
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["collection_errors"], ["replication: insufficient privilege"])


if __name__ == "__main__":
    unittest.main()
