"""Tests for CLI argument and project parsers."""

import sys
from pathlib import Path

import pytest

from depp import cli
from depp.ansible_common.inventory import DeppConfig
from depp.cli import parse_args, parse_kube_manifest
from depp.manifest import ManifestError

MULTI_DOC_KUBE = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: caddy-config
data:
  Caddyfile: |
    :80
---
apiVersion: v1
kind: Pod
metadata:
  name: myapp
spec:
  containers:
    - name: caddy
      image: docker.io/library/caddy:2-alpine
      volumeMounts:
        - name: caddy-config-vol
          mountPath: /etc/caddy
    - name: app
      image: localhost/myapp:latest
      envFrom:
        - configMapRef:
            name: myapp-config
      volumeMounts:
        - name: media
          mountPath: /app/media
    - name: db
      image: docker.io/pgvector/pgvector:pg17
      volumeMounts:
        - name: pgdata
          mountPath: /var/lib/postgresql/data
  volumes:
    - name: caddy-config-vol
      configMap:
        name: caddy-config
    - name: media
      persistentVolumeClaim:
        claimName: myapp-media
    - name: pgdata
      persistentVolumeClaim:
        claimName: myapp-pgdata
    - name: scratch
      emptyDir: {}
"""


@pytest.fixture
def kube_file(tmp_path):
    f = tmp_path / "kube.yaml"
    f.write_text(MULTI_DOC_KUBE)
    return f


def test_parse_kube_manifest(kube_file):
    pod_name, containers, pvcs = parse_kube_manifest(kube_file)
    assert pod_name == "myapp"
    assert containers == ["caddy", "app", "db"]
    assert pvcs == ["myapp-media", "myapp-pgdata"]


def test_parse_kube_manifest_unparsable(tmp_path):
    f = tmp_path / "kube.yaml"
    f.write_text("{unbalanced: [")
    with pytest.raises(ManifestError, match="cannot parse"):
        parse_kube_manifest(f)


def test_parse_kube_manifest_no_pod(tmp_path):
    f = tmp_path / "kube.yaml"
    f.write_text("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: only-cm\n")
    with pytest.raises(ManifestError, match="exactly one Pod"):
        parse_kube_manifest(f)


def test_project_root_relative(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    config_dir = project / "depp"
    config_dir.mkdir()
    toml_path = config_dir / "depp.toml"
    toml_path.write_text("")
    config = DeppConfig.from_mapping(
        toml_path,
        {
            "app": {"name": "example", "project_root": ".."},
            "host": {"fqdn": "example.com", "loopback_port": 8100},
            "acme": {"contact_email": "ops@example.com"},
        },
    )
    assert config.app.project_root == project.resolve()


def test_project_root_absolute(tmp_path):
    toml_path = tmp_path / "depp.toml"
    config = DeppConfig.from_mapping(
        toml_path,
        {
            "app": {"name": "example", "project_root": str(tmp_path)},
            "host": {"fqdn": "example.com", "loopback_port": 8100},
            "acme": {"contact_email": "ops@example.com"},
        },
    )
    assert config.app.project_root == tmp_path.resolve()


def test_project_root_defaults_from_layout(tmp_path):
    config = DeppConfig.from_mapping(
        tmp_path / "depp.toml",
        {
            "app": {"name": "example"},
            "host": {"fqdn": "example.com", "loopback_port": 8100},
            "acme": {"contact_email": "ops@example.com"},
        },
    )
    assert config.app.project_root == tmp_path.resolve()


def test_project_root_rejects_empty_value(tmp_path):
    with pytest.raises(ValueError, match="project_root"):
        DeppConfig.from_mapping(
            tmp_path / "depp.toml",
            {
                "app": {"name": "example", "project_root": " "},
                "host": {"fqdn": "example.com", "loopback_port": 8100},
                "acme": {"contact_email": "ops@example.com"},
            },
        )


def test_project_root_nonexistent_exits(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        DeppConfig.from_mapping(
            tmp_path / "depp.toml",
            {
                "app": {"name": "example", "project_root": "does/not/exist"},
                "host": {"fqdn": "example.com", "loopback_port": 8100},
                "acme": {"contact_email": "ops@example.com"},
            },
        )


@pytest.mark.parametrize(
    "command_args",
    [
        ["provision", "-c", "depp"],
        ["deploy", "-c", "depp"],
        ["backup", "-c", "depp"],
        ["restore", "-c", "depp", "backup"],
        ["reset", "-c", "depp"],
        ["doctor", "-c", "depp"],
        ["exec", "-c", "depp"],
    ],
)
def test_host_key_policy_defaults_to_strict(monkeypatch, command_args):
    monkeypatch.setattr(sys, "argv", ["depp", *command_args])

    args = parse_args()
    assert args.host_key_policy == "strict"
    assert args.connection == "ssh"


def test_connection_can_be_local():
    assert parse_args(["deploy", "-c", "depp", "--connection", "local"]).connection == (
        "local"
    )


def test_host_key_policy_can_accept_new_hosts(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["depp", "deploy", "-c", "depp", "--host-key-policy", "accept-new"],
    )

    assert parse_args().host_key_policy == "accept-new"


def test_host_key_policy_rejects_unknown_value(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["depp", "deploy", "-c", "depp", "--host-key-policy", "unknown"],
    )

    with pytest.raises(SystemExit, match="2"):
        parse_args()


def test_deploy_allows_explicit_dirty_source(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["depp", "deploy", "-c", "depp", "--allow-dirty"],
    )

    assert parse_args().allow_dirty is True


@pytest.mark.parametrize(
    ("command_args", "handler"),
    [
        (["provision", "-c", "depp"], cli.run_provisioning),
        (["deploy", "-c", "depp"], cli.run_deployment),
        (["backup", "-c", "depp"], cli.run_backup),
        (["restore", "-c", "depp", "backup"], cli.run_restore),
        (["reset", "-c", "depp"], cli.run_reset),
        (["doctor", "-c", "depp"], cli.run_doctor),
        (["exec", "-c", "depp"], cli.run_exec_command),
    ],
)
def test_subcommand_registers_handler(command_args, handler):
    assert parse_args(command_args).handler is handler


def test_config_dir_is_the_only_way_to_name_the_config():
    assert parse_args(["deploy"]).config is None
    assert parse_args(["deploy", "-c", "cfg"]).config == Path("cfg")


def test_restore_path_is_the_only_positional():
    args = parse_args(["restore", "backups/x"])
    assert args.config is None
    assert args.restore_path == Path("backups/x")


def test_exec_double_dash():
    args = parse_args(["exec", "--", "ls", "-la"])
    assert args.exec_command == ["ls", "-la"]


def test_exec_double_dash_with_config_and_options():
    args = parse_args(["exec", "-c", "cfg", "--host", "--", "systemctl", "--user"])
    assert args.config == Path("cfg")
    assert args.host is True
    assert args.exec_command == ["systemctl", "--user"]


def test_exec_without_double_dash_takes_the_words():
    assert parse_args(["exec", "ls"]).exec_command == ["ls"]


def test_config_dir_and_short_yes(tmp_path):
    (tmp_path / "depp.toml").write_text("")
    args = parse_args(["deploy", "-c", str(tmp_path), "-y"])

    assert args.yes is True
    assert cli.resolve_toml_path(args) == tmp_path.resolve() / "depp.toml"


def test_config_given_a_file_names_its_directory(tmp_path):
    toml = tmp_path / "depp" / "depp.toml"
    toml.parent.mkdir()
    toml.write_text("")

    with pytest.raises(cli.CommandError, match=f"-c {tmp_path / 'depp'}$") as error:
        cli.resolve_toml_path(parse_args(["deploy", "-c", str(toml)]))

    assert error.value.code == cli.EXIT_USAGE


def test_config_given_a_differently_named_toml_suggests_its_own_dir(tmp_path):
    """deploy/ may hold another instance's depp.toml: never suggest it."""
    staging = tmp_path / "deploy" / "staging.toml"
    staging.parent.mkdir()
    staging.write_text("")
    (tmp_path / "deploy" / "depp.toml").write_text("")

    with pytest.raises(cli.CommandError) as error:
        cli.resolve_toml_path(parse_args(["deploy", "-c", str(staging)]))

    assert f"{tmp_path / 'deploy' / 'staging'}/depp.toml" in str(error.value)
    assert f"-c {tmp_path / 'deploy'}" not in str(error.value)
    assert error.value.code == cli.EXIT_USAGE


def test_config_given_a_toml_that_is_gone_names_its_directory():
    """A CI job still passing -c deploy/depp.toml after the move."""
    with pytest.raises(cli.CommandError, match="-c gone$"):
        cli.resolve_toml_path(parse_args(["deploy", "-c", "gone/depp.toml"]))


@pytest.mark.parametrize(
    "argv",
    [
        ["deploy", "deploy/depp.toml"],
        ["exec", "staging/depp.toml", "--", "python", "manage.py", "migrate"],
    ],
)
def test_an_old_positional_config_is_a_usage_error(argv, capsys):
    with pytest.raises(SystemExit, match="2"):
        parse_args(argv)

    assert "named with -c CONFIG_DIR" in capsys.readouterr().err


def test_config_dir_without_a_toml(tmp_path):
    with pytest.raises(cli.CommandError, match="no depp.toml in"):
        cli.resolve_toml_path(parse_args(["deploy", "-c", str(tmp_path)]))


@pytest.mark.parametrize(("flags", "level"), [([], 0), (["-v"], 1), (["-vv"], 2)])
def test_verbose_is_a_counter(flags, level):
    assert parse_args(["deploy", *flags]).verbose == level


def test_no_rollback_is_opt_in():
    assert parse_args(["deploy"]).no_rollback is False
    assert parse_args(["deploy", "--no-rollback"]).no_rollback is True
