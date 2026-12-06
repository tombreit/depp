"""depp's own output: one module, two sinks, plain messages.

Every line depp prints itself — the banners and progress lines, the warnings
and errors, the summary boxes — goes through here, so the console and the
run log never drift apart:

- the console gets the friendly line: level words and colour on a terminal
  only (``FORCE_COLOR`` wins over ``NO_COLOR``; without either, the stream
  decides), markers only on a terminal, no timestamps;
- the run log — the same file ``ANSIBLE_LOG_PATH`` fills for Ansible — gets
  a plain ``timestamp level message`` line, owner-only, no markers, no
  colour.

Writing is best effort, like the journal: a run log that cannot be opened or
written only prints a warning and changes neither what the command did nor
its exit status. Ansible's own task output is not handled here: the callback
in ``depp/ansible_callback`` prints it, and its full results already reach
the run log.
"""

from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_RESET = "\033[0m"

# The run log of the command that is running, if any, the open handle once
# the first line was written, and whether a write already failed (then depp
# stops trying, and stops warning).
_path: Path | None = None
_file = None
_sink_failed = False


def start(run_log: Path | None) -> None:
    """Point the file sink at this command's run log; None means console only.

    The file is created owner-only at depp's first line — before the playbook
    subprocess appends to the same path — and flushed line by line, so depp's
    lines and Ansible's stay in order. A command depp says nothing about
    leaves no empty file behind.
    """
    global _path, _file, _sink_failed
    _path = run_log
    _file = None
    _sink_failed = False


def stop() -> None:
    """Close the run log of the command that ended; only closing warns."""
    global _path, _file
    if _file is not None:
        try:
            _file.close()  # flushes
        except OSError as error:
            _fail(error)
        finally:
            _file = None
    _path = None


def info(msg: str) -> None:
    """One plain line: a banner, a progress note, the run-log hint."""
    print(msg)
    _write_file("info", msg)


def warn(msg: str) -> None:
    """A warning on stderr and in the run log."""
    print(_paint(f"Warning: {msg}", _YELLOW, sys.stderr), file=sys.stderr)
    _write_file("warning", msg)


def error(msg: str) -> None:
    """An error on stderr and in the run log."""
    print(_paint(f"Error: {msg}", _RED, sys.stderr), file=sys.stderr)
    _write_file("error", msg)


def summary(title: str, lines: list[str], ok: bool | None = None) -> None:
    """A result block: a title line, then the lines indented.

    ``ok`` picks the marker and the colour — ``+`` for a success, ``x`` for
    a failure, and no marker for a plan or a pre-flight notice. The markers
    are ASCII: the check marks other tools use are East-Asian width-
    ambiguous. The marker shows on a terminal only; the console block is
    preceded by a blank line, and the run-log copy is always plain.
    """
    marker, color = {True: ("+", _GREEN), False: ("x", _RED)}.get(ok, ("", ""))
    heading = f"{marker} {title}" if marker and sys.stdout.isatty() else title
    print()
    print(_paint(heading, color, sys.stdout))
    for line in lines:
        print(f"  {line}" if line else "")
    _write_file("info", title)
    for line in lines:
        _write_file(None, f"  {line}" if line else "")


def _paint(text: str, color: str, stream) -> str:
    if not color:
        return text
    if os.environ.get("FORCE_COLOR"):
        return f"{color}{text}{_RESET}"
    if os.environ.get("NO_COLOR"):
        return text
    return f"{color}{text}{_RESET}" if stream.isatty() else text


def _write_file(level: str | None, text: str) -> None:
    global _file
    if _path is None:
        return
    line = f"{_stamp()} {level} {text}" if level else text
    try:
        if _file is None:
            fd = os.open(_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            _file = os.fdopen(fd, "a", encoding="utf-8")
        _file.write(line + "\n")
        _file.flush()
    except OSError as error:
        _fail(error)


def _stamp() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fail(error: OSError) -> None:
    """Warn about a broken run log once; the command carries on without it."""
    global _sink_failed, _path
    if _sink_failed:
        return
    _sink_failed = True
    _path = None  # nothing more to try, and nothing more to warn about
    print(f"Warning: could not write depp's run log: {error}", file=sys.stderr)
