"""Counterfactual plans should improve modeled impact and expose trade-offs."""

import unittest

from twinlab.optimizer import optimize


def scenario(fault_type="capacity_loss", fault_value=0.8):
    return {
        "version": 1,
        "duration_minutes": 20,
        "traffic_per_minute": 1000,
        "slo_target": 0.999,
        "root_service": "edge",
        "services": [
            {"name": "edge", "replicas": 2, "capacity_per_replica_rpm": 1000,
             "base_latency_ms": 15, "cost_per_replica_hour": 1,
             "dependencies": ["cache"]},
            {"name": "cache", "replicas": 2, "capacity_per_replica_rpm": 1000,
             "base_latency_ms": 8, "cost_per_replica_hour": 1,
             "dependencies": [], "failover_targets": ["cache-backup"]},
            {"name": "cache-backup", "replicas": 2, "capacity_per_replica_rpm": 1000,
             "base_latency_ms": 10, "cost_per_replica_hour": 1,
             "dependencies": []},
        ],
        "faults": [{"at": 3, "until": 16, "service": "cache", "type": fault_type, "value": fault_value}],
    }


class OptimizerTests(unittest.TestCase):
    def test_recommends_a_plan_that_reduces_simulated_failures(self):
        result = optimize(scenario())
        self.assertGreater(result["baseline"]["summary"]["failed_requests"], 0)
        self.assertLess(
            result["recommended"]["summary"]["failed_requests"],
            result["baseline"]["summary"]["failed_requests"],
        )
        self.assertIn(result["recommended"], result["pareto_frontier"])
        self.assertTrue(result["recommended"]["actions"])

    def test_dominated_scaling_does_not_enter_frontier(self):
        modeled = scenario(fault_type="error_rate", fault_value=0.3)
        modeled["services"][1]["failover_targets"] = []
        result = optimize(modeled, max_actions=1)
        self.assertTrue(result["candidates"])
        self.assertEqual(result["recommended"]["id"], "baseline")
        self.assertEqual([plan["id"] for plan in result["pareto_frontier"]], ["baseline"])

    def test_search_is_deterministic_and_bounded(self):
        modeled = scenario()
        self.assertEqual(optimize(modeled), optimize(modeled))
        with self.assertRaises(ValueError):
            optimize(modeled, max_actions=3)


if __name__ == "__main__":
    unittest.main()
