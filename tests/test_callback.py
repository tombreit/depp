"""depp's compact stdout callback, driven through the runner by real Ansible."""

import io
import os
import re
import sys
from pathlib import Path

import pytest

from depp.ansible_callback import depp as callback_module
from depp.ansible_callback.depp import CLEAR_LINE, CallbackModule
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


def run(tmp_path, capfd, verbose=0, playbook_text=PLAYBOOK, inventory=LOCALHOST):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(playbook_text)
    rc = runner.run_ansible_playbook(
        playbook_path=playbook, inventory=inventory, extra_vars={}, verbose=verbose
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
    # The task lines reach the log plain, as the screen shows them off a
    # terminal.
    assert re.search(r"\|   ok\s+\d+\.\ds  Say something$", logged, re.M)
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


# -- on a terminal: the status markers ---------------------------------------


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
    def screen(self):
        """The finished lines on screen: no log-only dumps, no live line."""
        return [
            msg
            for msg, kwargs in self.entries
            if not kwargs.get("log_only") and not msg.startswith(CLEAR_LINE)
        ]

    @property
    def logged(self):
        """What the Ansible log gets."""
        return [msg for msg, kwargs in self.entries if not kwargs.get("screen_only")]


class FakeHost:
    def get_name(self):
        return "localhost"


class FakeTask:
    action = "ansible.builtin.command"

    def __init__(self, name, become=False):
        self._name = name
        self.become = become

    def get_name(self):
        return self._name


class FakeResult:
    def __init__(self, task, result=None):
        self.task = task
        self.result = result or {}
        self.host = FakeHost()


def make_callback(monkeypatch, stdout):
    """A callback writing to ``stdout``, with a recording display."""
    monkeypatch.setattr(sys, "stdout", stdout)
    # No colour codes, so the assertions can look at the plain text.
    monkeypatch.setattr(callback_module, "stringc", lambda text, color: text)
    cb = CallbackModule()
    cb._display = FakeDisplay()
    return cb


def test_task_lines_carry_markers_on_a_terminal(monkeypatch):
    cb = make_callback(monkeypatch, _Terminal())

    task = FakeTask("Build local Podman image")
    cb.v2_playbook_on_task_start(task, False)
    cb.v2_runner_on_ok(FakeResult(task, {"changed": False}))
    line = cb._display.screen[0]
    assert line.startswith("+ ok ")
    assert line.endswith("Build local Podman image")
    # The marker sits in the margin; the status and name columns do not move.
    assert line.index("ok") == 2
    assert line.index("Build") == 20
    # The log gets the plain line a pipe shows.
    assert "  " + line[2:] in cb._display.logged

    cb.v2_playbook_on_task_start(FakeTask("Synchronize"), False)
    cb.v2_runner_on_ok(FakeResult(FakeTask("Synchronize"), {"changed": True}))
    assert cb._display.screen[-1].startswith("+ changed")

    cb.v2_runner_on_skipped(FakeResult(FakeTask("Skip this")))
    assert cb._display.screen[-1].startswith("- skipped")

    cb.v2_runner_on_failed(FakeResult(FakeTask("Fail with a reason")))
    assert cb._display.screen[-1].startswith("x FAILED")

    cb.v2_runner_on_failed(FakeResult(FakeTask("Ignored")), ignore_errors=True)
    assert cb._display.screen[-1].startswith("- ignored")

    cb.v2_runner_on_unreachable(FakeResult(FakeTask("Gone")))
    assert cb._display.screen[-1].startswith("x UNREACH")

    # No marker ever reaches the log.
    assert not any(re.match(r"[+x-] ", line) for line in cb._display.logged)


def test_pipes_keep_the_plain_words(monkeypatch):
    cb = make_callback(monkeypatch, io.StringIO())

    cb.v2_playbook_on_task_start(FakeTask("Build"), False)
    cb.v2_runner_on_ok(FakeResult(FakeTask("Build"), {"changed": False}))
    line = cb._display.screen[0]
    assert re.fullmatch(r"  ok\s+\d+\.\ds  Build", line)
    # Screen and log get the same plain line.
    assert line in cb._display.logged


def failed_facts(stderr):
    """What Ansible returns when gathering facts fails."""
    return {
        "msg": "The following modules failed to execute: ansible.legacy.setup.",
        "failed_modules": {
            "ansible.legacy.setup": {
                "failed": True,
                "msg": "Module result deserialization failed.",
                "module_stderr": stderr,
                "module_stdout": "",
            }
        },
    }


def test_failed_facts_show_the_modules_own_error(monkeypatch):
    cb = make_callback(monkeypatch, io.StringIO())

    task = FakeTask("Gathering Facts")
    cb.v2_playbook_on_task_start(task, False)
    cb.v2_runner_on_failed(FakeResult(task, failed_facts("no space left\n")))

    assert [line.strip() for line in cb._display.screen[1:]] == [
        "The following modules failed to execute: ansible.legacy.setup.",
        "Module result deserialization failed.",
        "module_stderr:",
        "no space left",
    ]


# sudo without a password, on a host that speaks German.
FAKE_SUDO = """\
#!/bin/sh
if [ "$LC_ALL" = C ]; then
    echo "sudo: a password is required" >&2
else
    echo "sudo: Ein Passwort ist notwendig" >&2
fi
exit 1
"""
# Runs the remote command, ssh's last argument, on this machine.
FAKE_SSH = """\
#!/bin/sh
for command; do :; done
exec sh -c "$command"
"""


@pytest.mark.parametrize("connection", ["local", "ssh"])
def test_a_missing_sudo_password_names_the_option(
    tmp_path, capfd, monkeypatch, connection
):
    for name, script in (("sudo", FAKE_SUDO), ("ssh", FAKE_SSH)):
        (tmp_path / name).write_text(script)
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    # Every machine has this one, and the fake sudo takes only C for English.
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    for name in ("ANSIBLE_BECOME_EXE", "ANSIBLE_SUDO_EXE"):
        monkeypatch.delenv(name, raising=False)
    host = {
        "ansible_connection": connection,
        "ansible_ssh_executable": str(tmp_path / "ssh"),
        "ansible_python_interpreter": sys.executable,
    }

    rc, out = run(
        tmp_path,
        capfd,
        playbook_text="- hosts: all\n  become: true\n  tasks: []\n",
        inventory={"all": {"hosts": {"example.com": host}}},
    )

    assert rc != 0
    assert "Ein Passwort" not in out
    assert [line.strip() for line in out.splitlines()[-3:-1]] == [
        "sudo on example.com needs a password.",
        "Run depp provision again with -K, --ask-become-pass.",
    ]


def test_a_warning_from_sudo_is_not_a_missing_password(monkeypatch):
    cb = make_callback(monkeypatch, io.StringIO())

    warning = "sudo: unable to resolve host example: Name or service not known"
    task = FakeTask("Gathering Facts", become=True)
    cb.v2_runner_on_failed(FakeResult(task, failed_facts(warning)))

    assert cb._display.screen[-1].strip() == warning


def test_sudo_in_an_image_build_is_not_the_hosts(monkeypatch):
    cb = make_callback(monkeypatch, io.StringIO())

    error = "sudo: a password is required"
    cb.v2_runner_on_failed(FakeResult(FakeTask("Build"), {"msg": error}))

    assert cb._display.screen[-1].strip() == error
