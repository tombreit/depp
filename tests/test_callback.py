"""depp's compact stdout callback, driven through the runner by real Ansible."""

import re
from pathlib import Path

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
