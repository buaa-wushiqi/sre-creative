"""CLI behavior and remediation safety gates."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sre_agent.__main__ import main


SNAPSHOT = {
    "collected_at": "2026-12-12T10:00:00Z",
    "postgres": {
        "version": "PostgreSQL 16.6",
        "database": "app",
        "max_connections": 100,
        "total_connections": 10,
        "long_running_queries": [],
        "idle_in_transaction": [],
        "blocking": [],
        "replication": [],
    },
}


class CliTests(unittest.TestCase):
    def invoke(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_snapshot_prints_machine_readable_json(self):
        with patch("sre_agent.postgres.collect_postgres", return_value=SNAPSHOT) as collect:
            code, output, error = self.invoke(["snapshot", "--dsn", "postgresql://db/app"])
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(output), SNAPSHOT)
        collect.assert_called_once_with("postgresql://db/app")

    def test_plan_from_file_has_diagnosis_and_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "snapshot.json"
            source.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
            with patch("sre_agent.healing.propose_actions", return_value=[{"id": "a1"}]):
                code, output, error = self.invoke(["plan", "--snapshot", str(source)])
        self.assertEqual(code, 0, error)
        plan = json.loads(output)
        self.assertEqual(plan["actions"], [{"id": "a1"}])
        self.assertEqual(plan["diagnosis"]["status"], "healthy")

    def test_heal_requires_apply_and_exact_action(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "plan.json"
            plan.write_text(json.dumps({"actions": [{"id": "a1", "fingerprint": "fp"}]}), encoding="utf-8")
            base = ["heal", "--dsn", "postgresql://db/app", "--plan", str(plan), "--action-id", "a1"]
            with patch("sre_agent.healing.apply_action", return_value={"applied": True}) as apply:
                code, _, error = self.invoke(base)
                self.assertEqual(code, 1)
                self.assertIn("--apply", error)
                apply.assert_not_called()

                code, output, error = self.invoke(base + ["--apply"])
                self.assertEqual(code, 0, error)
                self.assertEqual(json.loads(output), {"applied": True})
                apply.assert_called_once_with("postgresql://db/app", {"id": "a1", "fingerprint": "fp"}, expected_fingerprint="fp")

    def test_legacy_metric_file_is_still_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "metrics.json"
            source.write_text(json.dumps({"samples": []}), encoding="utf-8")
            code, output, error = self.invoke([str(source)])
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(output)["summary"]["samples_analyzed"], 0)

    def test_codex_failure_preserves_deterministic_diagnosis(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "snapshot.json"
            source.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
            with patch("sre_agent.runtime.codex_diagnose", side_effect=RuntimeError("Codex authentication unavailable")):
                code, output, error = self.invoke(["diagnose", "--snapshot", str(source), "--codex"])
        self.assertEqual(code, 3, error)
        result = json.loads(output)
        self.assertEqual(result["status"], "healthy")
        self.assertEqual(result["findings"], [])
        self.assertIn("authentication", result["codex_error"])

    def test_database_errors_do_not_print_dsn(self):
        dsn = "postgresql://operator:secret@db/app"
        with patch("sre_agent.postgres.collect_postgres", side_effect=RuntimeError(f"failed {dsn}")):
            code, output, error = self.invoke(["snapshot", "--dsn", dsn])
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertNotIn("secret", error)
        self.assertIn("[redacted DSN]", error)


if __name__ == "__main__":
    unittest.main()
