"""Behavior checks for causal propagation and counterfactual actions."""

import unittest

from twinlab import simulate, validate_scenario


def fixture():
    return {
        "version": 1,
        "duration_minutes": 6,
        "traffic_per_minute": 800,
        "slo_target": 0.99,
        "root_service": "gateway",
        "services": [
            {"name": "gateway", "replicas": 1, "capacity_per_replica_rpm": 1000,
             "base_latency_ms": 20, "cost_per_replica_hour": 60, "dependencies": ["inventory"]},
            {"name": "inventory", "replicas": 1, "capacity_per_replica_rpm": 1000,
             "base_latency_ms": 40, "cost_per_replica_hour": 60, "dependencies": [],
             "failover_targets": ["inventory_backup"]},
            {"name": "inventory_backup", "replicas": 1, "capacity_per_replica_rpm": 400,
             "base_latency_ms": 50, "cost_per_replica_hour": 60, "dependencies": []},
        ],
        "faults": [{"at": 2, "until": 5, "service": "inventory",
                    "type": "capacity_loss", "value": 0.8}],
    }


class TwinEngineTests(unittest.TestCase):
    def test_leaf_capacity_loss_propagates_to_user_facing_availability(self):
        result = simulate(fixture())
        self.assertEqual(result["minutes"][0]["availability"], 1.0)
        self.assertAlmostEqual(result["minutes"][2]["availability"], 0.25)
        self.assertAlmostEqual(result["minutes"][2]["failed_requests"], 600)
        self.assertAlmostEqual(result["minutes"][2]["service_metrics"]["inventory"]["capacity_rpm"], 200)
        self.assertEqual(result["summary"]["recovery_minute"], 5)
        self.assertGreater(result["summary"]["error_budget_burn_ratio"], 1)

    def test_scaling_restores_capacity_but_consumes_more_cost(self):
        scenario = fixture()
        baseline = simulate(scenario)
        action = [{"at": 3, "type": "scale", "service": "inventory", "replicas_delta": 3}]
        scaled = simulate(scenario, action)
        self.assertAlmostEqual(scaled["minutes"][3]["availability"], 1.0)
        self.assertLess(scaled["summary"]["failed_requests"], baseline["summary"]["failed_requests"])
        self.assertGreater(scaled["summary"]["infrastructure_cost"], baseline["summary"]["infrastructure_cost"])
        self.assertEqual(scaled, simulate(scenario, action))

    def test_failover_can_improve_service_but_overload_backup(self):
        result = simulate(fixture(), [{"at": 3, "type": "failover", "service": "inventory", "target": "inventory_backup"}])
        self.assertAlmostEqual(result["minutes"][3]["availability"], 0.5)
        self.assertEqual(result["minutes"][3]["service_metrics"]["inventory_backup"]["demand_rpm"], 800)
        self.assertEqual(result["minutes"][3]["service_metrics"]["inventory"]["demand_rpm"], 0)

    def test_latency_fault_changes_root_latency_without_false_errors(self):
        scenario = fixture()
        scenario["faults"] = [{"at": 1, "until": 3, "service": "inventory",
                               "type": "latency_multiplier", "value": 3}]
        result = simulate(scenario)
        self.assertEqual(result["minutes"][1]["availability"], 1.0)
        self.assertGreater(result["minutes"][1]["latency_ms"], result["minutes"][0]["latency_ms"])

    def test_validates_graph_actions_and_scenario_strategies(self):
        scenario = fixture()
        scenario["strategies"] = {"baseline": [], "early_scale": [
            {"at": 0, "type": "scale", "service": "inventory", "replicas_delta": 1}
        ]}
        checked = validate_scenario(scenario)
        self.assertEqual(checked["strategies"]["early_scale"][0]["at"], 0)
        checked["services"][0]["name"] = "changed"
        self.assertEqual(scenario["services"][0]["name"], "gateway")

        bad_cycle = fixture()
        bad_cycle["services"][1]["dependencies"] = ["gateway"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            simulate(bad_cycle)
        with self.assertRaisesRegex(ValueError, "not allowed"):
            simulate(fixture(), [{"at": 0, "type": "failover", "service": "gateway", "target": "inventory_backup"}])

    def test_dynamic_failover_dependency_cycle_is_rejected(self):
        scenario = fixture()
        scenario["services"][1]["failover_targets"] = ["inventory_backup"]
        scenario["services"][2]["dependencies"] = ["inventory"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            simulate(scenario, [{"at": 0, "type": "failover", "service": "inventory", "target": "inventory_backup"}])


if __name__ == "__main__":
    unittest.main()
