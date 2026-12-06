"""depp's own output and what it keeps: the console, the run log, the journal.

Every line depp prints itself — banners, progress notes, warnings, errors,
summary boxes — goes through here to the console and to the running command's
run log, so the two never drift apart. The console gets level words, and
colour and markers on a terminal only (``FORCE_COLOR`` wins over
``NO_COLOR``; without either, the stream decides).

What depp keeps lives owner-only under ``$XDG_STATE_HOME/depp`` (see the
README's Journal section)::

    journal.jsonl                        one JSON line per depp command
    runs/2026-11-03T101503Z-deploy.log   that command's run log

A run log holds depp's lines and Ansible's (``ANSIBLE_LOG_PATH``, see
``run_log``), both plain, in Ansible's line format and clock: ``n=depp`` where
Ansible writes ``n=ansible``. depp creates it owner-only when the command
starts, under a name no other run has (a second command started in the same
second gets ``-2``), and flushes each line; a command that wrote nothing
leaves no file. Writing is best effort: a failure warns and changes neither
what the command did nor its exit status.
"""

from __future__ import annotations

import contextlib
import datetime
import getpass
import itertools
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
    """Create this command's run log, dropping the oldest; none on failure."""
    global _run_log, _file
    _run_log, _file = None, None
    stem = f"{started:%Y-%m-%dT%H%M%SZ}-{command}"
    try:
        runs = state_dir() / "runs"
        runs.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        runs.mkdir(mode=0o700, exist_ok=True)
        logs = sorted(runs.glob("*.log"))
        for old in logs[: max(0, len(logs) - RUN_LOGS_KEPT)]:
            old.unlink(missing_ok=True)  # another depp may have been first
        for n in itertools.count(1):
            path = runs / (f"{stem}.log" if n == 1 else f"{stem}-{n}.log")
            try:
                _file = _open_append(path, new=True)
                break
            except FileExistsError:
                continue  # taken by a command started in the same second
    except (OSError, RuntimeError) as error:  # RuntimeError: no home directory
        _warn(error)
        return
    _run_log = path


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
    try:
        if run_log is not None and run_log.stat().st_size == 0:
            run_log.unlink()  # neither depp nor Ansible wrote to it
            run_log = None
    except OSError:
        run_log = None
    try:
        state_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
        with _open_append(state_dir() / "journal.jsonl") as fh:
            line = {**entry, "log": str(run_log) if run_log else None}
            fh.write(json.dumps(line) + "\n")
    except (OSError, RuntimeError) as error:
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


def summary(title: str, lines: list[str], ok: bool = False) -> None:
    """A result block: a title line, then the lines indented.

    ``ok`` marks a success: ``+`` on a terminal, and green. A plan or a
    pre-flight notice has no marker. The console block is preceded by a blank
    line; the run log gets one plain record, the way Ansible writes a
    multi-line message.
    """
    heading = f"+ {title}" if ok and sys.stdout.isatty() else title
    heading = _paint(heading, _GREEN if ok else "", sys.stdout)
    body = [f"  {line}" if line else "" for line in lines]
    print("\n" + "\n".join([heading, *body]), flush=True)
    _write("INFO", "\n".join([title, *body]))


def _problem(word: str, level: str, color: str, msg: str) -> None:
    print(_paint(f"{word}: {msg}", color, sys.stderr), file=sys.stderr)
    _write(level, msg)


def _paint(text: str, color: str, stream) -> str:
    forced = os.environ.get("FORCE_COLOR")
    plain = os.environ.get("NO_COLOR") or not stream.isatty()
    return f"{color}{text}{_RESET}" if color and (forced or not plain) else text


def _write(level: str, text: str) -> None:
    """One record in the run log, in Ansible's format; a failure warns once."""
    global _file
    if _file is None:
        return
    now = datetime.datetime.now()
    stamp = f"{now:%Y-%m-%d %H:%M:%S},{now.microsecond // 1000:03d}"
    try:
        _file.write(f"{stamp} p={os.getpid()} u={_USER} n=depp {level}| {text}\n")
        _file.flush()
    except OSError as error:
        with contextlib.suppress(OSError):
            _file.close()
        _file = None  # stop writing; finish() still names what was written
        _warn(error)


def _open_append(path: Path, new: bool = False) -> TextIO:
    """Open ``path`` to append, created owner-only; ``new``: must not exist."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | (os.O_EXCL if new else 0)
    fd = os.open(path, flags, 0o600)
    # A path from argv or the disk need not be UTF-8: escape, never crash.
    return os.fdopen(fd, "a", encoding="utf-8", errors="backslashreplace")


def _warn(error: Exception) -> None:
    # Printed directly: a warning about the run log cannot go into it.
    print(f"Warning: could not write depp's journal: {error}", file=sys.stderr)
