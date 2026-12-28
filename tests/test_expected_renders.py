"""Expected renders of the generated systemd unit, Apache vhost and limits.

Several apps are already deployed with depp. These snapshots pin what a
project that uses none of the newer options gets, so a template change that
would alter an existing host shows up as a reviewable diff of the expected
file rather than as a surprise on the next provision or deploy.
"""

from pathlib import Path

from tests.template_render import (
    SLICE_TEMPLATE,
    UNIT_TEMPLATE,
    UNIT_TEMPLATE_DIR,
    VHOST_TEMPLATE,
    VHOST_TEMPLATE_DIR,
    render_template,
)

EXPECTED_DIR = Path(__file__).parent / "expected"

LEGACY_VHOST_VARS = {
    "inventory_hostname": "app.example.com",
    "app_name": "example",
    "deploy_user_name": "app.example.com",
    "host_loopback_port": 8100,
    "apache_extra_conf_path": "/etc/apache2/depp/app.example.com.vhost.conf",
    "acme_certificate_authority": "https://acme.example/directory",
    "acme_contact_email": "ops@example.com",
    "acme_external_account_binding": None,
}

LEGACY_UNIT_VARS = {
    "app_name": "example",
    "host_loopback_port": 8100,
    "app_listen_port": 80,
}

DEFAULT_SLICE_VARS = {
    "deploy_user_name": "app.example.com",
    "limit_memory": "50%",
    "limit_cpu_quota": None,
    "ansible_facts": {"swaptotal_mb": 2047},
}


def test_default_limits_match_expected():
    rendered = render_template(VHOST_TEMPLATE_DIR, SLICE_TEMPLATE, DEFAULT_SLICE_VARS)
    assert rendered == (EXPECTED_DIR / "user-slice.default.conf").read_text()


def test_limits_from_the_config_reach_the_slice():
    rendered = render_template(
        VHOST_TEMPLATE_DIR,
        SLICE_TEMPLATE,
        {**DEFAULT_SLICE_VARS, "limit_memory": "2G", "limit_cpu_quota": "150%"},
    )
    assert "MemoryMax=2G\n" in rendered
    assert rendered.endswith("CPUQuota=150%\n")


def test_legacy_vhost_matches_expected():
    rendered = render_template(VHOST_TEMPLATE_DIR, VHOST_TEMPLATE, LEGACY_VHOST_VARS)
    assert rendered == (EXPECTED_DIR / "apache-vhost.legacy.conf").read_text()


def test_the_unit_opts_containers_in_to_updates():
    variables = {**LEGACY_UNIT_VARS, "auto_update_defaults": ["caddy", "db"]}
    rendered = render_template(UNIT_TEMPLATE_DIR, UNIT_TEMPLATE, variables)
    assert (
        rendered.replace(
            "    --annotation io.containers.autoupdate/caddy=registry \\\n"
            "    --annotation io.containers.autoupdate/db=registry \\\n",
            "",
        )
        == (EXPECTED_DIR / "kube-pod.legacy.service").read_text()
    )
    assert "/db=registry \\\n    %h/config/example/kube.yaml\n" in rendered


def test_legacy_unit_matches_expected():
    rendered = render_template(UNIT_TEMPLATE_DIR, UNIT_TEMPLATE, LEGACY_UNIT_VARS)
    assert rendered == (EXPECTED_DIR / "kube-pod.legacy.service").read_text()
