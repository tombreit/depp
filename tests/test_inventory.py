"""Tests for the inventory builders (depp/ansible_common/inventory.py)."""

import shlex
from pathlib import Path

import pytest

from depp.ansible_common.inventory import (
    CADDY_HOST_PORT_DEPRECATION,
    DEFAULT_ACME_CERTIFICATE_AUTHORITY,
    DeppConfig,
    build_backup_inventory,
    build_extra_args,
    build_inventory,
    build_provisioning_inventory,
    build_restore_inventory,
    parse_acme_config,
    parse_build_args,
    parse_deploy_config,
    parse_limits_config,
    parse_listen_port,
    parse_loopback_port,
    parse_server_aliases,
)

TOML = {
    "host": {"fqdn": "app.example.com", "loopback_port": 8300},
    "app": {"name": "myapp", "project_root": ".."},
    "acme": {"contact_email": "ops@example.com"},
}
SOURCE_PATH = Path(__file__).parent / "depp.toml"


def config(data=TOML):
    return DeppConfig.from_mapping(SOURCE_PATH, data)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty home without DEPP_SSH_KEY, so the default key does not exist."""
    monkeypatch.delenv("DEPP_SSH_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_build_inventory_host_vars(home):
    inv = build_inventory(config())
    host_vars = inv["all"]["hosts"]["app.example.com"]
    assert host_vars["ansible_user"] == "app.example.com"
    assert host_vars["ansible_ssh_private_key_file"] == "~/.ssh/id_ed25519.depp"
    # The key file does not exist here, so ssh-agent keys stay usable.
    assert "ansible_ssh_extra_args" not in host_vars
    assert host_vars["app_name"] == "myapp"
    assert host_vars["image_name"] == "myapp"  # falls back to name
    assert host_vars["host_loopback_port"] == 8300
    assert host_vars["app_listen_port"] == 80
    assert host_vars["health_path"] == "/"
    assert host_vars["health_timeout"] == 30
    assert "caddy_host_port" not in host_vars


def test_build_inventory_image_name_and_containerfile():
    toml = {
        **TOML,
        "app": {
            **TOML["app"],
            "image_name": "img",
            "containerfile": "Dockerfile",
        },
    }
    host_vars = build_inventory(config(toml))["all"]["hosts"]["app.example.com"]
    assert host_vars["image_name"] == "img"
    assert host_vars["containerfile"] == "Dockerfile"


def test_build_inventory_local_connection_omits_ssh_identity():
    host_vars = build_inventory(config(), "local")["all"]["hosts"]["app.example.com"]

    assert host_vars["ansible_connection"] == "local"
    assert "ansible_user" not in host_vars
    assert "ansible_ssh_private_key_file" not in host_vars


def test_build_inventory_missing_fqdn():
    with pytest.raises(ValueError, match="fqdn"):
        config({**TOML, "host": {"loopback_port": 8300}})


def test_build_inventory_missing_name():
    with pytest.raises(ValueError, match="name"):
        config({**TOML, "app": {}})


def test_build_inventory_missing_port():
    with pytest.raises(ValueError, match="loopback_port"):
        config({**TOML, "host": {"fqdn": "app.example.com"}})


@pytest.mark.parametrize("bad_port", ["8300", 0, -1, 65536, True, 3.14])
def test_parse_loopback_port_rejects_non_port_values(bad_port):
    with pytest.raises(ValueError, match="loopback_port"):
        parse_loopback_port({"loopback_port": bad_port})


def test_caddy_host_port_alias_is_accepted_with_deprecation():
    """A depp.toml written for 0.0.1 keeps working and says what to rename."""
    cfg = config({**TOML, "host": {"fqdn": "app.example.com", "caddy_host_port": 8300}})
    assert cfg.host.loopback_port == 8300
    assert cfg.deprecations == (CADDY_HOST_PORT_DEPRECATION,)
    assert config().deprecations == ()


def test_loopback_port_and_alias_together_is_an_error():
    with pytest.raises(ValueError, match="both"):
        parse_loopback_port({"loopback_port": 8300, "caddy_host_port": 8300})


def test_listen_port_defaults_to_80():
    assert parse_listen_port({}) == 80
    cfg = config({**TOML, "app": {**TOML["app"], "listen_port": 8080}})
    assert cfg.app.listen_port == 8080
    host_vars = build_inventory(cfg)["all"]["hosts"]["app.example.com"]
    assert host_vars["app_listen_port"] == 8080


@pytest.mark.parametrize("bad_port", ["80", 0, 65536, True, None])
def test_listen_port_rejects_non_port_values(bad_port):
    with pytest.raises(ValueError, match="listen_port"):
        parse_listen_port({"listen_port": bad_port})


def test_parse_deploy_config_defaults():
    assert parse_deploy_config({}) == {"health_path": "/", "health_timeout": 30}


@pytest.mark.parametrize("bad_path", ["healthz", 42, None])
def test_parse_deploy_config_rejects_bad_health_path(bad_path):
    with pytest.raises(ValueError, match="health_path"):
        parse_deploy_config({"health_path": bad_path})


@pytest.mark.parametrize("bad_timeout", [0, -5, "30", 1.5])
def test_parse_deploy_config_rejects_bad_health_timeout(bad_timeout):
    with pytest.raises(ValueError, match="health_timeout"):
        parse_deploy_config({"health_timeout": bad_timeout})


def test_an_app_gets_half_of_the_memory_and_no_cpu_cap_by_default():
    host_vars = build_provisioning_inventory(config())["all"]["hosts"][
        "app.example.com"
    ]
    assert host_vars["limit_memory"] == "50%"
    assert host_vars["limit_cpu_quota"] is None


@pytest.mark.parametrize("memory", ["1%", "100%", "512M", "2G"])
def test_parse_limits_config_accepts_a_share_or_an_amount(memory):
    assert parse_limits_config({"memory": memory}).memory == memory


@pytest.mark.parametrize(
    "memory", ["0%", "101%", "2", 2, "512m", "2GB", "2G\n", "9" * 20 + "G", None]
)
def test_parse_limits_config_rejects_bad_memory(memory):
    with pytest.raises(ValueError, match=r"'memory' in \[limits\]"):
        parse_limits_config({"memory": memory})


@pytest.mark.parametrize("cpus, quota", [(1.5, "150%"), (2, "200%"), (0.25, "25%")])
def test_parse_limits_config_turns_cpus_into_a_quota(cpus, quota):
    assert parse_limits_config({"cpus": cpus}).cpu_quota == quota


@pytest.mark.parametrize(
    "cpus", [0, -1, "2", True, float("nan"), float("inf"), 10**400]
)
def test_parse_limits_config_rejects_bad_cpus(cpus):
    with pytest.raises(ValueError, match=r"'cpus' in \[limits\]"):
        parse_limits_config({"cpus": cpus})


def test_build_provisioning_inventory_defaults_to_staging_ca():
    host_vars = build_provisioning_inventory(config())["all"]["hosts"][
        "app.example.com"
    ]
    assert host_vars["acme_certificate_authority"] == DEFAULT_ACME_CERTIFICATE_AUTHORITY
    assert host_vars["acme_contact_email"] == "ops@example.com"
    assert host_vars["host_loopback_port"] == 8300
    assert host_vars["app_name"] == "myapp"


def test_build_provisioning_inventory_supports_local_connection():
    host_vars = build_provisioning_inventory(config(), "local")["all"]["hosts"][
        "app.example.com"
    ]

    assert host_vars["ansible_connection"] == "local"


def test_build_provisioning_inventory_requires_contact_email():
    with pytest.raises(ValueError, match="contact_email"):
        config({**TOML, "acme": {}})


@pytest.mark.parametrize(
    "field",
    ["certificate_authority", "external_account_binding"],
)
@pytest.mark.parametrize(
    "payload", ["a\nMDContactEmail evil@example.com", "a\tb", "a\rb"]
)
def test_parse_acme_config_rejects_control_characters(field, payload):
    """Both values are templated into the root-owned Apache vhost.

    urlparse() strips ASCII newlines before validating, so a URL carrying one
    used to pass the shape check and still reach the config file intact.
    """
    acme = {"contact_email": "ops@example.com"}
    acme[field] = (
        f"https://acme.example/directory{payload}"
        if field == "certificate_authority"
        else f"kid hmac{payload}"
    )
    with pytest.raises(ValueError, match="control characters"):
        parse_acme_config(acme)


def test_parse_acme_config_accepts_plain_values():
    parsed = parse_acme_config(
        {
            "contact_email": "ops@example.com",
            "certificate_authority": "https://acme.example/directory",
            "external_account_binding": "kid hmac",
        }
    )
    assert parsed["acme_certificate_authority"] == "https://acme.example/directory"
    assert parsed["acme_external_account_binding"] == "kid hmac"


def test_parse_server_aliases_defaults_to_empty():
    assert parse_server_aliases({}) == []


def test_parse_server_aliases_strips_whitespace():
    assert parse_server_aliases({"server_aliases": [" www.example.com "]}) == [
        "www.example.com"
    ]


@pytest.mark.parametrize("bad", ["www.example.com", 42, {"a": 1}])
def test_parse_server_aliases_rejects_non_list(bad):
    with pytest.raises(ValueError, match="server_aliases"):
        parse_server_aliases({"server_aliases": bad})


@pytest.mark.parametrize("bad_entry", ["", "   ", 42, None])
def test_parse_server_aliases_rejects_bad_entries(bad_entry):
    with pytest.raises(ValueError, match="server_aliases"):
        parse_server_aliases({"server_aliases": [bad_entry]})


def test_build_provisioning_inventory_without_aliases():
    host_vars = build_provisioning_inventory(config())["all"]["hosts"][
        "app.example.com"
    ]
    assert host_vars["server_aliases"] == []


def test_build_provisioning_inventory_with_aliases():
    toml = {
        **TOML,
        "host": {**TOML["host"], "server_aliases": ["public.example.org"]},
    }
    host_vars = build_provisioning_inventory(config(toml))["all"]["hosts"][
        "app.example.com"
    ]
    assert host_vars["server_aliases"] == ["public.example.org"]


def test_build_backup_inventory():
    inv = build_backup_inventory(config(), "/backups/x", ["vol-a", "vol-b"], "mypod")
    host_vars = inv["all"]["hosts"]["app.example.com"]
    assert host_vars["backup_dirs"] == ["vol-a", "vol-b"]
    assert host_vars["backup_local_dest"] == "/backups/x"
    assert host_vars["app_name"] == "myapp"
    assert host_vars["pod_name"] == "mypod"


def test_build_backup_inventory_pod_name_falls_back_to_app_name():
    inv = build_backup_inventory(config(), "/backups/x", ["vol-a"], "")
    host_vars = inv["all"]["hosts"]["app.example.com"]
    assert host_vars["pod_name"] == "myapp"


def test_build_restore_inventory():
    inv = build_restore_inventory(config(), "/backups/x", ["vol-a"], "mypod")
    host_vars = inv["all"]["hosts"]["app.example.com"]
    assert host_vars["backup_dirs"] == ["vol-a"]
    assert host_vars["restore_path"] == "/backups/x"
    assert host_vars["pod_name"] == "mypod"


@pytest.mark.parametrize("builder", [build_backup_inventory, build_restore_inventory])
def test_data_inventory_supports_local_connection(builder):
    inv = builder(config(), "/backups/x", ["vol-a"], "mypod", "local")
    host_vars = inv["all"]["hosts"]["app.example.com"]

    assert host_vars["ansible_connection"] == "local"
    assert "ansible_user" not in host_vars
    assert "ansible_ssh_private_key_file" not in host_vars


def test_inventories_use_the_explicit_deploy_user():
    cfg = config({**TOML, "host": {**TOML["host"], "user": "surl"}})

    deploy_vars = build_inventory(cfg)["all"]["hosts"]["app.example.com"]
    assert deploy_vars["ansible_user"] == "surl"

    provision_vars = build_provisioning_inventory(cfg)["all"]["hosts"][
        "app.example.com"
    ]
    assert provision_vars["deploy_user"] == "surl"
    assert "ansible_user" not in provision_vars

    backup_vars = build_backup_inventory(cfg, "/tmp/b", ["vol"], "pod")["all"]["hosts"][
        "app.example.com"
    ]
    assert backup_vars["ansible_user"] == "surl"


def test_provisioning_inventory_defaults_deploy_user_to_fqdn():
    host_vars = build_provisioning_inventory(config())["all"]["hosts"][
        "app.example.com"
    ]
    assert host_vars["deploy_user"] == "app.example.com"


def test_without_build_section_no_build_args():
    assert config().build.args == ()
    host_vars = build_inventory(config())["all"]["hosts"]["app.example.com"]
    assert host_vars["build_extra_args"] == ""


def test_build_args_reach_the_inventory_in_order():
    cfg = config(
        {
            **TOML,
            "build": {"args": {"SITE_URL": "https://example.org", "IP_RANGES": "10.1"}},
        }
    )
    assert cfg.build.args == (
        ("SITE_URL", "https://example.org"),
        ("IP_RANGES", "10.1"),
    )
    host_vars = build_inventory(cfg)["all"]["hosts"]["app.example.com"]
    assert host_vars["build_extra_args"] == (
        "--build-arg SITE_URL=https://example.org --build-arg IP_RANGES=10.1"
    )


def test_build_extra_args_survive_shlex_split():
    # containers.podman.podman_image splits extra_args with shlex.split.
    args = (("TITLE", 'Lab\'s "data" site'), ("EMPTY", ""), ("LIST", "a, b"))
    assert shlex.split(build_extra_args(args)) == [
        "--build-arg",
        'TITLE=Lab\'s "data" site',
        "--build-arg",
        "EMPTY=",
        "--build-arg",
        "LIST=a, b",
    ]


@pytest.mark.parametrize("bad_name", ["1ST", "SITE-URL", "SITE URL", ""])
def test_build_args_reject_bad_names(bad_name):
    with pytest.raises(ValueError, match="must match"):
        parse_build_args({"args": {bad_name: "x"}})


@pytest.mark.parametrize("reserved", ["VERSION", "COMMIT", "DEPP_FQDN", "DEPP_"])
def test_build_args_reject_names_depp_sets(reserved):
    with pytest.raises(ValueError, match="reserved"):
        parse_build_args({"args": {reserved: "x"}})


@pytest.mark.parametrize("bad_value", [8000, True, ["a"], "line\nbreak"])
def test_build_args_reject_non_string_values(bad_value):
    with pytest.raises(ValueError, match="must be a string"):
        parse_build_args({"args": {"NAME": bad_value}})


def test_build_args_must_be_a_table():
    with pytest.raises(ValueError, match=r"\[build\] args must be a table"):
        parse_build_args({"args": ["NAME=value"]})


def test_build_section_rejects_unknown_keys():
    with pytest.raises(ValueError, match=r"unknown key\(s\) in \[build\]: env"):
        config({**TOML, "build": {"env": {"NAME": "value"}}})


def test_existing_key_is_the_only_identity_offered(home):
    key = home / ".ssh" / "id_ed25519.depp"
    key.parent.mkdir()
    key.write_text("")

    host_vars = build_inventory(config())["all"]["hosts"]["app.example.com"]

    assert host_vars["ansible_ssh_extra_args"] == "-o IdentitiesOnly=yes"


def test_depp_ssh_key_points_at_another_key(home, monkeypatch):
    key = home / "ci-key"
    key.write_text("")
    monkeypatch.setenv("DEPP_SSH_KEY", str(key))

    host_vars = build_inventory(config())["all"]["hosts"]["app.example.com"]
    provisioning = build_provisioning_inventory(config())["all"]["hosts"]

    assert host_vars["ansible_ssh_private_key_file"] == str(key)
    assert host_vars["ansible_ssh_extra_args"] == "-o IdentitiesOnly=yes"
    assert provisioning["app.example.com"]["depp_ssh_key_file"] == str(key)


def test_restore_inventory_carries_the_health_gate_settings():
    host_vars = build_restore_inventory(config(), "/tmp/backup", ["vol"], "pod")["all"][
        "hosts"
    ]["app.example.com"]

    assert host_vars["host_loopback_port"] == 8300
    assert host_vars["health_path"] == "/"
    assert host_vars["health_timeout"] == 30
