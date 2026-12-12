"""CLI contracts used by the shell widget and Rex action."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
import termios
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rexledger import cli


class ChoiceTTY(io.StringIO):
    def __init__(self, answer: str):
        super().__init__()
        self.answer = answer
        self.written = ""

    def readline(self, *_args, **_kwargs) -> str:
        return self.answer

    def close(self) -> None:
        self.written = self.getvalue()
        super().close()


class CLITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "private" / "ledger.sqlite3"
        env = patch.dict(os.environ, {"REXLEDGER_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)

    def run_cli(self, args: list[str], stdin: str = "") -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(stdout), redirect_stderr(stderr):
            result = cli.main(args)
        return result, stdout.getvalue(), stderr.getvalue()

    def record(self, command: str, *, cwd: str = "/work/app", code: int = 0,
               duration: int = 100) -> None:
        result, output, error = self.run_cli(
            ["record", "--exit-code", str(code), "--duration-ms", str(duration),
             "--cwd", cwd, "--block", "test-block"],
            command,
        )
        self.assertEqual((result, output, error), (0, "", ""))

    def test_record_list_json_and_project_filter(self) -> None:
        self.record("make build", cwd="/work/app", code=2, duration=2400)
        self.record("pytest -q", cwd="/work/app/tests", duration=700)
        self.record("git status", cwd="/work/other")

        result, output, error = self.run_cli(
            ["list", "--json", "--cwd", "/work/app", "--kind", "failed"]
        )
        self.assertEqual((result, error), (0, ""))
        rows = json.loads(output)
        self.assertEqual([row["command"] for row in rows], ["make build"])
        self.assertEqual(rows[0]["exit_code"], 2)
        self.assertEqual(rows[0]["block_id"], "test-block")

    def test_pick_selected_command_is_only_stdout(self) -> None:
        self.record("kubectl get pods", code=1)
        self.record("kubectl get events")
        result, output, error = self.run_cli(
            ["pick", "--query", "get pods", "--select", "1"]
        )
        self.assertEqual((result, output, error), (0, "kubectl get pods", ""))

    def test_pick_interactive_uses_tty_for_menu(self) -> None:
        self.record("git diff --stat")
        tty = ChoiceTTY("1\n")
        with patch.object(cli, "_open_tty", return_value=tty):
            result, output, error = self.run_cli(["pick", "--query", "diff"])
        self.assertEqual((result, output, error), (0, "git diff --stat", ""))
        self.assertIn("Number (Enter cancels):", tty.written)

    def test_picker_temporarily_enables_tty_line_input(self) -> None:
        master, slave = pty.openpty()
        try:
            raw = termios.tcgetattr(slave)
            raw[0] &= ~termios.ICRNL
            raw[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
            termios.tcsetattr(slave, termios.TCSANOW, raw)

            real_open = open
            with patch(
                "builtins.open",
                side_effect=lambda _path, mode, buffering: real_open(
                    os.ttyname(slave), mode, buffering=buffering
                ),
            ):
                tty = cli._open_tty()
            self.assertIsNotNone(tty)
            with tty:
                with cli._tty_line_mode(tty):
                    active = termios.tcgetattr(slave)
                    self.assertTrue(active[0] & termios.ICRNL)
                    self.assertTrue(active[3] & termios.ECHO)
                    self.assertTrue(active[3] & termios.ICANON)
                    self.assertTrue(active[3] & termios.ISIG)
                    os.write(master, b"1\r")
                    self.assertEqual(tty.readline(), "1\n")

            restored = termios.tcgetattr(slave)
            self.assertEqual(restored[0], raw[0])
            self.assertEqual(restored[3], raw[3])
        finally:
            os.close(master)
            os.close(slave)

    def test_pick_invalid_selection_and_missing_tty(self) -> None:
        self.record("git status")
        result, output, error = self.run_cli(["pick", "--select", "2"])
        self.assertEqual((result, output), (2, ""))
        self.assertIn("selection must be between 1 and 1", error)
        with patch.object(cli, "_open_tty", return_value=None):
            result, output, error = self.run_cli(["pick"])
        self.assertEqual((result, output), (2, ""))
        self.assertIn("interactive pick needs a terminal", error)

    def test_hub_report_and_doctor(self) -> None:
        self.record("make test", code=1, duration=2500)
        result, output, error = self.run_cli(["hub", "--no-interactive"])
        self.assertEqual((result, error), (0, ""))
        self.assertIn("Commands: 1   Failed: 1   Slow: 1", output)
        self.assertIn("make test", output)

        result, output, error = self.run_cli(["doctor"])
        self.assertEqual((result, error), (0, ""))
        self.assertIn("Database file: present", output)
        self.assertIn("Records: 1", output)

    def test_record_privacy_skip_and_default_block(self) -> None:
        with patch.dict(os.environ, {"REX_BLOCK": ""}):
            result, output, error = self.run_cli(
                ["record", "--exit-code", "0", "--duration-ms", "10", "--cwd", "/work"],
                "git status",
            )
        self.assertEqual((result, output, error), (0, "", ""))
        result, output, error = self.run_cli(
            ["record", "--exit-code", "0", "--duration-ms", "10", "--cwd", "/work"],
            " export API_KEY=hidden",
        )
        self.assertEqual((result, output, error), (0, "", ""))
        _, output, _ = self.run_cli(["list", "--json"])
        rows = json.loads(output)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["block_id"], "manual")

    def test_explicit_database_path_overrides_environment(self) -> None:
        other_db = Path(self.temp.name) / "other" / "ledger.sqlite3"
        result, output, error = self.run_cli(
            ["record", "--exit-code", "1", "--duration-ms", "20", "--cwd", "/work",
             "--db", str(other_db)],
            "make test",
        )
        self.assertEqual((result, output, error), (0, "", ""))
        _, output, _ = self.run_cli(["list", "--json"])
        self.assertEqual(json.loads(output), [])
        _, output, _ = self.run_cli(["list", "--json", "--db", str(other_db)])
        self.assertEqual([row["command"] for row in json.loads(output)], ["make test"])
        _, output, _ = self.run_cli(["hub", "--no-interactive", "--db", str(other_db)])
        self.assertIn("Commands: 1   Failed: 1", output)

    def test_launcher_runs_from_another_directory(self) -> None:
        self.record("git status")
        launcher = Path(__file__).resolve().parents[1] / "bin" / "rexledger"
        result = subprocess.run(
            [str(launcher), "pick", "--query", "git status", "--select", "1"],
            cwd=self.temp.name,
            env=os.environ.copy(),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "git status")
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
