"""Bounded, read-only PostgreSQL observation for incident diagnosis.

The collector never returns DSNs, SQL literals, or unredacted query text.  It
uses one short-lived, read-only connection and caps activity rows so a busy
database cannot create an unbounded report.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any


_SQL_VERB = re.compile(
    r"\b(SELECT|INSERT|UPDATE|DELETE|WITH|CALL|CREATE|ALTER|DROP|"
    r"VACUUM|ANALYZE|EXPLAIN|COPY|BEGIN|COMMIT|ROLLBACK|SHOW|SET)\b",
    re.IGNORECASE,
)

_METADATA_SQL = """/* sre:metadata */
SELECT current_database() AS database,
       current_setting('server_version') AS version,
       current_setting('max_connections')::integer AS max_connections,
       pg_database_size(current_database()) AS database_size_bytes,
       pg_is_in_recovery() AS in_recovery
"""

_CONNECTIONS_SQL = """/* sre:connections */
SELECT count(*)::integer AS total_connections,
       count(*) FILTER (WHERE state = 'active')::integer AS active_connections
FROM pg_stat_activity
WHERE datname = current_database()
"""

_STATS_SQL = """/* sre:stats */
SELECT xact_commit, xact_rollback, deadlocks, temp_bytes
FROM pg_stat_database
WHERE datname = current_database()
"""

_ACTIVITY_SQL = """/* sre:activity */
SELECT pid, usename AS username, datname AS database, backend_type, state,
       backend_start, query_start, xact_start, state_change,
       wait_event_type, wait_event, query,
       CASE WHEN state = 'active'
            THEN EXTRACT(EPOCH FROM clock_timestamp() - query_start)
            ELSE EXTRACT(EPOCH FROM clock_timestamp() - state_change)
       END AS age_seconds
FROM pg_stat_activity
WHERE datname = current_database()
  AND pid <> pg_backend_pid()
  AND backend_type = 'client backend'
  AND ((state = 'active'
        AND query_start <= clock_timestamp() - interval '30 seconds')
       OR (state LIKE 'idle in transaction%'
           AND state_change <= clock_timestamp() - interval '60 seconds'))
ORDER BY age_seconds DESC
LIMIT 100
"""

_BLOCKING_SQL = """/* sre:blocking */
SELECT blocked.pid AS blocked_pid, blocker.pid AS blocker_pid,
       GREATEST(EXTRACT(EPOCH FROM clock_timestamp() - blocked.query_start), 0)
         AS wait_seconds
FROM pg_stat_activity AS blocked
CROSS JOIN LATERAL unnest(pg_blocking_pids(blocked.pid)) AS blocker(pid)
WHERE blocked.datname = current_database()
ORDER BY wait_seconds DESC
LIMIT 100
"""

_REPLICATION_SQL = """/* sre:replication */
SELECT application_name, state, sync_state,
       CASE WHEN replay_lsn IS NULL THEN NULL
            ELSE GREATEST(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn), 0)
       END AS replay_lag_bytes
FROM pg_stat_replication
ORDER BY application_name
LIMIT 100
"""


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    # Preserve sub-second precision: remediation compares these timestamps
    # against live backend identity to prevent PID or connection reuse races.
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_query_label(raw: str | None) -> str:
    """Expose only a SQL command word, never its potentially sensitive text."""
    match = _SQL_VERB.search(raw[:256] if raw else "")
    return f"<{match.group(1).upper()} redacted>" if match else "<redacted>"


def _activity_record(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "pid": int(row["pid"]),
        "username": row.get("username"),
        "database": row.get("database"),
        "backend_type": row.get("backend_type"),
        "state": row.get("state"),
        "backend_start": _timestamp(row.get("backend_start")),
        "query_start": _timestamp(row.get("query_start")),
        "xact_start": _timestamp(row.get("xact_start")),
        "state_change": _timestamp(row.get("state_change")),
        "age_seconds": round(max(float(row.get("age_seconds") or 0), 0), 3),
        "query": _safe_query_label(row.get("query")),
        "wait_event_type": row.get("wait_event_type"),
        "wait_event": row.get("wait_event"),
    }


def collect_postgres(dsn: str) -> dict[str, Any]:
    """Collect a bounded PostgreSQL snapshot using a read-only connection.

    ``dsn`` is never included in the returned data. The caller should pass it
    through an environment variable or a protected connection file, not CLI
    output. A partial replication collection error is reported by capability
    name only; core diagnostics remain available.
    """
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(
        dsn,
        connect_timeout=5,
        autocommit=True,
        row_factory=dict_row,
        options="-c statement_timeout=5000 -c default_transaction_read_only=on",
    ) as conn:
        metadata = conn.execute(_METADATA_SQL).fetchone()
        if metadata is None:
            raise RuntimeError("PostgreSQL metadata query returned no row")
        connections = conn.execute(_CONNECTIONS_SQL).fetchone() or {}
        stats_row = conn.execute(_STATS_SQL).fetchone() or {}
        activity = conn.execute(_ACTIVITY_SQL).fetchall()
        blocking = conn.execute(_BLOCKING_SQL).fetchall()
        collection_errors: list[str] = []
        replication: list[dict[str, Any]] = []
        if not metadata["in_recovery"]:
            try:
                rows = conn.execute(_REPLICATION_SQL).fetchall()
                replication = [
                    {
                        "application_name": row["application_name"],
                        "state": row["state"],
                        "sync_state": row["sync_state"],
                        "replay_lag_bytes": (
                            int(row["replay_lag_bytes"])
                            if row["replay_lag_bytes"] is not None else None
                        ),
                    }
                    for row in rows
                ]
            except psycopg.errors.InsufficientPrivilege:
                collection_errors.append("replication: insufficient privilege")

    records = [_activity_record(row) for row in activity]
    return {
        "collected_at": _timestamp(datetime.now(timezone.utc)),
        "postgres": {
            "version": metadata["version"],
            "database": metadata["database"],
            "role": "standby" if metadata["in_recovery"] else "primary",
            "max_connections": int(metadata["max_connections"]),
            "total_connections": int(connections.get("total_connections") or 0),
            "active_connections": int(connections.get("active_connections") or 0),
            "database_size_bytes": int(metadata["database_size_bytes"]),
            "stats": {
                key: int(stats_row.get(key) or 0)
                for key in ("xact_commit", "xact_rollback", "deadlocks", "temp_bytes")
            },
            "long_running_queries": [
                record for record in records if record["state"] == "active"
            ],
            "idle_in_transaction": [
                record for record in records
                if isinstance(record["state"], str)
                and record["state"].startswith("idle in transaction")
            ],
            "blocking": [
                {
                    "blocked_pid": int(row["blocked_pid"]),
                    "blocker_pid": int(row["blocker_pid"]),
                    "wait_seconds": round(max(float(row.get("wait_seconds") or 0), 0), 3),
                }
                for row in blocking
            ],
            "replication": replication,
            "collection_errors": collection_errors,
        },
    }
