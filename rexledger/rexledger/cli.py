"""Command line interface for recording and recalling Rex commands.

The picker prints only the chosen command to stdout. Its menu and prompts use
the controlling terminal so a shell widget can capture stdout safely. No
stored command is ever executed by this module.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import termios
import unicodedata
from typing import Any, Iterator, Sequence, TextIO

from . import store


KINDS = ("all", "failed", "slow")
PICK_LIMIT = 30
HUB_LIMIT = 12


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rexledger", description="Private command recall for Rex"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="Record a finished command from stdin")
    record.add_argument("--exit-code", type=int, required=True)
    record.add_argument("--duration-ms", type=int, required=True)
    record.add_argument("--cwd", default=os.getcwd())
    record.add_argument("--block", default=os.environ.get("REX_BLOCK") or "manual")
    record.add_argument("--db", help="use this SQLite file instead of REXLEDGER_DB/default")

    listing = sub.add_parser("list", help="Search recorded commands")
    listing.add_argument("--query", default="")
    listing.add_argument("--cwd")
    listing.add_argument("--kind", choices=KINDS, default="all")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--json", action="store_true")
    listing.add_argument("--db", help="use this SQLite file instead of REXLEDGER_DB/default")

    pick = sub.add_parser("pick", help="Choose a command without running it")
    pick.add_argument("--query", default="")
    pick.add_argument("--cwd")
    pick.add_argument("--kind", choices=KINDS, default="all")
    pick.add_argument("--limit", type=int, default=PICK_LIMIT)
    pick.add_argument("--db", help="use this SQLite file instead of REXLEDGER_DB/default")
    pick.add_argument(
        "--select", type=int, metavar="N",
        help="choose 1-based search result N without an interactive menu",
    )

    hub = sub.add_parser("hub", help="Show command outcomes and copy a command")
    hub.add_argument("--cwd")
    hub.add_argument("--kind", choices=KINDS, default="all")
    hub.add_argument("--no-interactive", action="store_true")
    hub.add_argument("--db", help="use this SQLite file instead of REXLEDGER_DB/default")

    doctor = sub.add_parser("doctor", help="Check the local setup")
    doctor.add_argument("--db", help="use this SQLite file instead of REXLEDGER_DB/default")
    return parser


def _db_path(args: argparse.Namespace) -> Path | None:
    return Path(args.db).expanduser() if args.db else None


def _display(value: Any, max_chars: int = 100) -> str:
    """Keep stored terminal control characters out of menus and reports."""
    raw = str(value)
    out = []
    length = 0
    for char in raw:
        if char == "\n":
            piece = "\\n"
        elif char == "\t":
            piece = "\\t"
        elif char == "\r":
            piece = "\\r"
        elif unicodedata.category(char).startswith("C"):
            piece = f"\\u{ord(char):04x}"
        else:
            piece = char
        if length + len(piece) > max_chars:
            out.append("…")
            break
        out.append(piece)
        length += len(piece)
    return "".join(out)


def _stamp(row: dict[str, Any]) -> str:
    try:
        return datetime.fromtimestamp(float(row["ts"]), timezone.utc).strftime(
            "%m-%d %H:%M"
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        return "-- -- --:--"


def _outcome(row: dict[str, Any]) -> str:
    try:
        code = int(row.get("exit_code", 0))
    except (TypeError, ValueError):
        code = 0
    try:
        duration = max(0, int(row.get("duration_ms", 0)))
    except (TypeError, ValueError):
        duration = 0
    status = f"exit {code}" if code else "ok"
    return f"{status}, {duration / 1000:.1f}s"


def _row_line(number: int, row: dict[str, Any], *, show_cwd: bool) -> str:
    command = _display(row.get("command", ""), 110)
    suffix = f"  [{_display(row.get('cwd', ''), 45)}]" if show_cwd else ""
    return f"{number:>2}. {_stamp(row)}  {_outcome(row):<18}  {command}{suffix}"


def _search(args: argparse.Namespace, limit: int) -> list[dict[str, Any]]:
    if limit < 1 or limit > 500:
        raise ValueError("--limit must be between 1 and 500")
    return store.search(
        query=args.query, cwd=args.cwd, kind=args.kind, limit=limit,
        db_path=_db_path(args),
    )


def _select(rows: list[dict[str, Any]], index: int) -> str:
    if index < 1 or index > len(rows):
        raise ValueError(f"selection must be between 1 and {len(rows)}")
    return str(rows[index - 1]["command"])


def _open_tty() -> TextIO | None:
    try:
        raw = open("/dev/tty", "r+b", buffering=0)
    except OSError:
        return None
    # A buffered read/write stream requires seek support, which /dev/tty lacks.
    # Wrap an unbuffered file descriptor so readline and Unicode output work.
    return io.TextIOWrapper(raw, encoding="utf-8", errors="replace", write_through=True)


@contextmanager
def _tty_line_mode(tty: TextIO) -> Iterator[None]:
    """Make a ZLE-owned raw terminal usable for a numbered line prompt."""
    try:
        fd = tty.fileno()
        previous = termios.tcgetattr(fd)
        line_mode = previous[:]
        line_mode[0] |= termios.ICRNL
        line_mode[3] |= termios.ECHO | termios.ICANON | termios.ISIG
        termios.tcsetattr(fd, termios.TCSANOW, line_mode)
    except (AttributeError, OSError, ValueError, termios.error):
        # In-memory TTY substitutes in tests have no terminal attributes.
        yield
        return
    try:
        yield
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, previous)
        except (OSError, termios.error):
            pass


def _read_selection(tty: TextIO, rows: list[dict[str, Any]], title: str) -> int | None:
    tty.write(f"{title}\n")
    for number, row in enumerate(rows, 1):
        tty.write(_row_line(number, row, show_cwd=False) + "\n")
    tty.write("Number (Enter cancels): ")
    tty.flush()
    choice = tty.readline().strip()
    if not choice:
        return None
    if not choice.isdecimal():
        tty.write("Invalid selection.\n")
        return None
    number = int(choice)
    if number < 1 or number > len(rows):
        tty.write("Invalid selection.\n")
        return None
    return number


def _record(args: argparse.Namespace) -> int:
    if args.duration_ms < 0:
        raise ValueError("--duration-ms must be nonnegative")
    if sys.stdin.isatty():
        raise ValueError("pipe a command to record on stdin")
    command = sys.stdin.read(65537)
    if len(command) > 65536:
        raise ValueError("command input exceeds 65536 characters")
    # Remove a trailing newline added by echo. The store's privacy filter
    # skips multiline commands and all other control characters.
    command = command.rstrip("\r\n")
    store.record(
        command=command,
        cwd=args.cwd,
        exit_code=args.exit_code,
        duration_ms=args.duration_ms,
        block_id=args.block,
        db_path=_db_path(args),
    )
    return 0


def _list(args: argparse.Namespace) -> int:
    rows = _search(args, args.limit)
    if args.json:
        json.dump(rows, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        for number, row in enumerate(rows, 1):
            print(_row_line(number, row, show_cwd=not bool(args.cwd)))
    return 0


def _pick(args: argparse.Namespace) -> int:
    rows = _search(args, args.limit)
    if not rows:
        print("rexledger: no matching commands", file=sys.stderr)
        return 1

    if args.select is not None:
        command = _select(rows, args.select)
    else:
        tty = _open_tty()
        if tty is None:
            print("rexledger: interactive pick needs a terminal; use --select N", file=sys.stderr)
            return 2
        with tty, _tty_line_mode(tty):
            choice = _read_selection(tty, rows, "Rex Ledger — choose a command")
        if choice is None:
            return 1
        command = _select(rows, choice)

    # Deliberately no newline or other stdout content: a shell widget captures
    # these bytes and inserts them into its editor, without executing them.
    sys.stdout.write(command)
    return 0


def _copy_osc52(command: str, tty: TextIO) -> bool:
    payload = command.encode("utf-8")
    if len(payload) > 8192:
        tty.write("Command is too long for OSC 52 clipboard transfer.\n")
        return False
    encoded = base64.b64encode(payload).decode("ascii")
    tty.write(f"\x1b]52;c;{encoded}\x07")
    tty.flush()
    tty.write("Sent command to the terminal clipboard via OSC 52.\n")
    return True


def _hub(args: argparse.Namespace) -> int:
    db_path = _db_path(args)
    counts = store.stats(db_path=db_path)
    rows = store.search(cwd=args.cwd, kind=args.kind, limit=HUB_LIMIT, db_path=db_path)
    path = db_path or store.default_db_path()

    print("Rex Ledger")
    print(f"Local database: {_display(path, 160)}")
    print(
        "Commands: {total}   Failed: {failed}   Slow: {slow}".format(
            total=counts.get("total", 0),
            failed=counts.get("failed", 0),
            slow=counts.get("slow", 0),
        )
    )
    if args.cwd:
        print(f"Directory: {_display(args.cwd, 160)}")
    print(f"Highest priority {args.kind} commands:")
    if not rows:
        print("  No matching commands yet.")
        return 0
    for number, row in enumerate(rows, 1):
        print(_row_line(number, row, show_cwd=not bool(args.cwd)))

    if args.no_interactive:
        return 0
    tty = _open_tty()
    if tty is None:
        return 0
    with tty, _tty_line_mode(tty):
        tty.write("Number to copy (Enter exits): ")
        tty.flush()
        choice = tty.readline().strip()
        if not choice:
            return 0
        if not choice.isdecimal() or not (1 <= int(choice) <= len(rows)):
            tty.write("Invalid selection.\n")
            return 1
        _copy_osc52(_select(rows, int(choice)), tty)
    return 0


def _doctor(args: argparse.Namespace) -> int:
    db_path = _db_path(args)
    path: Path = db_path or store.default_db_path()
    rex_env = bool(os.environ.get("REX_BLOCK"))
    print("Rex Ledger doctor")
    print(f"Python: {sys.version_info.major}.{sys.version_info.minor}")
    print(f"Rex environment: {'detected' if rex_env else 'not detected'}")
    print(f"Database: {_display(path, 160)}")
    print(f"Database file: {'present' if path.is_file() else 'not created yet'}")
    if path.is_file():
        counts = store.stats(db_path=db_path)
        print(f"Records: {counts.get('total', 0)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    commands = {
        "record": _record,
        "list": _list,
        "pick": _pick,
        "hub": _hub,
        "doctor": _doctor,
    }
    try:
        return commands[args.command](args)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"rexledger: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
