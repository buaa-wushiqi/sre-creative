"""Deterministic service-graph simulation for counterfactual SRE decisions.

The twin intentionally models capacity, request failures, and dependency
propagation at minute resolution. It is a planning model, not a production
traffic or queueing emulator. Every strategy is replayed against the same
scenario without random variation so the comparison is reproducible.
"""

from __future__ import annotations

from collections import defaultdict
from math import isfinite
from typing import Any

from .model import validate_actions, validate_scenario


def _display_number(value: float) -> float:
    """Remove floating point noise without erasing very small error budgets."""
    return float(f"{value:.12g}")


def _effective_graph(services: dict[str, dict[str, Any]], routes: dict[str, str],
                     root: str) -> tuple[str, dict[str, list[str]], list[str]]:
    def resolve(name: str) -> str:
        seen: set[str] = set()
        while name in routes:
            if name in seen:
                raise ValueError("failover routes contain a cycle")
            seen.add(name)
            name = routes[name]
        return name

    root = resolve(root)
    graph: dict[str, list[str]] = {}
    order: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def walk(name: str) -> None:
        if name in visiting:
            raise ValueError("failover creates a dependency cycle")
        if name in visited:
            return
        visiting.add(name)
        children = [resolve(dependency) for dependency in services[name]["dependencies"]]
        graph[name] = children
        for child in children:
            walk(child)
        visiting.remove(name)
        visited.add(name)
        order.append(name)

    walk(root)
    for service in services:
        walk(resolve(service))
    order.reverse()  # each parent is before its dependencies
    return root, graph, order


def simulate(scenario: dict[str, Any], actions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Replay one response plan against a validated service and fault graph.

    ``scale`` actions change replica count immediately from their minute onward.
    ``failover`` redirects logical calls to a declared alternate physical
    service; the old replicas remain billed, and the alternate can saturate.
    Every physical service's dependencies run once per incoming call. Errors
    propagate to callers; latency sums across dependencies called in series.
    """
    checked = validate_scenario(scenario)
    selected_actions = validate_actions(checked, actions)
    services = {service["name"]: service for service in checked["services"]}
    faults = checked["faults"]
    replicas = {name: service["replicas"] for name, service in services.items()}
    routes: dict[str, str] = {}
    ordered_actions = sorted(enumerate(selected_actions), key=lambda pair: (pair[1]["at"], pair[0]))
    action_index = 0
    minute_rows: list[dict[str, Any]] = []
    total_failed = 0.0
    infrastructure_cost = 0.0
    traffic = checked["traffic_per_minute"]

    for minute in range(checked["duration_minutes"]):
        while action_index < len(ordered_actions) and ordered_actions[action_index][1]["at"] == minute:
            action = ordered_actions[action_index][1]
            if action["type"] == "scale":
                new_count = replicas[action["service"]] + action["replicas_delta"]
                if not 1 <= new_count <= 1000:
                    raise ValueError("scale action would leave replica count outside 1..1000")
                replicas[action["service"]] = new_count
            else:
                routes[action["service"]] = action["target"]
            action_index += 1

        root, graph, order = _effective_graph(services, routes, checked["root_service"])
        demand: dict[str, float] = defaultdict(float)
        demand[root] = float(traffic)
        for service in order:
            for dependency in graph[service]:
                demand[dependency] += demand[service]

        active_faults: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fault in faults:
            if fault["at"] <= minute < fault["until"]:
                active_faults[fault["service"]].append(fault)

        metrics: dict[str, dict[str, float]] = {}
        infrastructure_cost += sum(
            replicas[name] * service["cost_per_replica_hour"] / 60.0
            for name, service in services.items()
        )
        for name, service in services.items():
            capacity = float(replicas[name] * service["capacity_per_replica_rpm"])
            fault_success = 1.0
            latency_multiplier = 1.0
            for fault in active_faults[name]:
                if fault["type"] == "capacity_loss":
                    capacity *= 1.0 - fault["value"]
                elif fault["type"] == "error_rate":
                    fault_success *= 1.0 - fault["value"]
                else:
                    latency_multiplier *= fault["value"]
            if not isfinite(latency_multiplier):
                raise ValueError("combined latency multiplier exceeds the supported range")
            incoming = demand[name]
            saturation_error = 0.0 if incoming <= capacity else (1.0 - capacity / incoming)
            local_error = 1.0 - (1.0 - saturation_error) * fault_success
            utilization = incoming / capacity if capacity > 0 else (float("inf") if incoming else 0.0)
            # A bounded queueing penalty retains useful relative latency even
            # at saturation without returning infinity to downstream tools.
            queue_penalty = min(9.0, 0.2 * utilization / max(0.05, 1.0 - utilization))
            latency = service["base_latency_ms"] * (1.0 + queue_penalty) * latency_multiplier
            metrics[name] = {
                "demand_rpm": incoming,
                "capacity_rpm": _display_number(capacity),
                "local_error_rate": max(0.0, min(1.0, local_error)),
                "latency_ms": latency,
            }

        success: dict[str, float] = {}
        end_to_end_latency: dict[str, float] = {}
        for name in reversed(order):
            probability = 1.0 - metrics[name]["local_error_rate"]
            latency = metrics[name]["latency_ms"]
            for dependency in graph[name]:
                probability *= success[dependency]
                latency += end_to_end_latency[dependency]
            success[name] = max(0.0, min(1.0, probability))
            end_to_end_latency[name] = latency

        availability = success[root]
        failed = traffic * (1.0 - availability)
        total_failed += failed
        minute_rows.append({
            "minute": minute,
            "availability": availability,
            "latency_ms": end_to_end_latency[root],
            "failed_requests": failed,
            "service_metrics": metrics,
        })

    total_requests = float(traffic * checked["duration_minutes"])
    error_budget_allowed = total_requests * (1.0 - checked["slo_target"])
    first_fault = min((fault["at"] for fault in faults), default=0)
    missed = [row["minute"] for row in minute_rows[first_fault:]
              if row["availability"] < checked["slo_target"]]
    recovery_minute = (missed[-1] + 1 if missed and missed[-1] + 1 < len(minute_rows)
                       else (None if missed else first_fault))
    return {
        "root_service": checked["root_service"],
        "actions": selected_actions,
        "minutes": minute_rows,
        "summary": {
            "total_requests": total_requests,
            "failed_requests": _display_number(total_failed),
            "availability": _display_number(1.0 - total_failed / total_requests),
            "error_budget_allowed": _display_number(error_budget_allowed),
            "error_budget_burn_ratio": _display_number(total_failed / error_budget_allowed),
            "infrastructure_cost": _display_number(infrastructure_cost),
            "recovery_minute": recovery_minute,
        },
    }
