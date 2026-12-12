"""Deterministic, evidence-linked diagnosis of database and pod snapshots.

Rules are deliberately conservative: cumulative PostgreSQL counters alone are
not treated as incidents, and an LLM response cannot create a repair action.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping


def diagnose_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    postgres = snapshot.get("postgres")
    if not isinstance(postgres, Mapping):
        raise ValueError("snapshot must contain a postgres object")
    findings: list[dict[str, Any]] = []

    def add(code: str, severity: str, title: str, evidence: dict[str, Any],
            interpretation: str, next_checks: list[str], skill: str) -> None:
        findings.append({
            "code": code,
            "severity": severity,
            "title": title,
            "evidence": evidence,
            "interpretation": interpretation,
            "next_checks": next_checks,
            "skill": skill,
        })

    total = postgres.get("total_connections", 0)
    maximum = postgres.get("max_connections", 0)
    if isinstance(total, (int, float)) and isinstance(maximum, (int, float)) and maximum > 0:
        ratio = total / maximum
        if ratio >= 0.8:
            add(
                "connection_pressure", "critical" if ratio >= 0.95 else "warning",
                "PostgreSQL connection capacity is under pressure",
                {"total_connections": total, "max_connections": maximum, "utilization": round(ratio, 3)},
                "Connection slots may become unavailable to application traffic.",
                ["Identify clients with the most connections.", "Check pool limits and connection churn."],
                "postgres-connection-exhaustion",
            )

    blocking = postgres.get("blocking") or []
    if not isinstance(blocking, list):
        raise ValueError("postgres.blocking must be an array")
    by_blocker: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for edge in blocking:
        if isinstance(edge, Mapping) and isinstance(edge.get("blocker_pid"), int):
            by_blocker[edge["blocker_pid"]].append(dict(edge))
    for blocker_pid, edges in sorted(by_blocker.items()):
        worst_wait = max((float(edge.get("wait_seconds") or 0) for edge in edges), default=0)
        add(
            "lock_blocker", "critical" if len(edges) >= 3 or worst_wait >= 60 else "warning",
            f"Backend {blocker_pid} is blocking {len(edges)} session(s)",
            {"blocker_pid": blocker_pid, "blocked_pids": sorted({e["blocked_pid"] for e in edges if isinstance(e.get("blocked_pid"), int)}), "max_wait_seconds": round(worst_wait, 1)},
            "A transaction or query may be holding locks needed by other sessions.",
            ["Inspect the blocker transaction and query age.", "Check application retries and transaction boundaries."],
            "postgres-lock-storm",
        )

    long_queries = postgres.get("long_running_queries") or []
    if not isinstance(long_queries, list):
        raise ValueError("postgres.long_running_queries must be an array")
    for query in long_queries[:10]:
        if isinstance(query, Mapping) and float(query.get("age_seconds") or 0) >= 300:
            add(
                "long_query", "warning", f"Backend {query.get('pid')} has a long running query",
                {"pid": query.get("pid"), "age_seconds": query.get("age_seconds"), "wait_event_type": query.get("wait_event_type")},
                "The query may consume resources or extend lock hold time.",
                ["Inspect its execution plan and index coverage.", "Compare latency with normal workload."],
                "postgres-slow-queries",
            )

    idle = postgres.get("idle_in_transaction") or []
    if not isinstance(idle, list):
        raise ValueError("postgres.idle_in_transaction must be an array")
    for session in idle[:10]:
        if isinstance(session, Mapping) and float(session.get("age_seconds") or 0) >= 120:
            add(
                "idle_transaction", "warning", f"Backend {session.get('pid')} is idle in a transaction",
                {"pid": session.get("pid"), "age_seconds": session.get("age_seconds")},
                "An open transaction can retain locks and delay vacuum cleanup.",
                ["Identify the owning client and transaction intent.", "Check for blocked sessions before remediation."],
                "postgres-lock-storm",
            )

    replicas = postgres.get("replication") or []
    if not isinstance(replicas, list):
        raise ValueError("postgres.replication must be an array")
    for replica in replicas:
        if not isinstance(replica, Mapping):
            continue
        lag = replica.get("replay_lag_bytes")
        if isinstance(lag, (int, float)) and lag >= 64 * 1024 * 1024:
            add(
                "replica_lag", "critical" if lag >= 1024 * 1024 * 1024 else "warning",
                f"Replica {replica.get('application_name', 'unknown')} is behind",
                {"application_name": replica.get("application_name"), "replay_lag_bytes": int(lag), "state": replica.get("state")},
                "Read replicas may return stale data or delay failover readiness.",
                ["Check network, replay process and write rate.", "Compare WAL generation with replica apply rate."],
                "postgres-replica-lag",
            )

    kubernetes = snapshot.get("kubernetes")
    if isinstance(kubernetes, Mapping):
        for pod in kubernetes.get("pods", []):
            if not isinstance(pod, Mapping):
                continue
            restarts = pod.get("restart_count", 0)
            if isinstance(restarts, int) and restarts > 0:
                add(
                    "pod_restarts", "critical" if restarts >= 3 else "warning",
                    f"Pod {pod.get('name')} has restarted",
                    {"pod": pod.get("name"), "restart_count": restarts, "phase": pod.get("phase")},
                    "Pod churn can interrupt database availability or worsen failover lag.",
                    ["Inspect termination reason and pod events.", "Check memory limits, node pressure and readiness probes."],
                    "kubernetes-pod-churn",
                )

    weights = {"critical": 30, "warning": 10}
    risk_score = min(100, sum(weights[item["severity"]] for item in findings))
    collection_errors = postgres.get("collection_errors") or []
    if not isinstance(collection_errors, list):
        raise ValueError("postgres.collection_errors must be an array")
    status = "critical" if any(f["severity"] == "critical" for f in findings) else (
        "warning" if findings else ("degraded" if collection_errors else "healthy")
    )
    return {
        "schema_version": 1,
        "collected_at": snapshot.get("collected_at"),
        "risk_score": risk_score,
        "status": status,
        "collection_errors": collection_errors,
        "findings": findings,
    }
