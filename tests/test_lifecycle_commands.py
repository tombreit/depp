"""CLI wiring of the commands that act on a running app: rollback and friends."""

import pytest

from depp import cli
from depp.ansible_common.inventory import DeppConfig


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A loaded project and a recorder for the playbook depp would run."""
    toml_path = tmp_path / "depp" / "depp.toml"
    toml_path.parent.mkdir()
    (tmp_path / "depp" / "kube.yaml").write_text(
        "apiVersion: v1\nkind: Pod\nmetadata: {name: web}\n"
        "spec: {containers: [{name: app, image: localhost/example:latest, "
        "ports: [{name: http, containerPort: 8000}]}]}\n"
    )
    config = DeppConfig.from_mapping(
        toml_path,
        {
            "app": {"name": "example", "project_root": ".."},
            "host": {"fqdn": "example.com", "loopback_port": 8100},
            "acme": {"contact_email": "ops@example.com"},
        },
    )
    monkeypatch.setattr(
        cli, "load_project", lambda _args: (toml_path, config, "example.com", "example")
    )
    monkeypatch.setenv("DEPP_ACTOR", "tester")
    runs = []

    def fake_run_ansible_playbook(**kwargs):
        runs.append(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)
    return runs


def run(argv):
    args = cli.parse_args(argv)
    return args.handler(args)


def test_rollback_defaults_to_the_previous_release(project):
    assert run(["rollback", "--yes"]) == 0

    (playbook_run,) = project
    assert playbook_run["playbook_path"].name == "rollback.yml"
    assert playbook_run["playbook_path"].is_file()
    assert playbook_run["extra_vars"]["rollback_to"] == ""
    assert playbook_run["extra_vars"]["release_actor"] == "tester"


def test_rollback_to_a_version(project):
    assert run(["rollback", "--to", "3f2a91c", "--yes"]) == 0

    assert project[0]["extra_vars"]["rollback_to"] == "3f2a91c"


def test_rollback_asks_first(project, monkeypatch):
    monkeypatch.setattr(cli, "require_confirmation_input", lambda **_kwargs: None)
    monkeypatch.setattr(cli, "confirm", lambda _prompt: False)

    assert run(["rollback"]) == 0
    assert project == []


def test_restart_runs_the_restart_playbook(project):
    assert run(["restart", "--yes"]) == 0

    (playbook_run,) = project
    assert playbook_run["playbook_path"].name == "restart.yml"
    assert playbook_run["playbook_path"].is_file()


def test_status_names_the_pod_from_kube_yaml(project):
    assert run(["status"]) == 0

    (playbook_run,) = project
    assert playbook_run["playbook_path"].name == "status.yml"
    assert playbook_run["playbook_path"].is_file()
    assert playbook_run["extra_vars"] == {"pod_name": "web"}


def test_logs_runs_podman_logs_for_the_app_container(project, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "depp.console.exec.run_exec", lambda **kwargs: calls.append(kwargs) or 0
    )

    assert run(["logs", "-f", "-n", "20", "--since", "10m"]) == 0

    (call,) = calls
    assert call["host_only"] is True
    assert call["command"] == [
        "podman",
        "logs",
        "--tail",
        "20",
        "--since",
        "10m",
        "--follow",
        "web-app",
    ]


def test_logs_defaults_to_the_last_hundred_lines(project, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "depp.console.exec.run_exec", lambda **kwargs: calls.append(kwargs) or 0
    )

    assert run(["logs"]) == 0
    assert calls[0]["command"] == ["podman", "logs", "--tail", "100", "web-app"]
