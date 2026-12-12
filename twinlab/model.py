"""Validate the bounded, JSON-compatible TwinLab scenario contract."""

from __future__ import annotations

import copy
import math
import re
from typing import Any


_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_FAULT_TYPES = {"capacity_loss", "error_rate", "latency_multiplier"}
_ACTION_TYPES = {"scale", "failover"}


def _integer(value: Any, label: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _number(value: Any, label: str, *, minimum: float = 0.0,
            maximum: float | None = None, exclusive_minimum: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(result) or result < minimum or (exclusive_minimum and result == minimum):
        raise ValueError(f"{label} is outside its allowed range")
    if maximum is not None and result > maximum:
        raise ValueError(f"{label} is outside its allowed range")
    return result


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f"{label} must be a simple service identifier")
    return value


def _dependency_order(services: dict[str, dict[str, Any]]) -> None:
    visited: set[str] = set()
    visiting: set[str] = set()

    def walk(name: str) -> None:
        if name in visiting:
            raise ValueError("service dependencies contain a cycle")
        if name in visited:
            return
        visiting.add(name)
        for dependency in services[name]["dependencies"]:
            walk(dependency)
        visiting.remove(name)
        visited.add(name)

    for service in services:
        walk(service)


def validate_actions(scenario: dict[str, Any], actions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Validate remediation actions without running them or changing a scenario."""
    if actions is None:
        return []
    if not isinstance(actions, list) or len(actions) > 1000:
        raise ValueError("actions must be an array of at most 1000 items")
    services = {service["name"]: service for service in scenario["services"]}
    duration = scenario["duration_minutes"]
    checked = []
    for position, raw in enumerate(actions):
        if not isinstance(raw, dict):
            raise ValueError(f"action {position} must be an object")
        kind = raw.get("type")
        if not isinstance(kind, str) or kind not in _ACTION_TYPES:
            raise ValueError(f"action {position} has an unknown type")
        at = _integer(raw.get("at"), f"action {position}.at", minimum=0, maximum=duration - 1)
        service = _name(raw.get("service"), f"action {position}.service")
        if service not in services:
            raise ValueError(f"action {position} references unknown service {service}")
        if kind == "scale":
            if set(raw) != {"at", "type", "service", "replicas_delta"}:
                raise ValueError(f"action {position} scale fields are invalid")
            delta = _integer(raw["replicas_delta"], f"action {position}.replicas_delta", minimum=-1000, maximum=1000)
            if delta == 0:
                raise ValueError("a scale action must change replica count")
            checked.append({"at": at, "type": kind, "service": service, "replicas_delta": delta})
        else:
            if set(raw) != {"at", "type", "service", "target"}:
                raise ValueError(f"action {position} failover fields are invalid")
            target = _name(raw["target"], f"action {position}.target")
            if target not in services or target == service:
                raise ValueError("failover target must be a different declared service")
            if target not in services[service]["failover_targets"]:
                raise ValueError(f"failover to {target} is not allowed for {service}")
            checked.append({"at": at, "type": kind, "service": service, "target": target})
    return checked


def validate_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    """Return an independent validated scenario with normalized numeric fields."""
    if not isinstance(scenario, dict):
        raise ValueError("scenario must be a JSON object")
    if scenario.get("version") != 1 or type(scenario.get("version")) is not int:
        raise ValueError("scenario version must be 1")
    duration = _integer(scenario.get("duration_minutes"), "duration_minutes", minimum=1, maximum=10080)
    traffic = _integer(scenario.get("traffic_per_minute"), "traffic_per_minute", minimum=1, maximum=10**9)
    slo = _number(scenario.get("slo_target"), "slo_target", minimum=0.0, maximum=1.0, exclusive_minimum=True)
    if slo == 1.0:
        raise ValueError("slo_target must be below 1 so the error budget is defined")
    root = _name(scenario.get("root_service"), "root_service")
    raw_services = scenario.get("services")
    if not isinstance(raw_services, list) or not 1 <= len(raw_services) <= 100:
        raise ValueError("services must contain 1 to 100 services")
    services: dict[str, dict[str, Any]] = {}
    for position, raw in enumerate(raw_services):
        if not isinstance(raw, dict):
            raise ValueError(f"service {position} must be an object")
        name = _name(raw.get("name"), f"service {position}.name")
        if name in services:
            raise ValueError(f"duplicate service {name}")
        dependencies = raw.get("dependencies", [])
        alternatives = raw.get("failover_targets", [])
        if not isinstance(dependencies, list) or not isinstance(alternatives, list):
            raise ValueError(f"service {name} dependencies and failover_targets must be arrays")
        dependencies = [_name(item, f"service {name}.dependency") for item in dependencies]
        alternatives = [_name(item, f"service {name}.failover_target") for item in alternatives]
        if len(set(dependencies)) != len(dependencies) or len(set(alternatives)) != len(alternatives):
            raise ValueError(f"service {name} has duplicate dependencies or failover targets")
        services[name] = {
            "name": name,
            "replicas": _integer(raw.get("replicas"), f"service {name}.replicas", minimum=1, maximum=1000),
            "capacity_per_replica_rpm": _integer(raw.get("capacity_per_replica_rpm"), f"service {name}.capacity_per_replica_rpm", minimum=1, maximum=10**9),
            "base_latency_ms": _number(raw.get("base_latency_ms"), f"service {name}.base_latency_ms"),
            "cost_per_replica_hour": _number(raw.get("cost_per_replica_hour"), f"service {name}.cost_per_replica_hour"),
            "dependencies": dependencies,
            "failover_targets": alternatives,
        }
    if root not in services:
        raise ValueError("root_service must name a declared service")
    for name, service in services.items():
        if name in service["dependencies"] or name in service["failover_targets"]:
            raise ValueError(f"service {name} cannot depend or fail over to itself")
        for referenced in service["dependencies"] + service["failover_targets"]:
            if referenced not in services:
                raise ValueError(f"service {name} references unknown service {referenced}")
    _dependency_order(services)

    raw_faults = scenario.get("faults", [])
    if not isinstance(raw_faults, list) or len(raw_faults) > 1000:
        raise ValueError("faults must be an array of at most 1000 items")
    faults = []
    for position, raw in enumerate(raw_faults):
        if not isinstance(raw, dict) or set(raw) != {"at", "until", "service", "type", "value"}:
            raise ValueError(f"fault {position} has invalid fields")
        at = _integer(raw["at"], f"fault {position}.at", minimum=0, maximum=duration - 1)
        until = _integer(raw["until"], f"fault {position}.until", minimum=at + 1, maximum=duration)
        service = _name(raw["service"], f"fault {position}.service")
        if service not in services:
            raise ValueError(f"fault {position} references unknown service {service}")
        kind = raw["type"]
        if not isinstance(kind, str) or kind not in _FAULT_TYPES:
            raise ValueError(f"fault {position} has unknown type")
        value = _number(raw["value"], f"fault {position}.value", minimum=1.0 if kind == "latency_multiplier" else 0.0,
                        maximum=None if kind == "latency_multiplier" else 1.0,
                        exclusive_minimum=kind != "latency_multiplier")
        faults.append({"at": at, "until": until, "service": service, "type": kind, "value": value})

    result = {"version": 1, "duration_minutes": duration, "traffic_per_minute": traffic,
              "slo_target": slo, "root_service": root, "services": list(services.values()), "faults": faults}
    scenario_name = scenario.get("name")
    if scenario_name is not None:
        if not isinstance(scenario_name, str) or not 1 <= len(scenario_name.strip()) <= 120:
            raise ValueError("scenario name must be a non-empty string of at most 120 characters")
        result["name"] = scenario_name.strip()
    strategies = scenario.get("strategies")
    if strategies is not None:
        if not isinstance(strategies, dict) or len(strategies) > 100:
            raise ValueError("strategies must be an object of at most 100 named strategies")
        checked_strategies = {}
        for strategy_name, actions in strategies.items():
            _name(strategy_name, "strategy name")
            checked_strategies[strategy_name] = validate_actions(result, actions)
        result["strategies"] = checked_strategies
    return copy.deepcopy(result)
