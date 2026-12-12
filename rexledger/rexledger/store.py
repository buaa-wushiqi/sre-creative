"""Private, local SQLite history for Rex Ledger.

This module never captures a process environment. Callers pass only the command
metadata that Rex exposes after a command finishes. Commands likely to contain
credentials or environment assignments are deliberately discarded.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SLOW_THRESHOLD_MS = 2_000
MAX_COMMAND_LENGTH = 4_096
MAX_CWD_LENGTH = 2_048
MAX_BLOCK_ID_LENGTH = 256
MAX_SEARCH_LIMIT = 500
_AUTO_PRUNE_INTERVAL = 100
_RETENTION_DAYS = 30
_MAX_ROWS = 5_000

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SECRET = re.compile(
    r"(?i)(?:password|passwd|passphrase|secret|token|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|credential|authorization|bearer|"
    r"session[_-]?id|cookie)\b"
)
_ENV_ASSIGNMENT = re.compile(r"(?:^|\s)[A-Za-z_][A-Za-z0-9_]*=")
_ENV_COMMAND = re.compile(r"(?i)^(?:export|env|setenv|printenv|declare)\b")
_URI_PASSWORD = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@")
_CURL_USER = re.compile(r"(?i)\bcurl\b.*?(?:\s-u(?:\s|=|\S)|\s--user(?:\s|=|$))")
_SSHPASS = re.compile(r"(?i)\bsshpass\b")


def default_db_path() -> Path:
    """Return the user's private state database location.

    ``REXLEDGER_DB`` is useful for a temporary/test database. Otherwise the
    XDG state directory is used, with the standard home directory fallback.
    """

    override = os.environ.get("REXLEDGER_DB")
    if override:
        return Path(override).expanduser()
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "rexledger" / "ledger.sqlite3"


def _path(db_path: Path | None) -> Path:
    return (Path(db_path) if db_path is not None else default_db_path()).expanduser().absolute()


def _private_directory(parent: Path) -> None:
    # Do not change permissions on arbitrary existing directories supplied by
    # the caller (especially /tmp). Our own named state directory is safe to
    # tighten, while newly created custom directories are ours to tighten too.
    if parent.is_symlink():
        raise PermissionError(f"database directory must not be a symlink: {parent}")
    existed = parent.exists()
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not parent.is_dir():
        raise NotADirectoryError(parent)
    if not existed or parent.name == "rexledger":
        parent.chmod(0o700)
    if stat.S_IMODE(parent.stat().st_mode) & 0o077:
        raise PermissionError(f"database directory is not private: {parent}")


def _connect(db_path: Path | None) -> sqlite3.Connection:
    path = _path(db_path)
    _private_directory(path.parent)

    # Create the file before SQLite opens it so a permissive process umask
    # cannot make the database world-readable. Refuse symlink targets.
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    path.chmod(0o600)

    conn = sqlite3.connect(path, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                command TEXT NOT NULL,
                cwd TEXT NOT NULL,
                exit_code INTEGER NOT NULL,
                duration_ms INTEGER NOT NULL,
                block_id TEXT NOT NULL
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS commands_ts ON commands(ts DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS commands_cwd_ts ON commands(cwd, ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS commands_exit_ts ON commands(exit_code, ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS commands_duration ON commands(duration_ms DESC)")
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


@contextmanager
def _database(db_path: Path | None) -> Iterator[sqlite3.Connection]:
    conn = _connect(db_path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _private_command(command: str) -> bool:
    return (
        not command.strip()
        or command.startswith(" ")
        or len(command) > MAX_COMMAND_LENGTH
        or bool(_CONTROL.search(command))
        or bool(_SECRET.search(command))
        or bool(_ENV_ASSIGNMENT.search(command))
        or bool(_ENV_COMMAND.search(command))
        or bool(_URI_PASSWORD.search(command))
        or bool(_CURL_USER.search(command))
        or bool(_SSHPASS.search(command))
    )


def _prune_in_connection(conn: sqlite3.Connection, cutoff: float, max_rows: int) -> int:
    before = conn.total_changes
    conn.execute("DELETE FROM commands WHERE ts < ?", (cutoff,))
    conn.execute(
        "DELETE FROM commands WHERE id NOT IN "
        "(SELECT id FROM commands ORDER BY ts DESC, id DESC LIMIT ?)",
        (max_rows,),
    )
    return conn.total_changes - before


def record(
    command: str,
    cwd: str,
    exit_code: int,
    duration_ms: int,
    block_id: str,
    *,
    db_path: Path | None = None,
    ts: float | None = None,
) -> bool:
    """Persist one completed command; return False when privacy rules skip it."""

    if not isinstance(command, str):
        raise TypeError("command must be a string")
    if _private_command(command):
        return False
    if not isinstance(cwd, str) or not cwd or len(cwd) > MAX_CWD_LENGTH or _CONTROL.search(cwd):
        raise ValueError("cwd must be a nonempty path without control characters")
    if (
        not isinstance(block_id, str)
        or len(block_id) > MAX_BLOCK_ID_LENGTH
        or _CONTROL.search(block_id)
    ):
        raise ValueError("block_id must be text of at most 256 characters without control characters")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int) or exit_code < 0 or exit_code > 255:
        raise ValueError("exit_code must be between 0 and 255")
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0:
        raise ValueError("duration_ms must be a nonnegative integer")
    timestamp = time.time() if ts is None else float(ts)
    if not math.isfinite(timestamp):
        raise ValueError("ts must be finite")

    with _database(db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO commands (ts, command, cwd, exit_code, duration_ms, block_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (timestamp, command, cwd, exit_code, duration_ms, block_id),
        )
        # Amortize retention work over normal recording. Keeping this in the
        # insertion transaction avoids an extra connection and lock race.
        if cursor.lastrowid % _AUTO_PRUNE_INTERVAL == 0:
            _prune_in_connection(conn, time.time() - _RETENTION_DAYS * 86_400, _MAX_ROWS)
    return True


def search(
    *,
    query: str = "",
    cwd: str | None = None,
    kind: str = "all",
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict]:
    """Find commands, ranking failures, slow commands, then recent ones."""

    if kind not in {"all", "failed", "slow"}:
        raise ValueError("kind must be 'all', 'failed', or 'slow'")
    if not isinstance(query, str) or _CONTROL.search(query):
        raise ValueError("query must be text without control characters")
    if cwd is not None and (not isinstance(cwd, str) or not cwd or _CONTROL.search(cwd)):
        raise ValueError("cwd must be a nonempty path without control characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    limit = min(limit, MAX_SEARCH_LIMIT)

    where: list[str] = []
    params: list[object] = []
    if query:
        where.append("instr(lower(command), lower(?)) > 0")
        params.append(query)
    if cwd is not None:
        scope = cwd.rstrip("/") or "/"
        if scope != "/":
            where.append("(cwd = ? OR substr(cwd, 1, length(?) + 1) = ? || '/')")
            params.extend([scope, scope, scope])
        else:
            where.append("substr(cwd, 1, 1) = '/'")
    if kind == "failed":
        where.append("exit_code != 0")
    elif kind == "slow":
        where.append("duration_ms >= ?")
        params.append(SLOW_THRESHOLD_MS)
    predicate = " WHERE " + " AND ".join(where) if where else ""
    sql = (
        "SELECT id, ts, command, cwd, exit_code, duration_ms, block_id "
        "FROM commands" + predicate + " ORDER BY "
        "(CASE WHEN exit_code != 0 THEN 2 ELSE 0 END + "
        "CASE WHEN duration_ms >= ? THEN 1 ELSE 0 END) DESC, "
        "ts DESC, id DESC LIMIT ?"
    )
    params.extend([SLOW_THRESHOLD_MS, limit])
    with _database(db_path) as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def stats(*, db_path: Path | None = None) -> dict:
    """Return aggregate command counts and duration statistics."""

    with _database(db_path) as conn:
        row = conn.execute(
            "SELECT count(*) AS total, "
            "coalesce(sum(exit_code != 0), 0) AS failed, "
            "coalesce(sum(duration_ms >= ?), 0) AS slow, "
            "coalesce(avg(duration_ms), 0) AS average_duration_ms "
            "FROM commands",
            (SLOW_THRESHOLD_MS,),
        ).fetchone()
        total = int(row["total"])
        p95 = 0
        if total:
            offset = math.ceil(total * 0.95) - 1
            p95 = int(
                conn.execute(
                    "SELECT duration_ms FROM commands ORDER BY duration_ms ASC LIMIT 1 OFFSET ?",
                    (offset,),
                ).fetchone()[0]
            )
        return {
            "total": total,
            "failed": int(row["failed"]),
            "slow": int(row["slow"]),
            "average_duration_ms": float(row["average_duration_ms"]),
            "p95_duration_ms": p95,
        }


def prune(
    *,
    db_path: Path | None = None,
    older_than_days: int = 30,
    max_rows: int = 5_000,
) -> int:
    """Delete expired records, then retain only the newest ``max_rows``."""

    if isinstance(older_than_days, bool) or not isinstance(older_than_days, int) or older_than_days < 0:
        raise ValueError("older_than_days must be a nonnegative integer")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0:
        raise ValueError("max_rows must be a nonnegative integer")
    cutoff = time.time() - older_than_days * 86_400
    with _database(db_path) as conn:
        return _prune_in_connection(conn, cutoff, max_rows)
