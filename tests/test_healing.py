"""Behavioral checks for the remediation safety boundary."""

from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sre_agent.healing import RemediationRefused, apply_action, propose_actions


START = "2026-12-12T09:00:00Z"


def snapshot() -> dict:
    return {
        "postgres": {
            "database": "app",
            "long_running_queries": [
                {
                    "pid": 101,
                    "username": "app_user",
                    "database": "app",
                    "backend_type": "client backend",
                    "backend_start": START,
                    "query_start": START,
                    "state": "active",
                    "age_seconds": 400,
                },
                {
                    "pid": 102,
                    "username": "app_user",
                    "database": "app",
                    "backend_type": "client backend",
                    "backend_start": START,
                    "query_start": START,
                    "state": "active",
                    "age_seconds": 600,
                },
            ],
            "idle_in_transaction": [
                {
                    "pid": 103,
                    "username": "app_user",
                    "database": "app",
                    "backend_type": "client backend",
                    "backend_start": START,
                    "xact_start": START,
                    "state": "idle in transaction",
                    "age_seconds": 100,
                },
            ],
            "blocking": [
                {"blocker_pid": 101, "blocked_pid": 201, "wait_seconds": 30},
                {"blocker_pid": 103, "blocked_pid": 202, "wait_seconds": 15},
            ],
        }
    }


class FakeCursor:
    def __init__(
        self, *, state="active", backend_type="client backend", backend_start=START,
        activity_start=START, blocked=(201,), age=400, own_pid=999
    ):
        self.state = state
        self.backend_type = backend_type
        self.backend_start = datetime.fromisoformat(backend_start.replace("Z", "+00:00"))
        self.activity_start = datetime.fromisoformat(activity_start.replace("Z", "+00:00"))
        self.blocked = blocked
        self.age = age
        self.own_pid = own_pid
        self.sql: list[tuple[str, object]] = []
        self._one = None
        self._all = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        if "current_database()" in sql:
            self._one = ("app", self.own_pid)
        elif "FROM pg_stat_activity WHERE pid" in sql:
            self._one = (
                "app_user", "app", self.state, self.backend_type, self.backend_start,
                self.activity_start, self.activity_start,
                self.age, self.age,
            )
        elif "SELECT blocked.pid" in sql:
            self._all = [(pid,) for pid in self.blocked]
        elif "SELECT pg_cancel_backend" in sql or "SELECT pg_terminate_backend" in sql:
            self._one = (True,)

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self._cursor


class HealingTests(unittest.TestCase):
    def test_only_aged_blockers_with_backend_identity_are_planned(self):
        actions = propose_actions(snapshot())
        self.assertEqual({action["target_pid"] for action in actions}, {101, 103})
        self.assertEqual(
            {action["kind"] for action in actions},
            {"cancel_query", "terminate_idle_transaction"},
        )
        self.assertTrue(all(len(action["fingerprint"]) == 64 for action in actions))
        self.assertTrue(all(action["preconditions"]["backend_start"] == START for action in actions))

    def test_missing_backend_start_prevents_planning(self):
        data = snapshot()
        del data["postgres"]["long_running_queries"][0]["backend_start"]
        actions = propose_actions(data)
        self.assertEqual([action["target_pid"] for action in actions], [103])

    def test_modified_plan_is_refused_before_db_connection(self):
        action = copy.deepcopy(propose_actions(snapshot())[0])
        action["target_pid"] = 777
        with patch("sre_agent.healing._connect") as connect:
            with self.assertRaisesRegex(RemediationRefused, "fingerprint"):
                apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
            connect.assert_not_called()

    def test_reused_pid_is_refused_without_signaling(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 101)
        cursor = FakeCursor(backend_start="2026-12-12T09:00:01Z")
        with patch("sre_agent.healing._connect", return_value=FakeConnection(cursor)):
            with self.assertRaisesRegex(RemediationRefused, "reused"):
                apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
        self.assertFalse(any("pg_cancel_backend" in sql for sql, _ in cursor.sql))

    def test_resolved_blocker_is_refused_without_signaling(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 101)
        cursor = FakeCursor(blocked=())
        with patch("sre_agent.healing._connect", return_value=FakeConnection(cursor)):
            with self.assertRaisesRegex(RemediationRefused, "no longer blocks"):
                apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
        self.assertFalse(any("pg_cancel_backend" in sql for sql, _ in cursor.sql))

    def test_new_query_on_same_backend_is_refused(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 101)
        cursor = FakeCursor(activity_start="2026-12-12T09:00:01Z")
        with patch("sre_agent.healing._connect", return_value=FakeConnection(cursor)):
            with self.assertRaisesRegex(RemediationRefused, "activity changed"):
                apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
        self.assertFalse(any("pg_cancel_backend" in sql for sql, _ in cursor.sql))

    def test_self_and_system_backends_are_refused(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 101)
        for cursor in (FakeCursor(own_pid=101), FakeCursor(backend_type="autovacuum worker")):
            with self.subTest(cursor=cursor), patch(
                "sre_agent.healing._connect", return_value=FakeConnection(cursor)
            ):
                with self.assertRaises(RemediationRefused):
                    apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
            self.assertFalse(any("pg_cancel_backend" in sql for sql, _ in cursor.sql))

    def test_valid_cancellation_signals_only_the_target_pid(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 101)
        cursor = FakeCursor()
        with patch("sre_agent.healing._connect", return_value=FakeConnection(cursor)):
            result = apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
        self.assertEqual(result["status"], "signaled")
        self.assertEqual(result["blocked_pids_rechecked"], [201])
        signal_calls = [(sql, params) for sql, params in cursor.sql if "pg_cancel_backend" in sql]
        self.assertEqual(signal_calls, [("SELECT pg_cancel_backend(%s)", (101,))])
        self.assertFalse(any("pg_terminate_backend" in sql for sql, _ in cursor.sql))

    def test_valid_termination_uses_allowlisted_function(self):
        action = next(a for a in propose_actions(snapshot()) if a["target_pid"] == 103)
        cursor = FakeCursor(state="idle in transaction", blocked=(202,), age=100)
        with patch("sre_agent.healing._connect", return_value=FakeConnection(cursor)):
            result = apply_action("postgresql://test", action, expected_fingerprint=action["fingerprint"])
        self.assertEqual(result["status"], "signaled")
        self.assertEqual(
            [(sql, params) for sql, params in cursor.sql if "pg_terminate_backend" in sql],
            [("SELECT pg_terminate_backend(%s)", (103,))],
        )


if __name__ == "__main__":
    unittest.main()
