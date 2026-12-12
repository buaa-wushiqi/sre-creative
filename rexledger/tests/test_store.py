"""Behavioral tests for Rex Ledger's local command history."""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rexledger import store  # noqa: E402


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "rexledger" / "ledger.sqlite3"

    def add(self, command: str, *, cwd: str = "/work/api", exit_code: int = 0,
            duration_ms: int = 100, ts: float | None = None) -> bool:
        return store.record(command, cwd, exit_code, duration_ms, command,
                            db_path=self.db, ts=ts)

    def test_privacy_filter_drops_secret_and_environment_commands(self) -> None:
        for command in (
            "", "   ", " echo hidden", "echo foo\nbar", "curl --token=abc",
            "curl -H 'Authorization: Bearer abc' https://example.com",
            "export FOO=bar", "FOO=bar python app.py", "printenv",
            "curl -u alice:hunter2 https://example.com",
            "psql postgresql://alice:hunter2@localhost/db",
            "sshpass -p hunter2 ssh alice@example.com",
            "x" * (store.MAX_COMMAND_LENGTH + 1),
        ):
            with self.subTest(command=command[:30]):
                self.assertFalse(self.add(command))
        self.assertTrue(self.add("pytest -q"))
        self.assertEqual(store.stats(db_path=self.db)["total"], 1)

    def test_search_filters_project_query_and_kind_then_ranks(self) -> None:
        now = time.time()
        self.add("build success", cwd="/work/api", ts=now)
        self.add("build slow", cwd="/work/api/sub", duration_ms=2500, ts=now - 20)
        self.add("build failed", cwd="/work/api", exit_code=1, ts=now - 30)
        self.add("build elsewhere", cwd="/work/apix", exit_code=1, ts=now)
        self.add("test failed", cwd="/work/api", exit_code=2, ts=now)

        matches = store.search(query="build", cwd="/work/api", db_path=self.db)
        self.assertEqual([row["command"] for row in matches],
                         ["build failed", "build slow", "build success"])
        self.assertEqual([row["command"] for row in store.search(
            cwd="/work/api", kind="failed", db_path=self.db)],
            ["test failed", "build failed"])
        self.assertEqual([row["command"] for row in store.search(
            cwd="/work/api", kind="slow", db_path=self.db)], ["build slow"])
        self.assertEqual(len(store.search(cwd="/work/api", limit=1, db_path=self.db)), 1)
        self.assertEqual(set(matches[0]),
                         {"id", "ts", "command", "cwd", "exit_code", "duration_ms", "block_id"})

    def test_stats_and_retention(self) -> None:
        now = time.time()
        self.add("old run", ts=now - 40 * 86_400)
        self.add("new fast", ts=now - 100)
        self.add("new slow", duration_ms=3000, ts=now - 50)
        self.add("new failed", exit_code=1, duration_ms=500, ts=now)
        self.assertEqual(store.stats(db_path=self.db), {
            "total": 4, "failed": 1, "slow": 1,
            "average_duration_ms": 925.0, "p95_duration_ms": 3000,
        })
        self.assertEqual(store.prune(db_path=self.db, older_than_days=30, max_rows=2), 2)
        self.assertEqual({row["command"] for row in store.search(db_path=self.db)},
                         {"new slow", "new failed"})

    def test_database_and_state_directory_are_private(self) -> None:
        self.assertTrue(store.record("ls", "/work", 0, 12, "", db_path=self.db))
        self.assertEqual(stat.S_IMODE(self.db.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)
        self.assertEqual(store.stats(db_path=self.db)["total"], 1)

    def test_symlinked_database_directory_is_rejected(self) -> None:
        target = Path(self.tmp.name) / "target"
        target.mkdir(mode=0o755)
        target.chmod(0o755)
        link = Path(self.tmp.name) / "rexledger"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(PermissionError):
            store.record("ls", "/work", 0, 12, "", db_path=link / "ledger.sqlite3")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)

    def test_record_automatically_prunes_expired_and_excess_rows(self) -> None:
        now = time.time()
        self.add("expired", ts=now - 40 * 86_400)
        # Seed a realistic backlog quickly; the next regular record is ID
        # 5100, which triggers the periodic cleanup in its own transaction.
        with sqlite3.connect(self.db) as conn:
            conn.executemany(
                "INSERT INTO commands (ts, command, cwd, exit_code, duration_ms, block_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ((now, f"run {i}", "/work", 0, 1, str(i)) for i in range(2, 5100)),
            )
        self.assertEqual(store.stats(db_path=self.db)["total"], 5099)
        self.assertTrue(self.add("trigger cleanup", ts=now + 1))
        self.assertEqual(store.stats(db_path=self.db)["total"], 5000)
        self.assertEqual(store.search(query="expired", db_path=self.db), [])

    def test_default_path_honors_xdg_state_directory(self) -> None:
        previous = os.environ.get("XDG_STATE_HOME")
        override = os.environ.pop("REXLEDGER_DB", None)
        os.environ["XDG_STATE_HOME"] = self.tmp.name
        try:
            self.assertEqual(store.default_db_path(),
                             Path(self.tmp.name) / "rexledger" / "ledger.sqlite3")
        finally:
            if previous is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = previous
            if override is not None:
                os.environ["REXLEDGER_DB"] = override


if __name__ == "__main__":
    unittest.main()
