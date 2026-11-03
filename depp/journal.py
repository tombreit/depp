"""depp's local journal: one JSON line per command, and its Ansible log.

Both live under ``$XDG_STATE_HOME/depp`` (default ``~/.local/state/depp``),
where the XDG Base Directory spec puts action history and logs::

    journal.jsonl                        one line per depp command
    runs/2026-11-03T101503Z-deploy.log   that command's full Ansible log

The directory is owner-only: a journal line holds the command line, which for
``depp exec`` can carry what a shell history would. Writing is best effort: a
failure prints a warning and changes neither what the command did nor its exit
status. A CI runner takes the journal with it unless the job points
``XDG_STATE_HOME`` into its workspace; the release history on the host is the
record that stays.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

# Earlier run logs kept when a command starts a new one.
RUN_LOGS_KEPT = 100


def state_dir() -> Path:
    """``$XDG_STATE_HOME/depp``, falling back to ``~/.local/state/depp``."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "depp"


def run_log_path(command: str, started: datetime.datetime) -> Path | None:
    """Name this command's Ansible log, dropping the oldest; None on failure."""
    runs = state_dir() / "runs"
    try:
        runs.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        runs.mkdir(mode=0o700, exist_ok=True)
        logs = sorted(runs.glob("*.log"))
        for old in logs[: max(0, len(logs) - RUN_LOGS_KEPT)]:
            old.unlink()
    except OSError as error:
        _warn(error)
        return None
    return runs / f"{started:%Y-%m-%dT%H%M%SZ}-{command}.log"


def append(entry: dict) -> None:
    """Add one line to journal.jsonl, creating it owner-only."""
    path = state_dir() / "journal.jsonl"
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError as error:
        _warn(error)


def _warn(error: OSError) -> None:
    print(f"Warning: could not write depp's journal: {error}", file=sys.stderr)
