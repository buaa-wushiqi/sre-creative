"""PostgreSQL snapshot contract and secret redaction tests."""

from __future__ import annotations

import sys
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sre_agent.postgres import _safe_query_label, collect_postgres


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, *, standby=False, deny_replication=False):
        self.standby = standby
        self.deny_replication = deny_replication
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql):
        self.queries.append(sql)
        if "sre:metadata" in sql:
            return _Result([{
                "database": "app", "version": "16.2", "max_connections": 100,
                "database_size_bytes": 4096, "in_recovery": self.standby,
            }])
        if "sre:connections" in sql:
            return _Result([{"total_connections": 7, "active_connections": 3}])
        if "sre:stats" in sql:
            return _Result([{
                "xact_commit": 90, "xact_rollback": 2,
                "deadlocks": 1, "temp_bytes": 1024,
            }])
        if "sre:activity" in sql:
            return _Result([{
                "pid": 123, "username": "app", "database": "app",
                "backend_type": "client backend", "state": "active",
                "backend_start": datetime(2026, 12, 12, 9, 0, 0, 123456, tzinfo=timezone.utc),
                "query_start": datetime(2026, 12, 12, 9, 59, tzinfo=timezone.utc),
                "xact_start": datetime(2026, 12, 12, 9, 58, tzinfo=timezone.utc),
                "state_change": datetime(2026, 12, 12, 9, 59, tzinfo=timezone.utc),
                "age_seconds": 34.12345,
                "query": "SELECT * FROM users WHERE password = 'top-secret'",
                "wait_event_type": "Lock", "wait_event": "transactionid",
            }])
        if "sre:blocking" in sql:
            return _Result([{"blocked_pid": 123, "blocker_pid": 456, "wait_seconds": 4.0}])
        if "sre:replication" in sql:
            if self.deny_replication:
                raise _InsufficientPrivilege("raw database error")
            return _Result([{
                "application_name": "replica-a", "state": "streaming",
                "sync_state": "async", "replay_lag_bytes": 8192,
            }])
        raise AssertionError(f"unexpected query: {sql}")


class _InsufficientPrivilege(Exception):
    pass


def _fake_psycopg(conn):
    module = types.ModuleType("psycopg")
    rows = types.ModuleType("psycopg.rows")
    rows.dict_row = object()
    module.errors = types.SimpleNamespace(InsufficientPrivilege=_InsufficientPrivilege)
    calls = []

    def connect(dsn, **kwargs):
        calls.append((dsn, kwargs))
        return conn

    module.connect = connect
    return {"psycopg": module, "psycopg.rows": rows}, calls


class PostgresCollectorTests(unittest.TestCase):
    def test_collects_bounded_read_only_snapshot_and_redacts_query(self):
        conn = _Connection()
        modules, calls = _fake_psycopg(conn)
        with patch.dict(sys.modules, modules):
            snapshot = collect_postgres("postgresql://app:do-not-print@db/app")

        self.assertEqual(snapshot["postgres"]["total_connections"], 7)
        self.assertEqual(snapshot["postgres"]["replication"][0]["replay_lag_bytes"], 8192)
        activity = snapshot["postgres"]["long_running_queries"][0]
        self.assertEqual(activity["query"], "<SELECT redacted>")
        self.assertEqual(activity["backend_start"], "2026-12-12T09:00:00.123456Z")
        self.assertEqual(activity["query_start"], "2026-12-12T09:59:00Z")
        self.assertEqual(activity["xact_start"], "2026-12-12T09:58:00Z")
        self.assertEqual(activity["state_change"], "2026-12-12T09:59:00Z")
        self.assertEqual(activity["age_seconds"], 34.123)
        self.assertNotIn("top-secret", str(snapshot))
        self.assertNotIn("do-not-print", str(snapshot))
        self.assertEqual(len(conn.queries), 6)
        self.assertTrue(all("LIMIT 100" in sql for sql in conn.queries[3:]))
        self.assertEqual(calls[0][1]["connect_timeout"], 5)
        self.assertIn("default_transaction_read_only=on", calls[0][1]["options"])

    def test_standby_avoids_primary_only_replication_query(self):
        conn = _Connection(standby=True)
        modules, _ = _fake_psycopg(conn)
        with patch.dict(sys.modules, modules):
            snapshot = collect_postgres("postgresql://db/app")
        self.assertEqual(snapshot["postgres"]["role"], "standby")
        self.assertEqual(snapshot["postgres"]["replication"], [])
        self.assertEqual(len(conn.queries), 5)

    def test_replication_privilege_error_is_bounded_and_redacted(self):
        conn = _Connection(deny_replication=True)
        modules, _ = _fake_psycopg(conn)
        with patch.dict(sys.modules, modules):
            snapshot = collect_postgres("postgresql://db/app")
        self.assertEqual(snapshot["postgres"]["collection_errors"], [
            "replication: insufficient privilege"
        ])
        self.assertNotIn("raw database error", str(snapshot))

    def test_query_label_never_reveals_literals(self):
        self.assertEqual(_safe_query_label("UPDATE users SET token = 'secret'"),
                         "<UPDATE redacted>")
        self.assertEqual(_safe_query_label("sensitive unrecognized statement"),
                         "<redacted>")


if __name__ == "__main__":
    unittest.main()
