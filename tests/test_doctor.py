"""Tests for depp doctor checks and orchestration."""

import subprocess
from argparse import Namespace
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace

import pytest

from depp import cli, doctor
from depp.ansible_common import runner
from depp.ansible_common.inventory import DeppConfig


def make_config(tmp_path):
    return DeppConfig.from_mapping(
        tmp_path / "depp" / "depp.toml",
        {
            "app": {"name": "example", "project_root": ".."},
            "host": {"fqdn": "example.com", "pod_host_port": 8100},
            "acme": {"contact_email": "ops@example.com"},
        },
    )


def test_control_node_checks_include_ssh_only_for_ssh(monkeypatch):
    looked_up = []

    def fake_which(name):
        looked_up.append(name)
        return f"/usr/bin/{name}"

    monkeypatch.setattr(doctor.shutil, "which", fake_which)
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0),
    )

    checks = doctor.control_node_checks(connection="ssh")

    assert "ssh" in looked_up
    assert all(check.ok for check in checks)
    assert any(check.name == "Bundled playbooks" for check in checks)


def test_control_node_checks_report_missing_executable(monkeypatch):
    monkeypatch.setattr(
        doctor.shutil,
        "which",
        lambda name: None if name == "rsync" else f"/usr/bin/{name}",
    )
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0),
    )

    checks = doctor.control_node_checks(connection="local")

    assert not next(check for check in checks if check.name == "rsync").ok


def test_control_node_checks_query_the_ansible_a_deploy_uses(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)

    checks = doctor.control_node_checks(connection="local")

    assert not {"ansible-playbook", "ansible-doc"} & {check.name for check in checks}
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[: len(runner.ANSIBLE_PLAYBOOK)] == runner.ANSIBLE_PLAYBOOK
    assert "--syntax-check" in command
    assert kwargs["env"]["ANSIBLE_COLLECTIONS_PATH"]


def test_control_node_checks_skip_modules_without_ansible(monkeypatch):
    def missing(_name):
        raise PackageNotFoundError

    monkeypatch.setattr(doctor, "version", missing)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls = []
    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **k: calls.append(a))

    checks = doctor.control_node_checks(connection="local")

    assert not next(check for check in checks if check.name == "Ansible package").ok
    assert not calls


def test_bundled_playbooks_check_passes_with_the_installed_ansible():
    # Real Ansible: every module the playbooks use resolves.
    check = doctor.bundled_playbooks_check()

    assert check.ok, check.detail


def test_bundled_playbooks_check_reports_the_first_error(tmp_path, monkeypatch):
    playbook = tmp_path / "broken.yml"
    playbook.write_text(
        "- hosts: all\n  tasks:\n    - containers.podman.no_such_module: {}\n"
    )
    monkeypatch.setattr(doctor, "BUNDLED_PLAYBOOKS", [playbook])

    check = doctor.bundled_playbooks_check()

    assert not check.ok
    assert "no_such_module" in check.detail


def test_bundled_playbooks_check_skips_warnings_before_the_error(monkeypatch):
    stderr = (
        "/site-packages/ansible/_ssh_agent.py:18: CryptographyDeprecationWarning: "
        "DSA is deprecated\n"
        "  from cryptography.hazmat.primitives.asymmetric.dsa import (\n"
        "[ERROR]: couldn't resolve module/action 'containers.podman.nope'.\n"
    )

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 4, "", stderr)

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)

    check = doctor.bundled_playbooks_check()

    assert check.detail.startswith("[ERROR]: couldn't resolve")


def test_bundled_playbooks_check_is_never_coloured(monkeypatch):
    # Its output lands in the summary and the run log, which stay plain even
    # when FORCE_COLOR colours the console.
    monkeypatch.setenv("FORCE_COLOR", "1")
    captured = {}

    def fake_run(command, **kwargs):
        captured.update(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)

    doctor.bundled_playbooks_check()

    assert captured["ANSIBLE_FORCE_COLOR"] == "false"


def test_bundled_playbooks_check_shows_why_ansible_crashed(monkeypatch):
    # Issue #4: Ansible 14 on Python 3.15 crashed at startup; doctor showed
    # only "Traceback (most recent call last):".
    stderr = (
        "Traceback (most recent call last):\n"
        '  File "/usr/lib/python3.15/site-packages/ansible/cli/__init__.py"\n'
        "AttributeError: module 'dataclasses' has no attribute '_is_type'\n"
    )

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", stderr)

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)

    check = doctor.bundled_playbooks_check()

    assert not check.ok
    assert check.detail.startswith("AttributeError: module 'dataclasses'")
    assert check.output.startswith("Traceback (most recent call last):")


@pytest.mark.parametrize(
    ("installed", "ok", "detail"),
    [
        ("14.7.0", True, "14.7.0 on Python 3.14.0"),
        ("13.8.0", False, "13.8.0 is not the version depp needs: reinstall depp"),
    ],
)
def test_ansible_package_check_wants_the_exact_version(
    monkeypatch, installed, ok, detail
):
    # pip only warns when another package in the environment changes it.
    monkeypatch.setattr(doctor, "version", lambda _name: installed)
    monkeypatch.setattr(doctor, "requires", lambda _name: ["ansible==14.7.0"])
    monkeypatch.setattr(doctor.platform, "python_version", lambda: "3.14.0")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0),
    )

    checks = doctor.control_node_checks(connection="local")

    package = next(check for check in checks if check.name == "Ansible package")
    assert (package.ok, package.detail) == (ok, detail)


def doctor_args(tmp_path, *, allow_dirty=False):
    return Namespace(
        config=tmp_path,
        connection="ssh",
        host_key_policy="strict",
        verbose=False,
        allow_dirty=allow_dirty,
    )


def prepare_doctor(monkeypatch, tmp_path, *, checks=None, dirty=False):
    config = make_config(tmp_path)
    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (config.source_path, config, "example.com", "example"),
    )
    monkeypatch.setattr(
        cli,
        "validate_project_inputs",
        lambda _config: (
            tmp_path / "Containerfile",
            tmp_path / "depp/kube.yaml",
            tmp_path / "depp/.env",
            SimpleNamespace(pod_name="example", http_port=8000, http_container="app"),
            None,
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: dirty)
    monkeypatch.setattr(
        cli,
        "control_node_checks",
        lambda **_kwargs: (
            checks
            if checks is not None
            else [doctor.DoctorCheck("git", True, "/usr/bin/git")]
        ),
    )
    monkeypatch.setattr(
        cli,
        "build_inventory_or_exit",
        lambda *_args: {"all": {"hosts": {"example.com": {}}}},
    )


def test_doctor_runs_target_checks_after_local_success(tmp_path, monkeypatch, capsys):
    prepare_doctor(monkeypatch, tmp_path)
    captured = {}

    def fake_run_ansible_playbook(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)

    assert cli.run_doctor(doctor_args(tmp_path)) == 0
    assert captured["playbook_path"].name == "doctor.yml"
    assert captured["host_key_policy"] == "strict"
    assert (
        "Port:          8000 (container app), 8100 on the host"
        in capsys.readouterr().out
    )


def test_doctor_stops_before_target_when_requirement_missing(tmp_path, monkeypatch):
    prepare_doctor(
        monkeypatch,
        tmp_path,
        checks=[doctor.DoctorCheck("rsync", False, "not found in PATH")],
    )
    monkeypatch.setattr(
        cli,
        "run_ansible_playbook",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("target check ran")),
    )

    assert cli.run_doctor(doctor_args(tmp_path)) == cli.EXIT_ERROR


def test_doctor_rejects_dirty_tree_unless_allowed(tmp_path, monkeypatch):
    prepare_doctor(monkeypatch, tmp_path, dirty=True)
    monkeypatch.setattr(cli, "run_ansible_playbook", lambda **_kwargs: 0)

    assert cli.run_doctor(doctor_args(tmp_path)) == cli.EXIT_ERROR
    assert cli.run_doctor(doctor_args(tmp_path, allow_dirty=True)) == 0


def test_doctor_rejects_permissive_env_file(tmp_path, monkeypatch):
    prepare_doctor(monkeypatch, tmp_path)
    env_path = tmp_path / "depp/.env"
    env_path.parent.mkdir()
    env_path.write_text("KEY=value\n")
    env_path.chmod(0o644)
    monkeypatch.setattr(
        cli,
        "validate_project_inputs",
        lambda _config: (
            tmp_path / "Containerfile",
            tmp_path / "depp/kube.yaml",
            env_path,
            SimpleNamespace(pod_name="example", http_port=8000, http_container="app"),
            "configmap",
        ),
    )
    monkeypatch.setattr(
        cli,
        "run_ansible_playbook",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("target check ran")),
    )

    assert cli.run_doctor(doctor_args(tmp_path)) == cli.EXIT_ERROR


def test_doctor_prints_the_output_of_a_failed_check(tmp_path, monkeypatch, capsys):
    prepare_doctor(
        monkeypatch,
        tmp_path,
        checks=[
            doctor.DoctorCheck(
                "Bundled playbooks",
                False,
                "AttributeError: boom",
                output="Traceback (most recent call last):\nAttributeError: boom",
            )
        ],
    )

    assert cli.run_doctor(doctor_args(tmp_path)) == cli.EXIT_ERROR
    stderr = capsys.readouterr().err
    assert "Error: Bundled playbooks:\n  Traceback (most recent call last):" in stderr
