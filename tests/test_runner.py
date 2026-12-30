"""Tests for the Ansible playbook subprocess runner."""

import stat
import sys
from pathlib import Path

import pytest
import yaml

import depp
from depp.ansible_common import runner


class VarsLoader(yaml.SafeLoader):
    """Reads the files depp writes for Ansible, tagged !unsafe as a whole."""


VarsLoader.add_constructor(
    "!unsafe", lambda loader, node: loader.construct_mapping(node, deep=True)
)


def read_vars(command, option):
    """The data in the file ``option`` (-i or -e) names in Ansible's argv."""
    path = Path(command[command.index(option) + 1].removeprefix("@"))
    return yaml.load(path.read_text(encoding="utf-8"), VarsLoader)


def test_runner_invokes_only_ansible_playbook(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    calls = []

    def fake_run(command, env):
        calls.append((command, env))
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    result = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert result == 0
    assert len(calls) == 1
    assert calls[0][0][:5] == [sys.executable, "-P", "-m", "ansible", "playbook"]


def test_variables_go_through_private_files_not_process_arguments(
    tmp_path, monkeypatch
):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    inventory = {"all": {"hosts": {"example.com": {"app_name": "example"}}}}
    secret = "do-not-expose"
    seen = {}

    def fake_run(command, _env):
        files = [
            Path(command[command.index(option) + 1].removeprefix("@"))
            for option in ("-i", "-e")
        ]
        (seen["dir"],) = {path.parent for path in files}

        assert secret not in " ".join(command)
        assert "abc123" not in " ".join(command)
        assert stat.S_IMODE(seen["dir"].stat().st_mode) == 0o700
        assert read_vars(command, "-e") == {"app_version": "abc123", "keep": False}
        assert read_vars(command, "-i")["all"]["vars"]["configmap_yaml"] == secret
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    result = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={"app_version": "abc123", "keep": False},
        private_vars={"configmap_yaml": secret},
    )

    assert result == 0
    assert "vars" not in inventory["all"]
    assert not seen["dir"].exists()


def test_configmap_copy_suppresses_sensitive_output():
    playbook_path = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    play = yaml.safe_load(playbook_path.read_text())[0]
    remote_block = next(
        task["block"]
        for task in play["tasks"]
        if task.get("name", "").startswith("Remote host tasks")
    )
    configmap_task = next(
        task
        for task in remote_block
        if task.get("name")
        == "Copy the ConfigMap to {{ remote_config_dir ~ '/configmap.yaml' }}"
    )

    assert configmap_task["no_log"] is True


@pytest.mark.parametrize(
    ("policy", "expected_option", "expected_checking"),
    [
        ("strict", "StrictHostKeyChecking=yes", "True"),
        ("accept-new", "StrictHostKeyChecking=accept-new", "True"),
        ("insecure", "StrictHostKeyChecking=no", "False"),
    ],
)
def test_ansible_uses_host_key_policy(
    tmp_path, monkeypatch, policy, expected_option, expected_checking
):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")

    def fake_run(command, env):
        inventory_data = read_vars(command, "-i")
        ssh_args = inventory_data["all"]["vars"]["ansible_ssh_common_args"]

        assert expected_option in ssh_args
        assert env["ANSIBLE_HOST_KEY_CHECKING"] == expected_checking
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    result = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
        host_key_policy=policy,
    )

    assert result == 0


def test_local_connection_omits_ssh_policy(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    monkeypatch.setenv("ANSIBLE_HOST_KEY_CHECKING", "False")

    def fake_run(command, env):
        inventory_data = read_vars(command, "-i")

        assert "ansible_ssh_common_args" not in inventory_data["all"]["vars"]
        assert "ANSIBLE_HOST_KEY_CHECKING" not in env
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    result = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {"ansible_connection": "local"}}}},
        extra_vars={},
    )

    assert result == 0


def test_ansible_config_is_pinned_to_the_bundled_file(tmp_path, monkeypatch):
    """depp runs inside a project dir, where Ansible would auto-discover
    ./ansible.cfg — a file that can load callback plugins, i.e. run arbitrary
    code from a cloned repo. The config must be pinned to depp's own."""
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")

    captured = {}

    def fake_run(command, env):
        captured["config"] = env["ANSIBLE_CONFIG"]
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    config_path = Path(captured["config"])
    assert config_path == runner._ANSIBLE_CONFIG_PATH
    # Ansible rejects a config file whose extension is not .cfg/.ini, so the
    # bundled file must actually ship with the package.
    assert config_path.is_file()
    assert config_path.suffix == ".cfg"


def test_collections_are_pinned_to_the_installed_ansible(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    monkeypatch.setenv("ANSIBLE_COLLECTIONS_PATH", str(tmp_path))
    captured = {}

    def fake_run(command, env):
        captured["path"] = env["ANSIBLE_COLLECTIONS_PATH"]
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    # Never empty: Ansible reads that as the current directory, which is the
    # project being deployed.
    assert captured["path"]
    assert (Path(captured["path"]) / "ansible_collections" / "containers").is_dir()


def test_ansible_runs_with_pipelining(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    monkeypatch.delenv("ANSIBLE_PIPELINING", raising=False)
    captured = {}

    def fake_run(command, env):
        captured["pipelining"] = env.get("ANSIBLE_PIPELINING")
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert captured["pipelining"] == "True"


@pytest.mark.parametrize(
    ("own", "expected"),
    [
        ({}, "env LC_ALL=C sudo"),
        ({"ANSIBLE_SUDO_EXE": "/opt/sudo"}, "/opt/sudo"),
        ({"ANSIBLE_BECOME_EXE": "/opt/sudo"}, None),
    ],
)
def test_sudo_answers_in_english_unless_the_operator_names_one(
    tmp_path, monkeypatch, own, expected
):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    for name in ("ANSIBLE_BECOME_EXE", "ANSIBLE_SUDO_EXE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in own.items():
        monkeypatch.setenv(name, value)
    captured = {}

    def fake_run(command, env):
        captured.update(env)
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert captured.get("ANSIBLE_SUDO_EXE") == expected
    # Never set by depp: su and doas read it as well.
    assert captured.get("ANSIBLE_BECOME_EXE") == own.get("ANSIBLE_BECOME_EXE")


def test_own_output_is_flushed_before_ansible_starts(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    events = []
    monkeypatch.setattr(sys.stdout, "flush", lambda: events.append("flush"))

    def fake_run(command, env):
        events.append("ansible")
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert events[-2:] == ["flush", "ansible"]


@pytest.mark.parametrize(
    ("verbose", "callback", "debug"),
    [(0, "depp", False), (1, None, False), (2, None, True)],
)
def test_verbosity_picks_output_and_debug_level(
    tmp_path, monkeypatch, verbose, callback, debug
):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    monkeypatch.delenv("ANSIBLE_STDOUT_CALLBACK", raising=False)
    monkeypatch.delenv("PYTHONWARNINGS", raising=False)
    captured = {}

    def fake_run(command, env):
        captured["command"] = command
        captured["callback"] = env.get("ANSIBLE_STDOUT_CALLBACK")
        captured["warnings"] = env.get("PYTHONWARNINGS")
        return 0

    monkeypatch.setattr(runner, "_run_ansible", fake_run)

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
        verbose=verbose,
    )

    assert captured["callback"] == callback
    assert ("-vvv" in captured["command"]) is debug
    # Only this one message, and -v shows it too.
    hidden = None if verbose else "ignore:DSA is deprecated"
    assert captured["warnings"] == hidden


@pytest.mark.parametrize(("ansible", "depp"), [(0, 0), (2, 1)])
def test_every_failure_of_ansible_is_status_1(tmp_path, monkeypatch, ansible, depp):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    monkeypatch.setattr(runner, "_run_ansible", lambda _command, _env: ansible)

    status = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert status == depp
