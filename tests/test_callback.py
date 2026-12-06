"""depp's compact stdout callback, driven through the runner by real Ansible."""

import io
import re
import sys
import time
from pathlib import Path

import pytest

from depp.ansible_callback import depp as callback_module
from depp.ansible_callback.depp import CallbackModule
from depp.ansible_common import runner

PLAYBOOK = """\
- hosts: all
  gather_facts: false
  tasks:
    - name: Say something
      ansible.builtin.debug:
        msg: ["first line", "second line"]
    - name: Change something
      ansible.builtin.command: "true"
    - name: Skip this
      ansible.builtin.debug:
        msg: never shown
      when: false
    - name: Keep a secret
      ansible.builtin.command: "echo hunter2"
      no_log: true
    - name: Fail with a reason
      ansible.builtin.command: "sh -c 'echo first >&2; echo oops >&2; exit 3'"
"""
LOCALHOST = {
    "all": {
        "hosts": {
            "localhost": {
                "ansible_connection": "local",
                "ansible_python_interpreter": "auto_silent",
            }
        }
    }
}


def run(tmp_path, capfd, verbose=0, playbook_text=PLAYBOOK):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(playbook_text)
    rc = runner.run_ansible_playbook(
        playbook_path=playbook, inventory=LOCALHOST, extra_vars={}, verbose=verbose
    )
    return rc, capfd.readouterr().out


def test_one_aligned_line_per_task(tmp_path, capfd):
    rc, out = run(tmp_path, capfd)
    lines = out.splitlines()

    assert rc != 0
    assert "TASK [" not in out
    assert "PLAY RECAP" not in out
    assert re.fullmatch(r"  ok\s+\d+\.\ds  Say something", lines[0])
    # Details sit under the task name, whatever the status was.
    assert lines[1:3] == [" " * 20 + "first line", " " * 20 + "second line"]
    assert re.fullmatch(r"  changed\s+\d+\.\ds  Change something", lines[3])
    assert re.fullmatch(r"  skipped\s+Skip this", lines[4])
    assert re.fullmatch(r"  changed\s+\d+\.\ds  Keep a secret", lines[5])
    assert re.fullmatch(r"  FAILED\s+\d+\.\ds  Fail with a reason", lines[6])
    assert lines[-3:-1] == [" " * 22 + "first", " " * 22 + "oops"]
    assert re.fullmatch(
        r"  3 ok · 2 changed · 1 skipped · 1 failed · \d+\.\ds", lines[-1]
    )
    assert "hunter2" not in out
    assert "never shown" not in out


def test_full_results_go_to_the_log_only(tmp_path, capfd, monkeypatch):
    log = tmp_path / "run.log"
    monkeypatch.setenv("ANSIBLE_LOG_PATH", str(log))

    _rc, out = run(tmp_path, capfd)
    logged = log.read_text()

    assert '"rc": 3' not in out
    assert '"rc": 3' in logged
    assert "Fail with a reason" in logged
    assert "hunter2" not in logged


def test_verbose_shows_ansibles_own_output(tmp_path, capfd):
    _rc, out = run(tmp_path, capfd, verbose=1)

    assert "TASK [Say something]" in out
    assert "PLAY RECAP" in out


LOOPS = """\
- hosts: all
  gather_facts: true
  gather_subset: [min]
  tasks:
    - name: Short items
      ansible.builtin.command: "true"
      changed_when: false
      loop: [one, two]
    - name: Long items
      ansible.builtin.command: "true"
      changed_when: item != "a"
      loop:
        - "{{ 'a' }}"
        - "{{ 'b' * 70 }}"
    - name: Labelled items
      ansible.builtin.command: "true"
      changed_when: false
      loop: [{name: first, secret: x}]
      loop_control:
        label: "{{ item.name }}"
    - name: Secret items
      ansible.builtin.command: "echo {{ item }}"
      loop: [hunter2]
      no_log: true
    - name: Skipped items
      ansible.builtin.command: "true"
      changed_when: false
      loop: [kept, dropped]
      when: item == "kept"
    - name: Say per item
      ansible.builtin.debug:
        msg: "said {{ item }}"
      loop: [x, y]
    - name: Show a variable per item
      ansible.builtin.debug:
        var: shown
      vars:
        shown: "value {{ vol }}"
      loop: [x]
      loop_control:
        loop_var: vol
        index_var: position
        extended: true
    - name: Show a list named results
      ansible.builtin.debug:
        var: results
      vars:
        results: [first, second]
    - name: "Look in {{ ansible_facts.env.HOME ~ '/sub' }}"
      ansible.builtin.debug:
        msg: "{{ ansible_facts.env.HOME }}"
    - name: Home items
      ansible.builtin.command: "true"
      changed_when: false
      loop: ["{{ ansible_facts.env.HOME ~ '/a' }}"]
"""


def test_loop_items_follow_the_task_line(tmp_path, capfd):
    rc, out = run(tmp_path, capfd, playbook_text=LOOPS)
    lines = out.splitlines()

    assert rc == 0

    def details(name):
        index = next(i for i, line in enumerate(lines) if line.endswith(f"  {name}"))
        following = []
        for line in lines[index + 1 :]:
            if not line.startswith(" " * 20):
                break
            following.append(line.strip())
        return following

    assert details("Short items") == ["one, two"]
    # Too long for one line; only some changed, and those are marked.
    assert details("Long items") == ["a", "b" * 70 + " (changed)"]
    assert details("Labelled items") == ["first"]
    assert details("Secret items") == []
    assert details("Skipped items") == ["kept"]
    assert details("Say per item") == ["said x", "said y"]
    assert details("Show a variable per item") == ["value x"]
    assert details("Show a list named results") == ["first", "second"]
    assert "hunter2" not in out


def test_names_and_items_write_the_home_directory_as_tilde(tmp_path, capfd):
    _rc, out = run(tmp_path, capfd, playbook_text=LOOPS)

    assert "  Look in ~/sub" in out
    assert " " * 20 + "~/a" in out
    # Only the names: a message still shows the full path.
    assert str(Path.home()) in out


# -- on a terminal: markers, the spinner, and the lock that keeps them apart --


class _Terminal(io.StringIO):
    """A stdout that claims to be a terminal."""

    def isatty(self):
        return True


class FakeDisplay:
    """Records the callback's writes: (message, display kwargs)."""

    verbosity = 0  # _dump_results reads it

    def __init__(self):
        self.entries: list[tuple[str, dict]] = []

    def display(self, msg, **kwargs):
        self.entries.append((msg, kwargs))

    @property
    def lines(self):
        """The printed lines: no log-only dumps, no live-line rewrites."""
        return [
            msg
            for msg, kwargs in self.entries
            if not kwargs.get("log_only") and not kwargs.get("screen_only")
        ]

    def frames(self):
        return [
            msg
            for msg, kwargs in self.entries
            if kwargs.get("screen_only")
            and any(frame in msg for frame in callback_module.FRAMES)
        ]


class FakeHost:
    def get_name(self):
        return "localhost"


class FakeTask:
    action = "ansible.builtin.command"

    def __init__(self, name):
        self._name = name

    def get_name(self):
        return self._name


class FakeResult:
    def __init__(self, task, result=None):
        self.task = task
        self.result = result or {}
        self.host = FakeHost()


class FakeStats:
    processed = ["localhost"]

    def summarize(self, host):
        return {"ok": 1, "changed": 0, "skipped": 0, "failures": 0, "unreachable": 0}


# Callbacks a test built, so their spinner threads stop with the test.
BUILT: list[CallbackModule] = []


@pytest.fixture(autouse=True)
def stop_built_callbacks():
    BUILT.clear()
    yield
    for cb in BUILT:
        cb._stop.set()
        if cb._spinner is not None:
            cb._spinner.join(timeout=1)
    BUILT.clear()


def make_terminal(monkeypatch):
    """A callback whose stdout is a terminal, with a recording display."""
    monkeypatch.setattr(sys, "stdout", _Terminal())
    # No colour codes, so the assertions can look at the plain text.
    monkeypatch.setattr(callback_module, "stringc", lambda text, color: text)
    cb = CallbackModule()
    cb._display = FakeDisplay()
    BUILT.append(cb)
    return cb


def test_task_lines_carry_markers_on_a_terminal(monkeypatch):
    cb = make_terminal(monkeypatch)

    task = FakeTask("Build local Podman image")
    cb.v2_playbook_on_task_start(task, False)
    cb.v2_runner_on_ok(FakeResult(task, {"changed": False}))
    line = cb._display.lines[0]
    assert line.startswith("  ✓ ok")
    assert line.endswith("Build local Podman image")
    # The marker sits in the status column; the name column does not move.
    assert line.index("Build") == 20

    cb.v2_playbook_on_task_start(FakeTask("Synchronize"), False)
    cb.v2_runner_on_ok(FakeResult(FakeTask("Synchronize"), {"changed": True}))
    assert cb._display.lines[-1].startswith("  ✓ changed")

    cb.v2_runner_on_skipped(FakeResult(FakeTask("Skip this")))
    assert cb._display.lines[-1].startswith("  · skipped")

    cb.v2_runner_on_failed(FakeResult(FakeTask("Fail with a reason")))
    assert cb._display.lines[-1].startswith("  ✗ FAILED")

    cb.v2_runner_on_failed(FakeResult(FakeTask("Ignored")), ignore_errors=True)
    assert cb._display.lines[-1].startswith("  · ignored")

    cb.v2_runner_on_unreachable(FakeResult(FakeTask("Gone")))
    assert cb._display.lines[-1].startswith("  ✗ UNREACH")


def test_pipes_keep_the_plain_words():
    # Under pytest, stdout is not a terminal: no markers, no spinner thread.
    monkeypatch_stringc = callback_module.stringc
    try:
        callback_module.stringc = lambda text, color: text
        cb = CallbackModule()
        cb._display = FakeDisplay()
        BUILT.append(cb)
        assert cb._spinner is None
        cb.v2_runner_on_ok(FakeResult(FakeTask("Build"), {"changed": False}))
        line = cb._display.lines[0]
        assert line.startswith("  ok")
        assert "✓" not in line
    finally:
        callback_module.stringc = monkeypatch_stringc


def test_the_running_line_spins_only_after_a_delay(monkeypatch):
    monkeypatch.setattr(callback_module, "SPINNER_PERIOD", 0.01)
    cb = make_terminal(monkeypatch)
    cb.v2_playbook_on_task_start(FakeTask("Synchronize the image archive"), False)

    time.sleep(0.1)  # ten periods, but the task has run under the delay
    assert cb._display.frames() == []

    cb._task_started -= callback_module.SPINNER_DELAY + 0.1
    time.sleep(0.1)
    frames = cb._display.frames()
    assert len(frames) >= 2  # generous: the period is 10 ms
    assert all("Synchronize the image archive" in frame for frame in frames)
    # Frames are screen-only: they never reach the run log.
    logged = [msg for msg, kwargs in cb._display.entries if kwargs.get("log_only")]
    assert all(
        not any(frame in msg for frame in callback_module.FRAMES) for msg in logged
    )


def test_frames_keep_the_retry_suffix(monkeypatch):
    monkeypatch.setattr(callback_module, "SPINNER_PERIOD", 0.01)
    cb = make_terminal(monkeypatch)
    cb.v2_playbook_on_task_start(FakeTask("Wait for the app"), False)
    cb.v2_runner_retry(
        FakeResult(FakeTask("Wait for the app"), {"attempts": 1, "retries": 3})
    )
    cb._task_started -= callback_module.SPINNER_DELAY + 0.1
    time.sleep(0.05)
    frames = cb._display.frames()
    assert frames and all("(attempt 1/3)" in frame for frame in frames)


def test_the_spinner_stops_before_the_stats_line(monkeypatch):
    monkeypatch.setattr(callback_module, "SPINNER_PERIOD", 0.01)
    cb = make_terminal(monkeypatch)
    cb.v2_playbook_on_task_start(FakeTask("Slow"), False)
    cb._task_started -= callback_module.SPINNER_DELAY + 0.1
    time.sleep(0.05)
    assert cb._spinner.is_alive()

    cb.v2_playbook_on_stats(FakeStats())
    assert not cb._spinner.is_alive()
    count = len(cb._display.entries)
    time.sleep(0.05)
    assert len(cb._display.entries) == count  # nothing lands after the stop
    assert cb._display.lines[-1].startswith("  1 ok")
