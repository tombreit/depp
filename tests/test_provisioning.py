"""Tests for provisioning orchestration (depp provision)."""

from argparse import Namespace

import pytest
import yaml

from depp import cli
from depp.ansible_common.inventory import DeppConfig
from tests.playbook_tasks import PACKAGE

PROVISION = "ansible_provisioning/provision.yml"


def make_config(toml_path, data=None):
    merged = {
        "app": {"name": "example", "project_root": ".."},
        "host": {"fqdn": "example.com", "pod_host_port": 8100},
        "acme": {"contact_email": "ops@example.com"},
        **(data or {}),
    }
    return DeppConfig.from_mapping(toml_path, merged)


def provision_args(toml_path, **overrides):
    values = {
        "config": toml_path.parent,
        "check": True,
        "yes": True,
        "verbose": False,
        "host_key_policy": "strict",
        "connection": "ssh",
        "secrets": None,
        "ask_become_pass": False,
    }
    values.update(overrides)
    return Namespace(**values)


def prepare_provisioning(monkeypatch, tmp_path, data=None):
    toml_path = tmp_path / "depp" / "depp.toml"
    toml_path.parent.mkdir(exist_ok=True)
    config = make_config(toml_path, data)
    captured = {}

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (toml_path, config, config.host.fqdn, config.app.name),
    )
    monkeypatch.setattr(cli, "load_operator_acme", lambda _path: {})

    def fake_run_ansible_playbook(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)
    return toml_path, config, captured


def test_provisioning_invokes_playbook_with_required_arguments(
    tmp_path, monkeypatch, capsys
):
    """Regression: the call once omitted ``extra_vars`` and raised TypeError
    after the operator had already confirmed."""
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)

    result = cli.run_provisioning(provision_args(toml_path))

    assert result == 0
    assert captured["playbook_path"].name == "provision.yml"
    assert captured["extra_vars"] == {}
    assert captured["check_mode"] is True
    assert captured["ask_become_pass"] is False
    host_vars = captured["inventory"]["all"]["hosts"]["example.com"]
    assert host_vars["acme_contact_email"] == "ops@example.com"
    assert "STAGING" in capsys.readouterr().out


def test_provisioning_summary_names_the_explicit_user(tmp_path, monkeypatch, capsys):
    toml_path, _config, captured = prepare_provisioning(
        monkeypatch,
        tmp_path,
        {"host": {"fqdn": "example.com", "pod_host_port": 8100, "user": "surl"}},
    )

    assert cli.run_provisioning(provision_args(toml_path)) == 0

    out = capsys.readouterr().out
    assert "Deployment user: surl" in out
    # Provisioning connects as the operator, not as the (not yet existing)
    # deploy user: no depp key, no user@ in the connection line.
    connection_line = next(line for line in out.splitlines() if "Connection:" in line)
    assert "surl@" not in connection_line
    assert "-i" not in connection_line
    assert "ssh -o StrictHostKeyChecking=yes example.com" in connection_line
    assert "Create deployment user surl" in out
    host_vars = captured["inventory"]["all"]["hosts"]["example.com"]
    assert host_vars["deploy_user"] == "surl"


@pytest.mark.parametrize("given", [False, True])
def test_provisioning_asks_with_the_option_for_sudos_password(
    tmp_path, monkeypatch, given
):
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)
    questions = []
    monkeypatch.setattr(cli, "require_confirmation_input", lambda *, skip: None)
    monkeypatch.setattr(cli, "confirm", lambda text: questions.append(text) or True)

    args = provision_args(toml_path, check=False, yes=False, ask_become_pass=given)
    assert cli.run_provisioning(args) == 0

    assert ("-K, --ask-become-pass" in questions[0]) is not given
    assert captured["ask_become_pass"] is given


def write_snippet(tmp_path, contents):
    """vhost.snippet.conf in the config dir, next to depp.toml."""
    (tmp_path / "depp" / "vhost.snippet.conf").write_text(contents)


def test_provisioning_passes_the_text_of_vhost_snippet(tmp_path, monkeypatch, capsys):
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)
    write_snippet(tmp_path, "Protocols http/1.1\n")

    assert cli.run_provisioning(provision_args(toml_path)) == 0

    assert captured["extra_vars"] == {"vhost_snippet": "Protocols http/1.1\n"}
    assert "Put depp/vhost.snippet.conf into the vhost" in capsys.readouterr().out


def test_provisioning_without_snippet_passes_no_extra_var(tmp_path, monkeypatch):
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)

    assert cli.run_provisioning(provision_args(toml_path)) == 0

    assert captured["extra_vars"] == {}


def test_provisioning_rejects_a_snippet_link_without_a_target(
    tmp_path, monkeypatch, capsys
):
    """Taken for no snippet, it would take the lines out of the vhost."""
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)
    (tmp_path / "depp" / "vhost.snippet.conf").symlink_to("../gone.conf")

    assert cli.run_provisioning(provision_args(toml_path)) == cli.EXIT_ERROR

    assert captured == {}
    assert "vhost.snippet.conf" in capsys.readouterr().err


def test_provisioning_rejects_snippet_opening_a_vhost(tmp_path, monkeypatch, capsys):
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)
    write_snippet(tmp_path, "<VirtualHost *:443>\n</VirtualHost>\n")

    assert cli.run_provisioning(provision_args(toml_path)) == cli.EXIT_ERROR

    assert captured == {}
    assert "VirtualHost" in capsys.readouterr().err


def test_provisioning_names_a_proxypass_without_a_limit(tmp_path, monkeypatch, capsys):
    toml_path, _config, captured = prepare_provisioning(monkeypatch, tmp_path)
    write_snippet(tmp_path, "ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket\n")

    assert cli.run_provisioning(provision_args(toml_path)) == 0

    assert "vhost_snippet" in captured["extra_vars"]
    err = capsys.readouterr().err
    assert "'ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket'" in err
    assert "max=5 acquire=100" in err


def test_provisioning_names_the_limits(tmp_path, monkeypatch, capsys):
    data = {"limits": {"memory": "2G", "cpus": 1.5}}
    toml_path, _config, _captured = prepare_provisioning(monkeypatch, tmp_path, data)

    assert cli.run_provisioning(provision_args(toml_path)) == 0

    assert "Limit example.com to 2G of the host's memory and 1.5 of its CPUs" in (
        capsys.readouterr().out
    )


def test_changed_limits_apply_to_a_running_app():
    # systemd's reload alone leaves a slice in use at its old limits, until a
    # unit starts in it. On every run, as one that broke off in between finds the
    # file unchanged the next time.
    *_, template, reload, start = next(
        task["block"]
        for task in yaml.safe_load((PACKAGE / PROVISION).read_text())[0]["tasks"]
        if "user_slice_dir" in task.get("vars", {})
    )

    assert template["ansible.builtin.template"]["src"] == "user-slice.conf.j2"
    assert "notify" not in template
    assert reload["ansible.builtin.systemd_service"] == {"daemon_reload": True}
    assert start["ansible.builtin.command"]["argv"][0] == "systemd-run"
    assert "when" not in reload and "when" not in start
