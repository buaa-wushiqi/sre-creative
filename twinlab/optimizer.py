"""Bounded counterfactual search over reversible SRE response plans.

The optimizer is a simulator client. It never executes an action against a
real service. All prices and outcomes are estimates from the supplied model.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from typing import Any

from .engine import simulate


_MAX_FAULTED_SERVICES = 8
_MAX_ATOMIC_ACTIONS = 24
_MAX_COMBINATIONS = 96


def _candidate_actions(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    duration = scenario["duration_minutes"]
    services = {service["name"]: service for service in scenario["services"]}
    faults_by_service: dict[str, list[dict[str, Any]]] = {}
    for fault in scenario.get("faults", []):
        faults_by_service.setdefault(fault["service"], []).append(fault)

    atoms: list[dict[str, Any]] = []
    ordered_services = sorted(
        faults_by_service,
        key=lambda service: (min(fault["at"] for fault in faults_by_service[service]), service),
    )[:_MAX_FAULTED_SERVICES]
    for name in ordered_services:
        service = services[name]
        faults = faults_by_service[name]
        first = min(fault["at"] for fault in faults)
        last = max(fault["until"] for fault in faults)
        # One minute for a human or controller to observe the fault; avoid a
        # retrospective intervention after it has already ended.
        at = first + 1
        if at >= last or at >= duration:
            continue

        worst_loss = max(
            (float(fault["value"]) for fault in faults if fault["type"] == "capacity_loss"),
            default=0.0,
        )
        replicas = service["replicas"]
        restoring_delta = (
            min(8, max(1, math.ceil(replicas * worst_loss / max(1 - worst_loss, 0.05))))
            if worst_loss else 2
        )
        for delta in sorted({1, restoring_delta}):
            atoms.append({"at": at, "type": "scale", "service": name, "replicas_delta": delta})
        for target in sorted(service.get("failover_targets", []))[:2]:
            atoms.append({"at": at, "type": "failover", "service": name, "target": target})
    return atoms[:_MAX_ATOMIC_ACTIONS]


def _plan_id(actions: list[dict[str, Any]]) -> str:
    if not actions:
        return "baseline"
    payload = json.dumps(actions, sort_keys=True, separators=(",", ":"))
    return "plan-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _dominates(left: dict[str, Any], right: dict[str, Any]) -> bool:
    a = (
        float(left["summary"]["failed_requests"]),
        float(left["incremental_cost"]),
        len(left["actions"]),
    )
    b = (
        float(right["summary"]["failed_requests"]),
        float(right["incremental_cost"]),
        len(right["actions"]),
    )
    return all(x <= y + 1e-9 for x, y in zip(a, b)) and any(
        x < y - 1e-9 for x, y in zip(a, b)
    )


def optimize(scenario: dict[str, Any], *, max_actions: int = 2) -> dict[str, Any]:
    """Evaluate up to two-action plans and recommend a Pareto-efficient one.

    The score uses simulated error-budget burn as its primary term, with a
    relative infrastructure cost penalty and a small plan-complexity penalty.
    The complete Pareto frontier is returned so operators can choose a
    different trade-off without losing visibility into dominated proposals.
    """
    if type(max_actions) is not int or not 0 <= max_actions <= 2:
        raise ValueError("max_actions must be an integer between 0 and 2")

    baseline_summary = simulate(scenario)["summary"]
    baseline_cost = float(baseline_summary["infrastructure_cost"])

    def make_plan(actions: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
        incremental = max(0.0, float(summary["infrastructure_cost"]) - baseline_cost)
        burn = float(summary["failed_requests"]) / max(
            float(summary["error_budget_allowed"]), 1.0
        )
        score = burn + 0.10 * incremental / max(baseline_cost, 1.0) + 0.01 * len(actions)
        return {
            "id": _plan_id(actions),
            "actions": actions,
            "summary": summary,
            "incremental_cost": round(incremental, 6),
            "score": round(score, 8),
        }

    baseline = make_plan([], baseline_summary)
    atoms = _candidate_actions(scenario) if max_actions else []
    action_sets: list[list[dict[str, Any]]] = [[atom] for atom in atoms]
    if max_actions >= 2:
        for pair in itertools.combinations(atoms, 2):
            if pair[0]["service"] == pair[1]["service"]:
                continue
            action_sets.append(list(pair))
            if len(action_sets) >= _MAX_ATOMIC_ACTIONS + _MAX_COMBINATIONS:
                break

    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for actions in action_sets:
        actions = sorted(actions, key=lambda item: (item["at"], item["service"], item["type"]))
        identifier = _plan_id(actions)
        if identifier in seen_ids:
            continue
        seen_ids.add(identifier)
        try:
            summary = simulate(scenario, actions)["summary"]
        except ValueError:
            # A failover can create an invalid dynamic dependency cycle; it
            # must not appear in the candidate list.
            continue
        candidates.append(make_plan(actions, summary))

    candidates.sort(key=lambda plan: (plan["score"], plan["id"]))
    plans = [baseline, *candidates]
    frontier = [
        plan for plan in plans
        if not any(_dominates(other, plan) for other in plans if other is not plan)
    ]
    frontier.sort(key=lambda plan: (plan["score"], plan["id"]))
    recommended = frontier[0]
    if recommended["id"] == "baseline":
        reason = "The modeled interventions do not improve error-budget burn enough to justify extra cost or complexity."
    else:
        avoided = baseline_summary["failed_requests"] - recommended["summary"]["failed_requests"]
        reason = (
            f"This counterfactual avoids about {avoided:.0f} failed requests "
            f"for {recommended['incremental_cost']:.3f} additional infrastructure-cost units."
        )
    return {
        "baseline": baseline,
        "candidates": candidates,
        "pareto_frontier": frontier,
        "recommended": recommended,
        "reason": reason,
        "objective": "minimize failed requests relative to SLO error budget, then incremental cost and action count",
    }
