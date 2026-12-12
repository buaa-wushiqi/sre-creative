"""Behavioral checks for the Rex zsh hook and recall widget."""

from __future__ import annotations

import json
import os
import pty
import select
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ZSH = shutil.which("zsh")
SOURCE = Path(__file__).resolve().parents[1] / "shell" / "rexledger.zsh"


def _fake_launcher(tmp_path: Path) -> Path:
    launcher = tmp_path / "rexledger"
    launcher.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "entry = {'args': sys.argv[1:]}\n"
        "if sys.argv[1:2] == ['record']:\n"
        "    entry['command'] = sys.stdin.read()\n"
        "with Path(os.environ['REXLEDGER_TEST_LOG']).open('a') as out:\n"
        "    out.write(json.dumps(entry) + '\\n')\n"
        "if sys.argv[1:2] == ['pick']:\n"
        "    print(os.environ['REXLEDGER_TEST_PICK'])\n"
    )
    launcher.chmod(0o755)
    return launcher


def _wait_for_entries(log: Path, count: int, timeout: float = 4.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if log.exists():
            entries = [json.loads(line) for line in log.read_text().splitlines()]
            if len(entries) >= count:
                return entries
        time.sleep(0.02)
    return []


def _read_until(fd: int, needle: bytes, timeout: float = 5.0) -> bytes:
    output = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], max(0, deadline - time.monotonic()))
        if ready:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
            if needle in output:
                return bytes(output)
    raise AssertionError(f"timed out waiting for {needle!r}; saw {bytes(output)!r}")


@unittest.skipUnless(ZSH, "zsh is not installed")
class ShellIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.tmp_path = Path(self.temp_dir.name)

    def test_source_only_installs_inside_rex(self) -> None:
        cases = [
            (None, {}, False),
            ("block-1", {"TMUX": "session"}, False),
            ("block-1", {"HERDR_PANE_ID": "pane"}, False),
            ("block-1", {}, True),
        ]
        for rex_block, extra_env, expected in cases:
            with self.subTest(rex_block=rex_block, extra_env=extra_env):
                env = os.environ.copy()
                env.pop("REX_BLOCK", None)
                env.pop("TMUX", None)
                env.pop("HERDR_PANE_ID", None)
                env.update(extra_env)
                if rex_block is not None:
                    env["REX_BLOCK"] = rex_block

                source = shlex.quote(str(SOURCE))
                script = (
                    f"source {source}; source {source}; "
                    "print -r -- ${(j:,:)preexec_functions}; "
                    "print -r -- ${(j:,:)precmd_functions}"
                )
                result = subprocess.run(
                    [ZSH, "-f", "-c", script],
                    cwd=self.tmp_path,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                lines = result.stdout.splitlines()
                self.assertEqual(
                    lines[0].split(",").count("rexledger__preexec"), int(expected)
                )
                self.assertEqual(
                    lines[1].split(",").count("rexledger__precmd"), int(expected)
                )

    def test_hooks_record_exit_duration_cwd_and_block(self) -> None:
        launcher = _fake_launcher(self.tmp_path)
        log = self.tmp_path / "calls.jsonl"
        env = os.environ.copy()
        env.update(
            REX_BLOCK="block-42",
            REXLEDGER_BIN=str(launcher),
            REXLEDGER_TEST_LOG=str(log),
            REXLEDGER_TEST_PICK="",
        )
        env.pop("TMUX", None)
        env.pop("HERDR_PANE_ID", None)

        command = "printf 'hello world'"
        script = (
            f"source {shlex.quote(str(SOURCE))}; "
            f"rexledger__preexec {shlex.quote(command)}; "
            "sleep 0.03; false; rexledger__precmd"
        )
        subprocess.run([ZSH, "-f", "-c", script], cwd=self.tmp_path, env=env, check=True)
        entries = _wait_for_entries(log, 1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["command"], command)

        args = entries[0]["args"]
        self.assertEqual(args[0], "record")
        self.assertEqual(args[args.index("--exit-code") + 1], "1")
        self.assertGreaterEqual(int(args[args.index("--duration-ms") + 1]), 20)
        self.assertEqual(args[args.index("--cwd") + 1], str(self.tmp_path))
        self.assertEqual(args[args.index("--block") + 1], "block-42")

    def test_ctrl_g_inserts_command_without_executing_it(self) -> None:
        launcher = _fake_launcher(self.tmp_path)
        log = self.tmp_path / "calls.jsonl"
        marker = self.tmp_path / "ran"
        picked = f"touch {shlex.quote(str(marker))}"

        zdotdir = self.tmp_path / "zdotdir"
        zdotdir.mkdir()
        (zdotdir / ".zshrc").write_text(
            "PROMPT='REXLEDGER> '\n"
            f"source {shlex.quote(str(SOURCE))}\n"
        )
        env = os.environ.copy()
        env.update(
            ZDOTDIR=str(zdotdir),
            REX_BLOCK="block-42",
            REXLEDGER_BIN=str(launcher),
            REXLEDGER_TEST_LOG=str(log),
            REXLEDGER_TEST_PICK=picked,
            TERM="dumb",
        )
        env.pop("TMUX", None)
        env.pop("HERDR_PANE_ID", None)

        master, slave = pty.openpty()
        proc = subprocess.Popen(
            [ZSH, "-i"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=self.tmp_path,
            env=env,
            start_new_session=True,
        )
        os.close(slave)
        try:
            _read_until(master, b"REXLEDGER> ")
            os.write(master, b"tou\x07")
            entries = _wait_for_entries(log, 1)
            self.assertTrue(entries, "Ctrl+G should invoke the picker")
            self.assertEqual(
                entries[0]["args"],
                ["pick", "--query", "tou", "--cwd", str(self.tmp_path)],
            )
            time.sleep(0.15)
            self.assertFalse(marker.exists(), "recall must not accept the shell input line")

            os.write(master, b"\r")
            deadline = time.monotonic() + 4
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists(), "selected command should run after Enter")

            entries = _wait_for_entries(log, 2)
            recorded = [entry for entry in entries if entry["args"][0] == "record"]
            self.assertEqual(len(recorded), 1)
            self.assertEqual(recorded[0]["command"], picked)
            args = recorded[0]["args"]
            self.assertEqual(args[args.index("--exit-code") + 1], "0")
        finally:
            if proc.poll() is None:
                os.write(master, b"exit\r")
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
            os.close(master)


if __name__ == "__main__":
    unittest.main()
