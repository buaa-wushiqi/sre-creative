"""Contract checks for the bounded Codex CLI adapter."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sre_agent.runtime import codex_diagnose, list_skills, load_skill


def response():
    return {
        "assessment": "Lock wait spike needs investigation.",
        "hypotheses": [{
            "cause": "An idle transaction may be holding a lock.",
            "confidence": "medium",
            "evidence": ["Three blocked sessions"],
            "disconfirming_checks": ["Recheck the live blocker graph"],
        }],
        "recommended_checks": ["Inspect pg_stat_activity"],
        "recommended_skill_ids": ["postgres-lock-storm"],
        "limitations": ["One snapshot cannot prove the root cause"],
    }


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.auth = patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
        self.auth.start()
        self.addCleanup(self.auth.stop)

    def test_skill_catalog_is_readable_and_blocks_traversal(self):
        names = {entry["name"] for entry in list_skills()}
        self.assertEqual(len(names), 6)
        self.assertIn("postgres-lock-storm", names)
        self.assertIn("# PostgreSQL lock storm", load_skill("postgres-lock-storm"))
        with self.assertRaises(ValueError):
            load_skill("../README.md")

    @patch("sre_agent.runtime.shutil.which", return_value="/usr/bin/codex")
    @patch("sre_agent.runtime.subprocess.run")
    def test_missing_auth_fails_before_spawning_codex(self, run, _which):
        with tempfile.TemporaryDirectory() as empty_home:
            with patch.dict(os.environ, {"OPENAI_API_KEY": "", "CODEX_HOME": empty_home}):
                with self.assertRaisesRegex(RuntimeError, "authentication is unavailable"):
                    codex_diagnose({}, [])
        run.assert_not_called()

    @patch("sre_agent.runtime.shutil.which", return_value="/usr/bin/codex")
    @patch("sre_agent.runtime.subprocess.run")
    def test_runs_read_only_ephemeral_codex_and_redacts_credentials(self, run, _which):
        def fake_run(command, **kwargs):
            self.assertEqual(command[:2], ["codex", "exec"])
            self.assertIn("read-only", command)
            self.assertIn("--ephemeral", command)
            self.assertIn("--output-schema", command)
            self.assertIn("--output-last-message", command)
            self.assertNotIn("database-secret", kwargs["input"])
            self.assertNotIn("customer-private-data", kwargs["input"])
            self.assertIn("[redacted]", kwargs["input"])
            self.assertIn("[query text omitted]", kwargs["input"])
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
            schema = json.loads(Path(command[command.index("--output-schema") + 1]).read_text())
            self.assertEqual(schema["type"], "object")
            Path(command[command.index("--output-last-message") + 1]).write_text(
                json.dumps(response()), encoding="utf-8"
            )
            return subprocess.CompletedProcess(command, 0, "", "")

        run.side_effect = fake_run
        result = codex_diagnose({
            "password": "database-secret",
            "postgres": {"blocking": [], "query": "customer-private-data"},
        }, [])
        self.assertEqual(result["hypotheses"][0]["confidence"], "medium")

    @patch("sre_agent.runtime.shutil.which", return_value="/usr/bin/codex")
    @patch("sre_agent.runtime.subprocess.run")
    def test_surfaces_authentication_failure_without_leaking_stderr(self, run, _which):
        run.return_value = subprocess.CompletedProcess(
            ["codex"], 1, "", "Authentication failed for confidential-token"
        )
        with self.assertRaisesRegex(RuntimeError, "configure OPENAI_API_KEY") as caught:
            codex_diagnose({}, [])
        self.assertNotIn("confidential-token", str(caught.exception))

    @patch("sre_agent.runtime.shutil.which", return_value="/usr/bin/codex")
    @patch("sre_agent.runtime.subprocess.run", side_effect=subprocess.TimeoutExpired("codex", 2))
    def test_timeout_is_explicit(self, _run, _which):
        with self.assertRaisesRegex(RuntimeError, "exceeded 2 seconds"):
            codex_diagnose({}, [], timeout_seconds=2)

    @patch("sre_agent.runtime.shutil.which", return_value="/usr/bin/codex")
    @patch("sre_agent.runtime.subprocess.run")
    def test_rejects_unknown_skill_from_model(self, run, _which):
        def fake_run(command, **_kwargs):
            payload = response()
            payload["recommended_skill_ids"] = ["made-up-skill"]
            Path(command[command.index("--output-last-message") + 1]).write_text(
                json.dumps(payload), encoding="utf-8"
            )
            return subprocess.CompletedProcess(command, 0, "", "")

        run.side_effect = fake_run
        with self.assertRaisesRegex(ValueError, "unknown skill"):
            codex_diagnose({}, [])


if __name__ == "__main__":
    unittest.main()
