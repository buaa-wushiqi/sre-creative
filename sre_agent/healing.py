"""Bounded PostgreSQL remediation with live, fail-closed preconditions.

The planner only proposes actions. Nothing in this module calls ``apply_action``
automatically. An operator must choose a plan fingerprint and explicitly apply
it through the CLI. Codex output is never accepted as an executable action.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from math import isfinite
from typing import Any


MIN_QUERY_AGE_SECONDS = 300
MIN_IDLE_AGE_SECONDS = 60
_KINDS = {"cancel_query", "terminate_idle_transaction"}


class RemediationRefused(ValueError):
    """A proposed action is stale, malformed, or outside the allowed policy."""


def _fingerprint(action: dict[str, Any]) -> str:
    payload = {key: value for key, value in action.items() if key not in {"id", "fingerprint"}}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _make_action(
    *, kind: str, record: dict[str, Any], database: str, blocked_pids: list[int]
) -> dict[str, Any]:
    age = record["age_seconds"]
    if kind == "cancel_query":
        minimum = MIN_QUERY_AGE_SECONDS
        rationale = (
            f"Active query has run for {age:.0f}s and is blocking "
            f"{len(blocked_pids)} other backend(s)."
        )
        risk = "Cancellation rolls back the target statement and may surface an error to its client."
        state = "active"
    else:
        minimum = MIN_IDLE_AGE_SECONDS
        rationale = (
            f"Idle transaction has persisted for {age:.0f}s and is blocking "
            f"{len(blocked_pids)} other backend(s)."
        )
        risk = "Termination rolls back the open transaction and disconnects its client."
        state = "idle in transaction"
    action = {
        "kind": kind,
        "target_pid": record["pid"],
        "rationale": rationale,
        "preconditions": {
            "backend_start": record["backend_start"],
            "activity_start": record["query_start"] if kind == "cancel_query" else record["xact_start"],
            "database": database,
            "username": record["username"],
            "backend_type": "client backend",
            "state": state,
            "min_age_seconds": minimum,
            "blocked_pids": blocked_pids,
        },
        "risk": risk,
    }
    fingerprint = _fingerprint(action)
    action["id"] = "act-" + fingerprint[:12]
    action["fingerprint"] = fingerprint
    return action


def propose_actions(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Propose allowlisted actions only for aged backends blocking other PIDs.

    Missing evidence yields no action. In particular, ``backend_start`` must be
    present to distinguish a live backend from a recycled PID at apply time.
    """
    if not isinstance(snapshot, dict):
        return []
    postgres = snapshot.get("postgres", {})
    if not isinstance(postgres, dict):
        return []
    database = postgres.get("database")
    if not isinstance(database, str) or not database:
        return []

    blocking: dict[int, set[int]] = {}
    edges = postgres.get("blocking", [])
    if not isinstance(edges, list):
        edges = []
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        blocker, blocked = edge.get("blocker_pid"), edge.get("blocked_pid")
        if type(blocker) is int and blocker > 0 and type(blocked) is int and blocked > 0:
            if blocker != blocked:
                blocking.setdefault(blocker, set()).add(blocked)

    actions: list[dict[str, Any]] = []
    candidates = (
        ("cancel_query", postgres.get("long_running_queries", []), MIN_QUERY_AGE_SECONDS, "active"),
        (
            "terminate_idle_transaction",
            postgres.get("idle_in_transaction", []),
            MIN_IDLE_AGE_SECONDS,
            "idle in transaction",
        ),
    )
    seen: set[int] = set()
    for kind, records, minimum, state in candidates:
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, dict):
                continue
            pid, age = record.get("pid"), record.get("age_seconds")
            if type(pid) is not int or pid <= 0 or pid in seen or pid not in blocking:
                continue
            if isinstance(age, bool) or not isinstance(age, (int, float)) or age < minimum:
                continue
            try:
                if not isfinite(float(age)):
                    continue
            except OverflowError:
                continue
            if record.get("state") != state or record.get("backend_type") != "client backend":
                continue
            if record.get("database") != database:
                continue
            if not isinstance(record.get("username"), str) or not record["username"]:
                continue
            if not isinstance(record.get("backend_start"), str) or not record["backend_start"]:
                continue
            activity_key = "query_start" if kind == "cancel_query" else "xact_start"
            if not isinstance(record.get(activity_key), str) or not record[activity_key]:
                continue
            actions.append(
                _make_action(
                    kind=kind,
                    record=record,
                    database=database,
                    blocked_pids=sorted(blocking[pid]),
                )
            )
            seen.add(pid)
    return sorted(actions, key=lambda action: (action["kind"], action["target_pid"]))


def _connect(dsn: str):
    import psycopg

    return psycopg.connect(dsn, connect_timeout=5)


def _parse_time(value: str, field: str) -> datetime:
    if not isinstance(value, str):
        raise RemediationRefused(f"invalid {field} in action")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RemediationRefused(f"invalid {field} in action") from exc
    if parsed.tzinfo is None:
        raise RemediationRefused(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _check_action(action: dict[str, Any], expected_fingerprint: str) -> tuple[str, int, dict[str, Any]]:
    if not isinstance(action, dict) or set(action) != {
        "id", "kind", "target_pid", "rationale", "preconditions", "risk", "fingerprint"
    }:
        raise RemediationRefused("action has an unexpected shape")
    kind, pid, preconditions = action["kind"], action["target_pid"], action["preconditions"]
    if not isinstance(kind, str) or kind not in _KINDS or type(pid) is not int or pid <= 0 or not isinstance(preconditions, dict):
        raise RemediationRefused("action kind or target is invalid")
    required_preconditions = {
        "backend_start", "activity_start", "database", "username", "backend_type", "state",
        "min_age_seconds", "blocked_pids"
    }
    if set(preconditions) != required_preconditions:
        raise RemediationRefused("action preconditions have an unexpected shape")
    if not isinstance(expected_fingerprint, str) or len(expected_fingerprint) != 64:
        raise RemediationRefused("an explicit plan fingerprint is required")
    actual_fingerprint = _fingerprint(action)
    if actual_fingerprint != action["fingerprint"] or actual_fingerprint != expected_fingerprint:
        raise RemediationRefused("plan fingerprint does not match")
    if action["id"] != "act-" + actual_fingerprint[:12]:
        raise RemediationRefused("action ID does not match its fingerprint")
    if preconditions["backend_type"] != "client backend":
        raise RemediationRefused("system backends cannot be targeted")
    if kind == "cancel_query":
        if preconditions["state"] != "active" or preconditions["min_age_seconds"] != MIN_QUERY_AGE_SECONDS:
            raise RemediationRefused("query cancellation preconditions are invalid")
    else:
        if preconditions["state"] != "idle in transaction" or preconditions["min_age_seconds"] != MIN_IDLE_AGE_SECONDS:
            raise RemediationRefused("transaction termination preconditions are invalid")
    if not isinstance(preconditions["database"], str) or not preconditions["database"]:
        raise RemediationRefused("database precondition is missing")
    if not isinstance(preconditions["username"], str) or not preconditions["username"]:
        raise RemediationRefused("username precondition is missing")
    _parse_time(preconditions["backend_start"], "backend_start")
    _parse_time(preconditions["activity_start"], "activity_start")
    blocked = preconditions["blocked_pids"]
    if not isinstance(blocked, list) or not blocked or any(type(x) is not int or x <= 0 for x in blocked):
        raise RemediationRefused("blocked PID evidence is missing")
    return kind, pid, preconditions


def apply_action(dsn: str, action: dict[str, Any], *, expected_fingerprint: str) -> dict[str, Any]:
    """Apply one action after revalidating target identity and blocking state.

    This function is intentionally fail-closed. Its only side effects are the
    allowlisted PostgreSQL backend signal functions, invoked with bound PIDs.
    """
    kind, pid, pre = _check_action(action, expected_fingerprint)
    with _connect(dsn) as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '5s'")
            cursor.execute("SELECT current_database(), pg_backend_pid()")
            current_database, own_pid = cursor.fetchone()
            if current_database != pre["database"]:
                raise RemediationRefused("database changed since planning")
            if own_pid == pid:
                raise RemediationRefused("refusing to signal the agent's own backend")

            cursor.execute(
                "SELECT usename, datname, state, backend_type, backend_start, query_start, xact_start, "
                "EXTRACT(EPOCH FROM clock_timestamp() - query_start), "
                "EXTRACT(EPOCH FROM clock_timestamp() - state_change) "
                "FROM pg_stat_activity WHERE pid = %s",
                (pid,),
            )
            row = cursor.fetchone()
            if row is None:
                raise RemediationRefused("target backend no longer exists")
            username, database, state, backend_type, backend_start, query_start, xact_start, query_age, idle_age = row
            if username != pre["username"] or database != pre["database"]:
                raise RemediationRefused("target identity changed since planning")
            if backend_type != "client backend" or state != pre["state"]:
                raise RemediationRefused("target backend state changed since planning")
            if backend_start is None or backend_start.astimezone(timezone.utc) != _parse_time(pre["backend_start"], "backend_start"):
                raise RemediationRefused("backend PID was reused since planning")
            activity_start = query_start if kind == "cancel_query" else xact_start
            if activity_start is None or activity_start.astimezone(timezone.utc) != _parse_time(pre["activity_start"], "activity_start"):
                raise RemediationRefused("target activity changed since planning")
            age = query_age if kind == "cancel_query" else idle_age
            if age is None or float(age) < pre["min_age_seconds"]:
                raise RemediationRefused("target is younger than the remediation threshold")

            cursor.execute(
                "SELECT blocked.pid FROM pg_stat_activity AS blocked "
                "WHERE blocked.pid = ANY(%s) AND %s = ANY(pg_blocking_pids(blocked.pid))",
                (pre["blocked_pids"], pid),
            )
            still_blocked = {row[0] for row in cursor.fetchall()}
            if not still_blocked:
                raise RemediationRefused("target no longer blocks the planned backends")

            if kind == "cancel_query":
                cursor.execute("SELECT pg_cancel_backend(%s)", (pid,))
            else:
                cursor.execute("SELECT pg_terminate_backend(%s)", (pid,))
            signaled = bool(cursor.fetchone()[0])
    return {
        "action_id": action["id"],
        "kind": kind,
        "target_pid": pid,
        "status": "signaled" if signaled else "not_signaled",
        "blocked_pids_rechecked": sorted(still_blocked),
        "executed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
