"""depp's compact Ansible screen output: one aligned line per task.

    ok          0.4s  Build local Podman image
    changed     6.8s  Synchronize image archive to remote server
    FAILED     30.0s  Wait for the app to serve on http://127.0.0.1:8100/
                      Status code was -1 and not [200, ...]: Connection refused
    13 ok · 5 changed · 2 skipped · 0 failed · 52.3s

depp's runner selects this callback unless ``--verbose`` is given. On a
terminal, the running task is shown on a line that is rewritten when it ends;
anywhere else (CI) only finished lines are printed. Every result also goes in
full to the Ansible log when ``ANSIBLE_LOG_PATH`` is set, so the short screen
output loses nothing for later diagnosis.
"""

from __future__ import annotations

import json
import sys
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
CLEAR_LINE = "\r\033[K"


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

    # -- task start ---------------------------------------------------------

    def v2_playbook_on_task_start(self, task, is_conditional):
        self._task_name = task.get_name().strip()
        self._task_started = time.monotonic()
        self._item_failures = []
        self._show_running()

    def v2_playbook_on_handler_task_start(self, task):
        self.v2_playbook_on_task_start(task, False)

    def v2_runner_retry(self, result):
        attempt = result.result.get("attempts", 0)
        retries = result.result.get("retries", 0)
        self._show_running(f" (attempt {attempt}/{retries})")

    # -- task results -------------------------------------------------------

    def v2_runner_on_ok(self, result):
        self._clear_running()
        if isinstance(result.task, TaskInclude):
            return
        self._log(result)
        self._warnings(result)
        if result.result.get("changed", False):
            self._line("changed", C.COLOR_CHANGED)
        else:
            self._line("ok", C.COLOR_OK)
        if result.task.action in DEBUG_ACTIONS:
            self._details(_debug_lines(result.result))

    def v2_runner_on_skipped(self, result):
        self._clear_running()
        self._log(result)
        self._line("skipped", C.COLOR_SKIP, timed=False)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self._clear_running()
        self._log(result)
        self._warnings(result)
        if ignore_errors:
            self._line("ignored", C.COLOR_SKIP)
        else:
            self._line("FAILED", C.COLOR_ERROR)
        self._details(self._item_failures + _failure_lines(result.result))

    def v2_runner_on_unreachable(self, result):
        self._clear_running()
        self._log(result)
        self._line("UNREACH", C.COLOR_UNREACHABLE)
        self._details(_failure_lines(result.result))

    def v2_runner_item_on_failed(self, result):
        # Shown with the task's own line once the whole loop has finished.
        self._warnings(result)
        label = self._get_item_label(result.result)
        lines = _failure_lines(result.result)
        self._item_failures.append(f"item {label}: {lines[0] if lines else 'failed'}")

    def v2_playbook_on_stats(self, stats):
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
        self._display.display("  " + " · ".join(parts))

    # -- output helpers -----------------------------------------------------

    def _line(self, status: str, color: str, *, timed: bool = True) -> None:
        duration = f"{time.monotonic() - self._task_started:.1f}s" if timed else ""
        status_column = stringc(f"{status:<9}", color)
        self._display.display(f"  {status_column}{duration:>7}  {self._task_name}")

    def _details(self, lines: list[str]) -> None:
        for line in lines:
            self._display.display(f"{INDENT}{line}")

    def _show_running(self, suffix: str = "") -> None:
        if not self._live:
            return
        self._display.display(
            f"{CLEAR_LINE}  {'…':<9}{'':>7}  {self._task_name}{suffix}",
            newline=False,
            screen_only=True,
        )
        self._live_shown = True

    def _clear_running(self) -> None:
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

    def _log(self, result) -> None:
        """The full result, for the log file only (if one is configured)."""
        dump = self._dump_results(result.result, keep_invocation=True)
        self._display.display(f"{self._task_name}: {dump}", log_only=True)


def _debug_lines(result: dict) -> list[str]:
    """What a debug task meant to show: its msg, or the variable it printed."""
    if "msg" in result:
        value = result["msg"]
    else:
        shown = {k: v for k, v in result.items() if not k.startswith("_")}
        shown.pop("changed", None)
        shown.pop("failed", None)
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
