"""Run real Ansible, which every other test mocks.

The playbooks are otherwise only exercised against a real host. These tests
notice a syntax error, such as one in reset.yml, which deletes volume contents,
and they notice when Ansible cannot start at all, for example on a Python
version it does not support. The others check that depp starts the Ansible and
the collections installed with it, whatever else is on the machine, and that
project data in the inventory reaches a task verbatim instead of rendered.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import depp
from depp.ansible_common.runner import (
    ANSIBLE_DOC,
    ANSIBLE_PLAYBOOK,
    Unsafe,
    ansible_env,
    run_ansible_playbook,
)
from tests.playbook_tasks import PACKAGE, all_tasks

PLAYBOOKS = sorted(Path(depp.__file__).parent.glob("ansible_*/*.yml"))
BUNDLED_MODULE = "containers.podman.podman_image"


def run_ansible(command, **kwargs):
    return subprocess.run(
        command,
        env=ansible_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        **kwargs,
    )


def test_playbooks_are_found():
    # An empty glob would otherwise turn the test below into a silent no-op.
    assert PLAYBOOKS


@pytest.mark.parametrize(
    "playbook", PLAYBOOKS, ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_playbook_syntax(playbook):
    result = run_ansible([*ANSIBLE_PLAYBOOK, "--syntax-check", playbook])

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("variable", ["ANSIBLE_HOME", "ANSIBLE_COLLECTIONS_PATH"])
def test_other_collections_do_not_shadow_the_bundled_ones(
    tmp_path, monkeypatch, variable
):
    monkeypatch.setenv(variable, str(tmp_path))
    # ANSIBLE_HOME is searched as <home>/collections, the other as given.
    root = tmp_path / "collections" if variable == "ANSIBLE_HOME" else tmp_path
    stub = root / "ansible_collections/containers/podman/plugins/modules"
    stub.mkdir(parents=True)
    (stub / "podman_image.py").write_text(
        "DOCUMENTATION = '''\n"
        "module: podman_image\n"
        "short_description: stub\n"
        "description: stub\n"
        "author: stub\n"
        "'''\n"
    )

    result = run_ansible([*ANSIBLE_DOC, "--json", BUNDLED_MODULE])

    assert result.returncode == 0, result.stdout + result.stderr
    filename = json.loads(result.stdout)[BUNDLED_MODULE]["doc"]["filename"]
    assert not filename.startswith(str(tmp_path))


def test_force_color_reaches_ansible(monkeypatch):
    # One switch for depp's lines and Ansible's; Ansible's own wins if set.
    monkeypatch.delenv("ANSIBLE_FORCE_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    assert "ANSIBLE_FORCE_COLOR" not in ansible_env()

    monkeypatch.setenv("FORCE_COLOR", "1")
    assert ansible_env()["ANSIBLE_FORCE_COLOR"] == "1"

    monkeypatch.setenv("ANSIBLE_FORCE_COLOR", "false")
    assert ansible_env()["ANSIBLE_FORCE_COLOR"] == "false"


def test_unsafe_values_reach_the_task_verbatim(tmp_path):
    # Without !unsafe, Ansible renders the value: {{ 6 * 7 }} became 42, the
    # comment vanished, and a lookup would run on the control node.
    value = "x={{ 6 * 7 }} y={# gone #} z={% raw %}"
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        """\
---
- hosts: all
  gather_facts: false
  tasks:
    - ansible.builtin.copy:
        content: "{{ host_value }}"
        dest: "{{ out_dir }}/host"
        mode: "0600"
    - ansible.builtin.copy:
        content: "{{ private_value }}"
        dest: "{{ out_dir }}/private"
        mode: "0600"
"""
    )
    inventory = {
        "all": {
            "hosts": {
                "localhost": {
                    "ansible_connection": "local",
                    "ansible_python_interpreter": sys.executable,
                    "host_value": Unsafe(value),
                }
            }
        }
    }

    result = run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={"out_dir": str(tmp_path)},
        private_vars={"private_value": Unsafe(value)},
    )

    assert result == 0
    assert (tmp_path / "host").read_text() == value
    assert (tmp_path / "private").read_text() == value


@pytest.mark.parametrize("name", ["ansible.py", "yaml.py"])
def test_project_files_are_not_imported(tmp_path, name):
    # depp runs inside the project directory, which may be a cloned repo.
    (tmp_path / name).write_text("raise SystemExit('project code ran')\n")

    result = run_ansible([*ANSIBLE_PLAYBOOK, "--version"], cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_rsync_transfers_verify_the_host_key():
    # ansible.posix.synchronize defaults to verify_host: false, which runs ssh
    # with StrictHostKeyChecking=no, whatever --host-key-policy says.
    transfers = [
        task["ansible.posix.synchronize"]
        for playbook in PLAYBOOKS
        for task in all_tasks(playbook)
        if "ansible.posix.synchronize" in task
    ]

    assert transfers
    for transfer in transfers:
        assert transfer["verify_host"] is True
        assert transfer["use_ssh_args"] is True


def test_pod_restarts_go_through_the_health_gate():
    # Only ansible_common/tasks/restart_and_check.yml (re)starts the unit, so
    # no playbook can bring the pod back without waiting for the app to serve.
    for playbook in PLAYBOOKS:
        for task in all_tasks(playbook):
            module = task.get("ansible.builtin.systemd_service", {})
            assert module.get("state") not in ("started", "restarted"), playbook


def _conditions_and_delegation(node, when=(), delegated=False):
    """Yield (task, conditions, delegated), with what its blocks pass down."""
    if isinstance(node, list):
        for item in node:
            yield from _conditions_and_delegation(item, when, delegated)
        return
    own = node.get("when", [])
    when = (*when, *([own] if isinstance(own, str) else own))
    delegated = delegated or "delegate_to" in node
    keys = ("tasks", "pre_tasks", "handlers", "block", "rescue", "always")
    if any(key in node for key in ("tasks", "pre_tasks", "block")):
        for key in keys:
            yield from _conditions_and_delegation(node.get(key, []), when, delegated)
    else:
        yield node, when, delegated


def test_delegated_tasks_do_not_depend_on_the_connection():
    # A task delegated to localhost reads ansible_connection from localhost
    # ("local"; depp leaves it unset for SSH). A condition on it skipped the
    # image save in a real deploy while the rest of its block ran.
    task_files = sorted((PACKAGE / "ansible_common" / "tasks").glob("*.yml"))
    for path in [*PLAYBOOKS, *task_files]:
        tasks = _conditions_and_delegation(yaml.safe_load(path.read_text()))
        for task, when, delegated in tasks:
            if delegated:
                assert not any("ansible_connection" in str(c) for c in when), (
                    path.name,
                    task.get("name"),
                )


def test_apache_files_are_put_back_when_apache_rejects_them():
    # A rejected vhost left on disk fails the next Apache restart for every
    # site on the host: depp's Apache files are written only inside the block
    # that backs them up, tests them and puts the previous ones back.
    provision = PACKAGE / "ansible_provisioning" / "provision.yml"
    play = yaml.safe_load(provision.read_text())[0]
    guarded = next(
        task
        for task in play["tasks"]
        if any("ansible.builtin.template" in step for step in task.get("block", []))
    )
    writers = (
        "ansible.builtin.copy",
        "ansible.builtin.template",
        "ansible.builtin.file",
    )
    apache_files = {
        "{{ apache_extra_conf_path }}",
        "{{ apache_conf_path }}",
        "{{ apache_enabled_path }}",
    }

    assert "rescue" in guarded
    for task in all_tasks(provision):
        name = next((name for name in writers if name in task), None)
        module = task.get(name, {})
        target = module.get("dest", module.get("path"))
        if target in apache_files and module.get("state") != "absent":
            assert task in guarded["block"], task["name"]
            if name != "ansible.builtin.file":
                assert module["backup"] is True, task["name"]
                assert task["register"] in guarded["vars"]["apache_backups"]
    configtest = [step.get("ansible.builtin.command", {}) for step in guarded["block"]]
    assert {"cmd": "apachectl configtest"} in configtest


def test_provision_waits_for_the_certificate_after_the_reload():
    # mod_md requests a new site's certificate only after Apache has read its
    # vhost, so a wait before the reload would time out on every first
    # provision. The store is looked at before the reload, which activates a
    # certificate already waiting in staging/.
    provision = PACKAGE / "ansible_provisioning" / "provision.yml"
    play = yaml.safe_load(provision.read_text())[0]
    tasks = play["tasks"]

    def position(module):
        return next(
            index
            for index, task in enumerate(tasks)
            if "md_store_dir" in str(task.get(module, {}).get("path", ""))
        )

    look = position("ansible.builtin.stat")
    wait = position("ansible.builtin.wait_for")
    flushes = [
        index
        for index, task in enumerate(tasks)
        if task.get("ansible.builtin.meta") == "flush_handlers"
    ]
    assert any(look < flush < wait for flush in flushes)
    handlers = {handler["name"] for handler in play["handlers"]}
    assert tasks[look]["notify"] in handlers
    assert tasks[wait]["notify"] in handlers
