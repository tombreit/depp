"""depp's compact Ansible screen output: one aligned line per task.

    ok          0.4s  Build local Podman image
    changed     6.8s  Synchronize the image archive to example.org:~/.cache/depp/app.tar
    ok          0.9s  Ensure the podman volumes exist
                      app-media, app-db
    FAILED     30.0s  Wait for the app to serve on http://127.0.0.1:8100/
                      Status code was -1 and not [200, ...]: Connection refused
    13 ok · 5 changed · 2 skipped · 0 failed · 52.3s

On a terminal the lines carry markers (``✓ ok``, ``· skipped``, ``✗ FAILED``)
and the running-task line spins once its task has run for a while, so the
slow steps — the image build, the transfer — show progress while the
sub-second ones never flicker. A pipe or a CI log keeps the plain words
above, byte for byte.

depp's runner selects this callback unless ``--verbose`` is given. On a
terminal, the running task is shown on a line that is rewritten when it ends;
anywhere else (CI) only finished lines are printed. Every result also goes in
full to the Ansible log when ``ANSIBLE_LOG_PATH`` is set, so the short screen
output loses nothing for later diagnosis.

A loop task lists its items below its line, so a name like "Ensure the podman
volumes exist" still says which. The host's home directory is written as ``~``
in task names and loop items, so the paths they name stay short.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time

from ansible import constants as C
from ansible.playbook.task_include import TaskInclude
from ansible.plugins.callback import CallbackBase
from ansible.utils.color import stringc

DOCUMENTATION = """
name: depp
type: stdout
short_description: One aligned line per task
description:
  - Compact screen output for depp's bundled playbooks.
"""

DEBUG_ACTIONS = ("debug", "ansible.builtin.debug", "ansible.legacy.debug")
# How many trailing lines of stderr (or stdout) a failure shows.
FAILURE_TAIL = 20
# Width of the status and duration columns, so details line up with names.
INDENT = " " * 20
# Loop items share one detail line while they fit in this many characters.
ITEMS_WIDTH = 60
CLEAR_LINE = "\r\033[K"
# A task runs this long before its line animates, and then a frame lands this
# often: slow tasks spin, fast ones never flicker. The frames and the markers
# are wide-ambiguous Unicode; alignment assumes the narrow rendering almost
# every terminal uses.
SPINNER_DELAY = 2.0
SPINNER_PERIOD = 0.12
FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MARKERS = {
    "ok": "✓",
    "changed": "✓",
    "skipped": "·",
    "ignored": "·",
    "FAILED": "✗",
    "UNREACH": "✗",
}


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "depp"

    def __init__(self):
        super().__init__()
        self._live = sys.stdout.isatty()
        self._live_shown = False
        self._task_name = ""
        self._task_started = time.monotonic()
        self._run_started = time.monotonic()
        self._item_failures: list[str] = []
        # (label, changed) of each item of the running loop task.
        self._items: list[tuple[str, bool]] = []
        # Each host's home directory, from its facts.
        self._homes: dict[str, str] = {}
        # The running-task line and every result line share one lock, so a
        # spinner frame can never smear into a result. The thread stops and
        # is joined before the stats line prints, and dies with the process
        # on a keyboard interrupt.
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._running_suffix = ""
        self._spinner: threading.Thread | None = None
        if self._live:
            self._spinner = threading.Thread(
                target=self._spin, name="depp-spinner", daemon=True
            )
            self._spinner.start()

    # -- task start ---------------------------------------------------------

    def v2_playbook_on_task_start(self, task, is_conditional):
        self._task_name = self._shorten_home(task.get_name().strip())
        self._task_started = time.monotonic()
        self._item_failures = []
        self._items = []
        self._show_running()

    def v2_playbook_on_handler_task_start(self, task):
        self.v2_playbook_on_task_start(task, False)

    def v2_runner_retry(self, result):
        attempt = result.result.get("attempts", 0)
        retries = result.result.get("retries", 0)
        self._show_running(f" (attempt {attempt}/{retries})")

    # -- task results -------------------------------------------------------

    def v2_runner_on_ok(self, result):
        # The whole sequence holds the lock: a spinner frame must not land
        # between the task's line and its details.
        with self._lock:
            self._clear_running()
            if isinstance(result.task, TaskInclude):
                return
            self._log(result)
            self._warnings(result)
            self._remember_home(result)
            if result.result.get("changed", False):
                self._line("changed", C.COLOR_CHANGED)
            else:
                self._line("ok", C.COLOR_OK)
            if result.task.action in DEBUG_ACTIONS:
                self._details(_debug_lines(result.result))
            else:
                self._details(_item_lines(self._items))

    def v2_runner_on_skipped(self, result):
        with self._lock:
            self._clear_running()
            self._log(result)
            self._line("skipped", C.COLOR_SKIP, timed=False)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        with self._lock:
            self._clear_running()
            self._log(result)
            self._warnings(result)
            if ignore_errors:
                self._line("ignored", C.COLOR_SKIP)
            else:
                self._line("FAILED", C.COLOR_ERROR)
            self._details(self._item_failures + _failure_lines(result.result))

    def v2_runner_on_unreachable(self, result):
        with self._lock:
            self._clear_running()
            self._log(result)
            self._line("UNREACH", C.COLOR_UNREACHABLE)
            self._details(_failure_lines(result.result))

    def v2_runner_item_on_ok(self, result):
        # Shown with the task's own line once the whole loop has finished.
        # An item of a no_log task is censored, its label included.
        if result.result.get("_ansible_no_log"):
            return
        label = self._shorten_home(str(self._get_item_label(result.result)))
        self._items.append((label, bool(result.result.get("changed", False))))

    def v2_runner_item_on_failed(self, result):
        # Shown with the task's own line once the whole loop has finished.
        self._warnings(result)
        label = self._shorten_home(str(self._get_item_label(result.result)))
        lines = _failure_lines(result.result)
        self._item_failures.append(f"item {label}: {lines[0] if lines else 'failed'}")

    def v2_playbook_on_stats(self, stats):
        self._stop.set()
        if self._spinner is not None:
            self._spinner.join(timeout=1)
        totals: dict[str, int] = {}
        for host in stats.processed:
            for key, value in stats.summarize(host).items():
                totals[key] = totals.get(key, 0) + value
        parts = [
            f"{totals.get('ok', 0)} ok",
            f"{totals.get('changed', 0)} changed",
            f"{totals.get('skipped', 0)} skipped",
            f"{totals.get('failures', 0) + totals.get('unreachable', 0)} failed",
        ]
        for key in ("rescued", "ignored"):
            if totals.get(key):
                parts.append(f"{totals[key]} {key}")
        parts.append(f"{time.monotonic() - self._run_started:.1f}s")
        with self._lock:
            self._display.display("  " + " · ".join(parts))

    # -- output helpers -----------------------------------------------------

    def _spin(self) -> None:
        """Rewrite the running-task line with spinner frames, on a delay."""
        frame = 0
        while not self._stop.is_set():
            self._stop.wait(SPINNER_PERIOD)
            if self._stop.is_set():
                break
            with self._lock:
                if not self._live_shown:
                    continue
                if time.monotonic() - self._task_started < SPINNER_DELAY:
                    continue
                marker = FRAMES[frame % len(FRAMES)]
                self._display.display(
                    f"{CLEAR_LINE}  {marker:<9}{'':>7}  "
                    f"{self._task_name}{self._running_suffix}",
                    newline=False,
                    screen_only=True,
                )
                frame += 1

    def _line(self, status: str, color: str, *, timed: bool = True) -> None:
        duration = f"{time.monotonic() - self._task_started:.1f}s" if timed else ""
        status_column = stringc(f"{self._marked(status):<9}", color)
        with self._lock:
            self._display.display(f"  {status_column}{duration:>7}  {self._task_name}")

    def _marked(self, status: str) -> str:
        """The status word with its terminal marker; pipes keep the word."""
        if self._live and status in MARKERS:
            return f"{MARKERS[status]} {status}"
        return status

    def _details(self, lines: list[str]) -> None:
        with self._lock:
            for line in lines:
                self._display.display(f"{INDENT}{line}")

    def _show_running(self, suffix: str = "") -> None:
        if not self._live:
            return
        self._running_suffix = suffix
        with self._lock:
            self._display.display(
                f"{CLEAR_LINE}  {'…':<9}{'':>7}  {self._task_name}{suffix}",
                newline=False,
                screen_only=True,
            )
            self._live_shown = True

    def _clear_running(self) -> None:
        with self._lock:
            if self._live_shown:
                self._display.display(CLEAR_LINE, newline=False, screen_only=True)
                self._live_shown = False

    def _warnings(self, result) -> None:
        """Show warnings and deprecations, but not Ansible's error banner.

        The banner repeats the failure message with a source excerpt; the
        task line and its details already say what failed.
        """
        result.result.pop("exception", None)
        self._handle_warnings(result.result)

    def _remember_home(self, result) -> None:
        """Note the host's home directory from the facts gathered on it."""
        facts = result.result.get("ansible_facts") or {}
        home = (facts.get("ansible_env") or {}).get("HOME")
        if home and home != "/":
            self._homes[result.host.get_name()] = home

    def _shorten_home(self, name: str) -> str:
        """Write the host's home directory as ``~`` in a task name or item.

        Only while the play runs on one host, or on hosts that share a home:
        otherwise ``~`` would not say whose.
        """
        homes = set(self._homes.values())
        if len(homes) != 1:
            return name
        (home,) = homes
        return re.sub(rf"(?<![\w.~/-]){re.escape(home)}(?![\w.-])", "~", name)

    def _log(self, result) -> None:
        """The full result, for the log file only (if one is configured)."""
        dump = self._dump_results(result.result, keep_invocation=True)
        self._display.display(f"{self._task_name}: {dump}", log_only=True)


def _item_lines(items: list[tuple[str, bool]]) -> list[str]:
    """The items of a loop: on one line while they fit, else one per line.

    When only some items changed, those are marked.
    """
    if not items:
        return []
    some_changed = len({changed for _label, changed in items}) > 1
    labels = [
        f"{label} (changed)" if some_changed and changed else label
        for label, changed in items
    ]
    joined = ", ".join(labels)
    return [joined] if len(joined) <= ITEMS_WIDTH else labels


def _debug_lines(result: dict) -> list[str]:
    """What a debug task meant to show: its msg, or the variable it printed.

    A looped debug task shows the message of each item it did not skip.
    """
    items = result.get("results")
    # Every item of a loop carries ansible_loop_var; `debug: var=results`
    # printing a variable that happens to be a list does not.
    if isinstance(items, list) and all(
        isinstance(item, dict) and "ansible_loop_var" in item for item in items
    ):
        lines = []
        for item in items:
            if not item.get("skipped"):
                lines += _debug_lines(item)
        return lines
    if "msg" in result:
        value = result["msg"]
    else:
        shown = {k: v for k, v in result.items() if not k.startswith("_")}
        # Loop bookkeeping, also under the names loop_control gave it.
        loop_keys = ("ansible_loop_var", "ansible_index_var", "ansible_loop")
        named = [result.get(key) for key in loop_keys[:2]]
        for key in ("changed", "failed", *loop_keys, *named):
            shown.pop(key, None)
        value = next(iter(shown.values())) if len(shown) == 1 else shown
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        return value.splitlines()
    return json.dumps(value, indent=2, default=str).splitlines()


def _failure_lines(result: dict) -> list[str]:
    """The message, then the tail of stderr (or stdout) of a failed task."""
    lines = []
    if result.get("msg"):
        lines += str(result["msg"]).splitlines()
    if result.get("censored"):
        lines.append(str(result["censored"]))
    for key in ("stderr", "module_stderr", "stdout", "module_stdout"):
        output = str(result.get(key) or "").strip()
        if output:
            lines.append(f"{key}:")
            lines += [f"  {line}" for line in output.splitlines()[-FAILURE_TAIL:]]
            break
    return lines
