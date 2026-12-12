"""Exercise the RexKube wrapper in a real zsh process."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest


ZSH = shutil.which("zsh")
SOURCE = Path(__file__).resolve().parents[1] / "shell" / "rexkube.zsh"


def _write_executable(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)


def _wait_for_rows(path: Path, count: int, timeout: float = 4.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            if len(rows) >= count:
                return rows
        time.sleep(0.02)
    return []


@unittest.skipUnless(ZSH, "zsh is not installed")
class RexKubeShellTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.kubectl_log = self.root / "kubectl.jsonl"
        self.dispatch_log = self.root / "dispatch.jsonl"
        self.kubectl = self.bin / "kubectl"
        self.rex = self.bin / "rex"
        self.dispatch = self.bin / "rexkube-dispatch"

        _write_executable(
            self.kubectl,
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "row = {'argv': sys.argv[1:], 'kubeconfig': os.environ.get('KUBECONFIG')}\n"
            "with Path(os.environ['KUBECTL_LOG']).open('a') as out:\n"
            "    out.write(json.dumps(row) + '\\n')\n"
            "print('KUBE_STDOUT')\n"
            "print('KUBE_STDERR', file=sys.stderr)\n"
            "sys.exit(int(os.environ.get('KUBECTL_CODE', '0')))\n",
        )
        _write_executable(self.rex, "import sys\nsys.exit(0)\n")
        _write_executable(
            self.dispatch,
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "data = sys.stdin.buffer.read()\n"
            "argv = [] if not data else [part.decode('utf-8') for part in data[:-1].split(b'\\0')]\n"
            "row = {'args': sys.argv[1:], 'argv': argv, 'trailing_nul': not data or data.endswith(b'\\0'),\n"
            "       'kubeconfig': os.environ.get('KUBECONFIG')}\n"
            "with Path(os.environ['DISPATCH_LOG']).open('a') as out:\n"
            "    out.write(json.dumps(row) + '\\n')\n"
            "if sys.argv[1:2] == ['node-shell']:\n"
            "    print('NODE_OPENED')\n"
            "    print('NODE_NOTE', file=sys.stderr)\n"
            "    sys.exit(int(os.environ.get('DISPATCH_NODE_CODE', '0')))\n"
            "print('DISPATCH_LEAK')\n"
            "print('DISPATCH_ERROR_LEAK', file=sys.stderr)\n",
        )

    def env(self, **overrides: str) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("TMUX", None)
        env.pop("HERDR_PANE_ID", None)
        env.pop("REXKUBE_DISABLE", None)
        env.pop("REXKUBE_AUTOPANEL", None)
        env.pop("REXKUBE_SHELL_STATUS", None)
        env.update(
            REX_BLOCK="block-17",
            REXKUBE_DISPATCH_BIN=str(self.dispatch),
            KUBECTL_LOG=str(self.kubectl_log),
            DISPATCH_LOG=str(self.dispatch_log),
            PATH=str(self.bin) + os.pathsep + env.get("PATH", ""),
        )
        env.update(overrides)
        return env

    def run_zsh(
        self, script: str, *, env: dict[str, str] | None = None, interactive: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ZSH, "-fi"] if interactive else [ZSH, "-f"],
            input=script,
            text=True,
            capture_output=True,
            cwd=self.root,
            env=env or self.env(),
            timeout=8,
            check=False,
        )

    def test_kdp_alias_preserves_argv_output_status_and_temp_environment(self) -> None:
        script = (
            f"source {shlex.quote(str(SOURCE))}\n"
            "alias kdp='kubectl describe pod'\n"
            "KUBECONFIG=/tmp/team-config kdp 'pod with space' '' -n team-a\n"
            "print -r -- STATUS:$?\n"
            "exit\n"
        )
        result = self.run_zsh(script, env=self.env(KUBECTL_CODE="23"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("KUBE_STDOUT\n", result.stdout)
        self.assertIn("KUBE_STDERR", result.stderr)
        self.assertIn("STATUS:23\n", result.stdout)
        self.assertNotIn("DISPATCH_LEAK", result.stdout)
        self.assertNotIn("DISPATCH_ERROR_LEAK", result.stderr)

        kubectl_rows = _wait_for_rows(self.kubectl_log, 1)
        self.assertEqual(len(kubectl_rows), 1)
        expected_argv = ["describe", "pod", "pod with space", "", "-n", "team-a"]
        self.assertEqual(kubectl_rows[0]["argv"], expected_argv)
        self.assertEqual(kubectl_rows[0]["kubeconfig"], "/tmp/team-config")

        rows = _wait_for_rows(self.dispatch_log, 2)
        self.assertEqual(len(rows), 2, rows)
        by_phase = {
            row["args"][row["args"].index("--phase") + 1]: row for row in rows
        }
        self.assertEqual(set(by_phase), {"pre", "post"})
        for phase, code in (("pre", "0"), ("post", "23")):
            row = by_phase[phase]
            args = row["args"]
            self.assertEqual(args[0], "observe")
            self.assertEqual(args[args.index("--exit-code") + 1], code)
            self.assertEqual(args[args.index("--block") + 1], "block-17")
            self.assertEqual(args[args.index("--kubectl") + 1], str(self.kubectl))
            self.assertEqual(args[args.index("--rex") + 1], str(self.rex))
            self.assertEqual(args[args.index("--cwd") + 1], str(self.root))
            self.assertEqual(row["argv"], expected_argv)
            self.assertTrue(row["trailing_nul"])
            self.assertEqual(row["kubeconfig"], "/tmp/team-config")

    def test_source_is_guarded_and_idempotent(self) -> None:
        cases = [
            ({"REX_BLOCK": ""}, True, False),
            ({"TMUX": "session"}, True, False),
            ({"HERDR_PANE_ID": "pane"}, True, False),
            ({"REXKUBE_DISABLE": "1"}, True, False),
            ({"REXKUBE_AUTOPANEL": "1"}, True, False),
            ({}, False, False),
            ({}, True, True),
        ]
        for overrides, interactive, active in cases:
            with self.subTest(overrides=overrides, interactive=interactive):
                source = shlex.quote(str(SOURCE))
                script = (
                    f"source {source}\nsource {source}\n"
                    "print -r -- WRAPPED:$+functions[kubectl]\n"
                    "print -r -- STATE:${REXKUBE_SHELL_STATUS-}\n"
                    "exit\n"
                )
                result = self.run_zsh(
                    script, env=self.env(**overrides), interactive=interactive
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"WRAPPED:{int(active)}\n", result.stdout)
                self.assertIn(
                    "STATE:active\n" if active else "STATE:\n", result.stdout
                )

    def test_existing_kubectl_function_is_left_intact(self) -> None:
        script = (
            "kubectl() { print -r -- ORIGINAL:$*; return 37; }\n"
            f"source {shlex.quote(str(SOURCE))}\n"
            "kubectl get pods\n"
            "print -r -- STATUS:$?\n"
            "print -r -- STATE:$REXKUBE_SHELL_STATUS\n"
            "exit\n"
        )
        result = self.run_zsh(script)
        self.assertIn("ORIGINAL:get pods\n", result.stdout)
        self.assertIn("STATUS:37\n", result.stdout)
        self.assertIn("STATE:skipped_existing_kubectl_function\n", result.stdout)
        self.assertFalse(self.dispatch_log.exists())

    def test_disable_and_missing_dispatcher_keep_kubectl_behavior(self) -> None:
        source = shlex.quote(str(SOURCE))
        script = (
            f"source {source}\n"
            "REXKUBE_DISABLE=1 kubectl get pods\n"
            "print -r -- STATUS:$?\n"
            "exit\n"
        )
        result = self.run_zsh(script, env=self.env(KUBECTL_CODE="9"))
        self.assertIn("KUBE_STDOUT\n", result.stdout)
        self.assertIn("STATUS:9\n", result.stdout)
        self.assertFalse(self.dispatch_log.exists())

        result = self.run_zsh(
            f"source {source}\nkubectl get pods\nprint -r -- STATUS:$?\nexit\n",
            env=self.env(REXKUBE_DISPATCH_BIN=str(self.root / "missing"), KUBECTL_CODE="9"),
        )
        self.assertIn("KUBE_STDOUT\n", result.stdout)
        self.assertIn("STATUS:9\n", result.stdout)
        self.assertFalse(self.dispatch_log.exists())

    def test_rexkube_node_is_explicit_and_propagates_result(self) -> None:
        script = (
            f"source {shlex.quote(str(SOURCE))}\n"
            "rexkube-node node-1\n"
            "print -r -- STATUS:$?\n"
            "exit\n"
        )
        result = self.run_zsh(script, env=self.env(DISPATCH_NODE_CODE="7"))
        self.assertIn("NODE_OPENED\n", result.stdout)
        self.assertIn("NODE_NOTE", result.stderr)
        self.assertIn("STATUS:7\n", result.stdout)
        self.assertFalse(self.kubectl_log.exists())
        rows = _wait_for_rows(self.dispatch_log, 1)
        self.assertEqual(len(rows), 1)
        args = rows[0]["args"]
        self.assertEqual(args[:2], ["node-shell", "node-1"])
        self.assertEqual(args[args.index("--block") + 1], "block-17")
        self.assertEqual(args[args.index("--kubectl") + 1], str(self.kubectl))
        self.assertEqual(args[args.index("--rex") + 1], str(self.rex))
        self.assertEqual(args[args.index("--cwd") + 1], str(self.root))


if __name__ == "__main__":
    unittest.main()
