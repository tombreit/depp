"""depp's own output and what it keeps: the console, the run log, the journal.

Every line depp prints itself — the banners and progress lines, the warnings
and errors, the summary boxes — goes through here, to the console and to the
running command's run log, so the two never drift apart. The console gets the
friendly line: level words, and colour and markers on a terminal only
(``FORCE_COLOR`` wins over ``NO_COLOR``; without either, the stream decides).

What depp keeps lives under ``$XDG_STATE_HOME/depp`` (default
``~/.local/state/depp``), where the XDG Base Directory spec puts action
history and logs::

    journal.jsonl                        one JSON line per depp command
    runs/2026-11-03T101503Z-deploy.log   that command's run log

The run log is one file per command: depp's own lines and Ansible's, which
``ANSIBLE_LOG_PATH`` (see ``run_log``) appends to the same path. depp writes
its lines plain, in Ansible's line format and clock (``n=depp`` where Ansible
writes ``n=ansible``), so the file reads and sorts as one log. depp creates it
owner-only at its first line — before a playbook appends to it — and flushes
line by line, so both stay in order; a command depp says nothing about leaves
no file.

The directory is owner-only: a journal line holds the command line, which for
``depp exec`` can carry what a shell history would. Writing is best effort: a
failure prints a warning and changes neither what the command did nor its
exit status. A CI runner takes all this with it unless the job points
``XDG_STATE_HOME`` into its workspace; the release history on the host is the
record that stays.
"""

from __future__ import annotations

import datetime
import getpass
import json
import os
import sys
from pathlib import Path
from typing import TextIO

# Earlier run logs kept when a command starts a new one.
RUN_LOGS_KEPT = 100

_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_RESET = "\033[0m"

try:
    _USER = getpass.getuser()
except (KeyError, OSError):  # a container uid without a passwd entry
    _USER = f"uid={os.getuid()}"

# The running command's run log, if any, and its handle once depp wrote to it.
_run_log: Path | None = None
_file: TextIO | None = None


def state_dir() -> Path:
    """``$XDG_STATE_HOME/depp``, falling back to ``~/.local/state/depp``."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "depp"


def start(command: str, started: datetime.datetime) -> None:
    """Name this command's run log, dropping the oldest; none on failure."""
    global _run_log, _file
    _run_log, _file = None, None
    runs = state_dir() / "runs"
    try:
        runs.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        runs.mkdir(mode=0o700, exist_ok=True)
        logs = sorted(runs.glob("*.log"))
        for old in logs[: max(0, len(logs) - RUN_LOGS_KEPT)]:
            old.unlink()
    except OSError as error:
        _warn(error)
        return
    _run_log = runs / f"{started:%Y-%m-%dT%H%M%SZ}-{command}.log"


def run_log() -> Path | None:
    """The running command's run log, for Ansible's ``ANSIBLE_LOG_PATH``."""
    return _run_log


def finish(entry: dict) -> None:
    """Close the run log, add the command's journal line, name the run log.

    The journal line points at the run log if depp or Ansible wrote one, and
    so does the last line on stderr.
    """
    global _run_log, _file
    run_log, _run_log = _run_log, None
    if _file is not None:
        try:
            _file.close()
        except OSError as error:
            _warn(error)
        _file = None
    if run_log is not None and not run_log.exists():
        run_log = None
    try:
        state_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
        with _open_append(state_dir() / "journal.jsonl") as fh:
            line = {**entry, "log": str(run_log) if run_log else None}
            fh.write(json.dumps(line) + "\n")
    except OSError as error:
        _warn(error)
    if run_log is not None:
        print(f"Run log: {run_log}", file=sys.stderr)


def info(msg: str) -> None:
    """One plain line: a banner, a progress note."""
    print(msg, flush=True)
    _write("INFO", msg)


def warn(msg: str) -> None:
    """A warning on stderr and in the run log."""
    _problem("Warning", "WARNING", _YELLOW, msg)


def error(msg: str) -> None:
    """An error on stderr and in the run log."""
    _problem("Error", "ERROR", _RED, msg)


def summary(title: str, lines: list[str], ok: bool | None = None) -> None:
    """A result block: a title line, then the lines indented.

    ``ok`` picks the marker and the colour — ``+`` for a success, ``x`` for
    a failure, and no marker for a plan or a pre-flight notice. The marker
    shows on a terminal only; the console block is preceded by a blank line.
    The run log gets one plain record, the way Ansible writes a multi-line
    message.
    """
    marker, color = {True: ("+", _GREEN), False: ("x", _RED)}.get(ok, ("", ""))
    heading = f"{marker} {title}" if marker and sys.stdout.isatty() else title
    body = [f"  {line}" if line else "" for line in lines]
    print("\n" + "\n".join([_paint(heading, color, sys.stdout), *body]), flush=True)
    _write("INFO", "\n".join([title, *body]))


def _problem(word: str, level: str, color: str, msg: str) -> None:
    print(_paint(f"{word}: {msg}", color, sys.stderr), file=sys.stderr)
    _write(level, msg)


def _paint(text: str, color: str, stream) -> str:
    if not color:
        return text
    if os.environ.get("FORCE_COLOR"):
        return f"{color}{text}{_RESET}"
    if os.environ.get("NO_COLOR"):
        return text
    return f"{color}{text}{_RESET}" if stream.isatty() else text


def _write(level: str, text: str) -> None:
    """One of depp's records in the run log, in Ansible's line format.

    A failure warns once, then stops.
    """
    global _run_log, _file
    if _run_log is None:
        return
    now = datetime.datetime.now()
    stamp = f"{now:%Y-%m-%d %H:%M:%S},{now.microsecond // 1000:03d}"
    try:
        if _file is None:
            _file = _open_append(_run_log)
        _file.write(f"{stamp} p={os.getpid()} u={_USER} n=depp {level}| {text}\n")
        _file.flush()
    except OSError as error:
        _run_log = None
        _warn(error)


def _open_append(path: Path) -> TextIO:
    """Open ``path`` for appending, creating it owner-only."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def _warn(error: OSError) -> None:
    # Printed directly: a warning about the run log cannot go into it.
    print(f"Warning: could not write depp's journal: {error}", file=sys.stderr)
