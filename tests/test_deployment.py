"""Tests for deployment orchestration."""

import copy
import shlex
import socket
import sys
import threading
import time
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

import depp
from depp import cli
from depp.ansible_common.inventory import DeppConfig
from depp.ansible_common.runner import run_ansible_playbook
from tests.playbook_tasks import PACKAGE, all_tasks

DEPLOY_MANIFEST = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": "example"},
    "spec": {
        "containers": [
            {
                "name": "app",
                "image": "localhost/example:latest",
                "ports": [{"name": "http", "containerPort": 8000}],
                "envFrom": [{"configMapRef": {"name": "example-config"}}],
            }
        ]
    },
}


def write_project(config_dir, project_root, env_contents):
    """A project with a Containerfile, and kube.yaml and .env in its config dir."""
    config_dir.mkdir(parents=True, exist_ok=True)
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "Containerfile").write_text("FROM scratch\n")
    (config_dir / "kube.yaml").write_text(yaml.safe_dump(DEPLOY_MANIFEST))
    (config_dir / ".env").write_text(env_contents)


def make_config(toml_path, data):
    merged = {
        "host": {"fqdn": "example.com", "pod_host_port": 8100},
        "acme": {"contact_email": "ops@example.com"},
        **data,
    }
    return DeppConfig.from_mapping(toml_path, merged)


def test_deployment_routes_configmap_through_private_vars(
    tmp_path, monkeypatch, capsys
):
    project_root = tmp_path / "project"
    write_project(tmp_path, project_root, "SECRET_KEY=do-not-expose\n")

    toml_path = tmp_path / "depp.toml"
    toml_data = {
        "app": {
            "name": "example",
            "image_name": "example",
            "project_root": str(project_root),
        },
        "host": {"fqdn": "example.com", "pod_host_port": 8100},
    }
    inventory = {"all": {"hosts": {"example.com": {"health_path": "/"}}}}
    captured = {}

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(toml_path, toml_data),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("abc123", "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: False)
    monkeypatch.setattr(cli, "build_inventory_or_exit", lambda *_args: inventory)

    def fake_run_ansible_playbook(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=True,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == 0
    assert "configmap_yaml" not in captured["extra_vars"]
    assert captured["extra_vars"]["auto_rollback"] is True
    assert captured["extra_vars"]["http_port"] == 8000
    assert captured["extra_vars"]["local_kube_file"] == str(tmp_path / "kube.yaml")
    assert "do-not-expose" in captured["private_vars"]["configmap_yaml"]
    assert captured["host_key_policy"] == "strict"
    output = capsys.readouterr()
    assert "chmod 600" in output.err
    assert "Build args" not in output.out


@pytest.mark.parametrize("dirty", [False, True])
def test_deployment_passes_commit_and_image_version(tmp_path, monkeypatch, dirty):
    commit = "a" * 40
    project_root = tmp_path / "project"
    write_project(tmp_path, project_root, "SECRET_KEY=irrelevant\n")

    toml_path = tmp_path / "depp.toml"
    toml_data = {
        "app": {
            "name": "example",
            "image_name": "example",
            "project_root": str(project_root),
        },
    }
    inventory = {"all": {"hosts": {"example.com": {"health_path": "/"}}}}
    captured = {}

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(toml_path, toml_data),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: (commit, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: dirty)
    monkeypatch.setattr(cli, "build_inventory_or_exit", lambda *_args: inventory)

    def fake_run_ansible_playbook(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=True,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=dirty,
            no_rollback=False,
        )
    )

    assert result == 0
    # The commit stays a bare hash even when dirty; the version says so instead.
    assert captured["extra_vars"]["app_commit"] == commit
    if dirty:
        assert captured["extra_vars"]["app_version"].startswith(f"{commit}-dirty-")
    else:
        assert captured["extra_vars"]["app_version"] == commit


@pytest.mark.parametrize(
    ("policy", "connection", "enabled", "defaults"),
    [
        (None, "ssh", True, ["caddy"]),
        ("registry", "ssh", True, []),
        ("disabled", "ssh", False, []),
        # The timer would be the operator's own, for all their containers.
        (None, "local", False, []),
        ("registry", "local", False, []),
    ],
)
def test_deploy_lets_podman_update_suitable_containers(
    tmp_path, monkeypatch, capsys, policy, connection, enabled, defaults
):
    write_project(tmp_path, tmp_path / "project", "KEY=value\n")
    manifest = copy.deepcopy(DEPLOY_MANIFEST)
    manifest["spec"]["containers"] += [
        {"name": "caddy", "image": "docker.io/library/caddy:2-alpine"},
        {"name": "search", "image": "docker.io/getmeili/meilisearch:v1.52"},
    ]
    if policy:
        manifest["metadata"]["annotations"] = {"io.containers.autoupdate/caddy": policy}
    (tmp_path / "kube.yaml").write_text(yaml.safe_dump(manifest))
    toml_path = tmp_path / "depp.toml"
    config = make_config(
        toml_path, {"app": {"name": "example", "project_root": "project"}}
    )
    captured = {}
    monkeypatch.setattr(
        cli, "load_project", lambda _args: (toml_path, config, "example.com", "example")
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: False)
    monkeypatch.setattr(
        cli, "run_ansible_playbook", lambda **kwargs: captured.update(kwargs) or 0
    )

    result = cli.run_deployment(
        Namespace(
            config=tmp_path,
            check=True,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection=connection,
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == 0
    assert captured["extra_vars"]["auto_update"] is enabled
    assert captured["extra_vars"]["auto_update_defaults"] == defaults
    out = capsys.readouterr().out
    assert ("Updates:    caddy (nightly" in out) is enabled
    assert ("No updates: search (README" in out) is (connection != "local")


def test_the_update_timer_starts_after_the_release_serves():
    tasks = all_tasks(PACKAGE / "ansible_deploy" / "deploy.yml")
    (timer,) = [
        index
        for index, task in enumerate(tasks)
        if "timer" in task.get("ansible.builtin.systemd_service", {}).get("name", "")
    ]
    recorded = next(
        index
        for index, task in enumerate(tasks)
        if "record_release.yml" in str(task.get("ansible.builtin.import_tasks"))
    )

    assert recorded < timer
    assert tasks[timer]["when"] == "auto_update"
    assert tasks[timer]["ansible.builtin.systemd_service"] == {
        "name": "podman-auto-update.timer",
        "scope": "user",
        "enabled": True,
        "state": "started",
    }


def test_image_build_receives_version_and_commit():
    playbook = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (build,) = [
        task["containers.podman.podman_image"]
        for block in tasks
        for task in block.get("block", [])
        if "containers.podman.podman_image" in task
    ]

    extra_args = build["build"]["extra_args"]
    assert "--build-arg VERSION={{ app_version }}" in extra_args
    assert "--build-arg COMMIT={{ app_commit }}" in extra_args


@pytest.mark.parametrize(
    ("build_extra_args", "expected"),
    [
        # No [build.args]: only depp's own options.
        ("", ""),
        (
            "--build-arg SITE_URL=https://example.org",
            " --build-arg SITE_URL=https://example.org",
        ),
    ],
)
def test_image_build_appends_project_build_args(build_extra_args, expected):
    jinja2 = pytest.importorskip("jinja2")
    playbook = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (build,) = [
        task["containers.podman.podman_image"]
        for block in tasks
        for task in block.get("block", [])
        if "containers.podman.podman_image" in task
    ]
    environment = jinja2.Environment()
    environment.filters["quote"] = shlex.quote  # Ansible's filter of this name

    rendered = environment.from_string(build["build"]["extra_args"]).render(
        app_version="v1",
        app_commit="abc",
        app_name="example",
        build_ignorefile="/tmp/my dir/containerignore",
        build_extra_args=build_extra_args,
    )

    assert rendered == (
        "--pull=newer --build-arg VERSION=v1 --build-arg COMMIT=abc"
        " --label depp.app=example"
        f" --ignorefile '/tmp/my dir/containerignore'{expected}"
    )


def test_check_mode_builds_the_image_locally():
    # `depp deploy --check` must fail on a broken build, so the local build
    # (and the inspect that reads its result) ignore check mode.
    playbook = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    local = [task for block in tasks for task in block.get("block", [])]
    for module in (
        "containers.podman.podman_image",
        "containers.podman.podman_image_info",
    ):
        (task,) = [task for task in local if module in task]
        assert task["check_mode"] is False


def test_check_mode_checks_the_image_architecture():
    # Check mode builds and inspects the image, so a wrong architecture
    # stops `depp deploy --check` too.
    playbook = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (guard,) = [task for task in tasks if "ansible.builtin.assert" in task]

    assert "when" not in guard


def test_check_mode_looks_for_the_image_on_the_host():
    # The lookup only reads, and check mode has a built image to look for,
    # so `depp deploy --check` reports whether a transfer would be needed.
    playbook = PACKAGE / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (lookup,) = [task for task in tasks if task.get("register") == "host_image"]

    assert lookup["containers.podman.podman_image_info"]
    assert "ansible_check_mode" not in str(lookup.get("when", ""))


def test_check_mode_does_not_tag_the_unbuilt_image():
    # Check mode loads nothing on the host; podman_tag fails on a missing
    # source image, so `depp deploy --check` must skip the tag.
    playbook = Path(depp.__file__).parent / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (tag,) = [
        task
        for block in tasks
        for task in block.get("block", [])
        if "containers.podman.podman_tag" in task
    ]

    when = tag.get("when", [])
    conditions = [when] if isinstance(when, str) else when
    assert "not ansible_check_mode" in conditions


def test_remote_image_archive_is_kept_as_rsync_basis():
    # rsync only sends a delta when the previous archive is still at the same
    # path on the host, so the name must not change per release and no task
    # may delete it.
    playbook = PACKAGE / "ansible_deploy" / "deploy.yml"
    remote_path = yaml.safe_load(playbook.read_text())[0]["vars"][
        "remote_image_archive_path"
    ]

    assert "app_version" not in remote_path
    for task in all_tasks(playbook):
        module = task.get("ansible.builtin.file", {})
        assert module.get("path") != "{{ remote_image_archive_path }}"


def test_deploy_leaves_a_readme_that_names_depp():
    # Whoever finds ~/config/<app>/ on a host learns from this file that depp
    # wrote it, and where depp lives.
    playbook = PACKAGE / "ansible_deploy" / "deploy.yml"
    (readme,) = [
        task["ansible.builtin.copy"]
        for task in all_tasks(playbook)
        if task.get("ansible.builtin.copy", {}).get("dest")
        == "{{ remote_config_dir }}/README.depp.txt"
    ]

    assert "https://github.com/tombreit/depp" in readme["content"]
    assert "{{ app_name }}" in readme["content"]


def test_transfer_is_skipped_when_the_host_has_the_image():
    playbook = PACKAGE / "ansible_deploy" / "deploy.yml"
    tasks = yaml.safe_load(playbook.read_text())[0]["tasks"]
    (transfer,) = [
        task
        for task in tasks
        if task.get("name") == "Save, transfer and load the image"
    ]
    (decision,) = [
        task["ansible.builtin.set_fact"]["image_transfer_needed"]
        for task in tasks
        if "image_transfer_needed" in task.get("ansible.builtin.set_fact", {})
    ]
    modules = {key for task in transfer["block"] for key in task}
    (tag,) = [
        task["containers.podman.podman_tag"]
        for task in all_tasks(playbook)
        if "containers.podman.podman_tag" in task
    ]

    assert "host_image.images | length == 0" in decision
    assert "image_transfer_needed" in transfer["when"]
    assert {
        "containers.podman.podman_save",
        "ansible.posix.synchronize",
        "containers.podman.podman_load",
    } <= modules
    # Tagged by ID: a skipped transfer leaves the host without the new tag.
    assert tag["image"] == "{{ image_id }}"


def test_dirty_deployment_requires_explicit_override(tmp_path, monkeypatch, capsys):
    toml_path = tmp_path / "depp" / "depp.toml"
    toml_data = {"app": {"name": "example", "project_root": str(tmp_path)}}

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(toml_path, toml_data),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: True)

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=False,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == 1
    assert "--allow-dirty" in capsys.readouterr().err


def test_invalid_env_fails_before_allocating_archive(tmp_path, monkeypatch, capsys):
    project_root = tmp_path / "project"
    write_project(tmp_path, project_root, "INVALID LINE\n")

    toml_path = tmp_path / "depp.toml"
    toml_data = {
        "app": {"name": "example", "project_root": str(project_root)},
        "host": {"fqdn": "example.com", "pod_host_port": 8100},
    }

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(toml_path, toml_data),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: False)
    monkeypatch.setattr(
        cli,
        "build_inventory_or_exit",
        lambda *_args: {"all": {"hosts": {"example.com": {}}}},
    )
    monkeypatch.setattr(
        cli.tempfile,
        "mkdtemp",
        lambda **_kwargs: pytest.fail("archive allocated before env validation"),
    )

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=False,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == 1
    assert f"{tmp_path / '.env'}:1:" in capsys.readouterr().err


def test_missing_containerfile_is_clean_deployment_error(tmp_path, monkeypatch, capsys):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (tmp_path / "kube.yaml").write_text(yaml.safe_dump(DEPLOY_MANIFEST))
    (tmp_path / ".env").write_text("KEY=value\n")
    toml_path = tmp_path / "depp.toml"
    toml_data = {
        "app": {"name": "example", "project_root": str(project_root)},
        "host": {"fqdn": "example.com", "pod_host_port": 8100},
    }

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(toml_path, toml_data),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: False)
    monkeypatch.setattr(
        cli,
        "build_inventory_or_exit",
        lambda *_args: {"all": {"hosts": {"example.com": {}}}},
    )

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=True,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == cli.EXIT_ERROR
    assert "Containerfile not found" in capsys.readouterr().err


def test_in_project_config_dir_resolves_files_next_to_the_toml(
    tmp_path, monkeypatch, capsys
):
    """depp/depp.toml with kube.yaml and .env beside it, project_root ".."."""
    project_root = tmp_path / "project"
    write_project(project_root / "depp", project_root, "KEY=value\n")
    toml_path = project_root / "depp" / "depp.toml"
    toml_path.touch()
    captured = {}

    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: (
            toml_path,
            make_config(
                toml_path,
                {
                    "app": {"name": "example", "project_root": ".."},
                    "build": {
                        "args": {"SITE_URL": "https://example.org", "LIST": "a, b"}
                    },
                },
            ),
            "example.com",
            "example",
        ),
    )
    monkeypatch.setattr(cli, "get_git_info", lambda _root: ("a" * 40, "Test"))
    monkeypatch.setattr(cli, "check_git_dirty", lambda _root: False)
    monkeypatch.setattr(
        cli,
        "build_inventory_or_exit",
        lambda *_args: {"all": {"hosts": {"example.com": {}}}},
    )

    def fake_run_ansible_playbook(**kwargs):
        captured.update(kwargs)
        ignorefile = Path(kwargs["extra_vars"]["build_ignorefile"])
        captured["ignore"] = ignorefile.read_text().split()
        return 0

    monkeypatch.setattr(cli, "run_ansible_playbook", fake_run_ansible_playbook)

    result = cli.run_deployment(
        Namespace(
            config=toml_path.parent,
            check=True,
            yes=True,
            verbose=False,
            host_key_policy="strict",
            connection="ssh",
            allow_dirty=False,
            no_rollback=False,
        )
    )

    assert result == 0
    assert "/depp/.env" in captured["ignore"]
    assert captured["extra_vars"]["local_repo_path"] == str(project_root.resolve())
    assert captured["extra_vars"]["local_kube_file"] == str(
        (project_root / "depp" / "kube.yaml").resolve()
    )
    out = capsys.readouterr().out
    assert "Env file:   depp/.env" in out
    assert "Kube:       depp/kube.yaml" in out
    assert "Port:       8000 (container app), 8100 on the host" in out
    # One per line, aligned with the other values: a value may hold commas.
    assert "Build args: SITE_URL=https://example.org\n              LIST=a, b\n" in out


def run_health_gate(tmp_path, port):
    tasks = yaml.safe_load(
        (PACKAGE / "ansible_common" / "tasks" / "restart_and_check.yml").read_text()
    )
    playbook = tmp_path / "gate.yml"
    gate = [task for task in tasks if "ansible.builtin.systemd_service" not in task]
    playbook.write_text(
        yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": gate}])
    )
    host_vars = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
        "pod_host_port": port,
        "health_path": "/",
        "health_timeout": 4,
    }
    return run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"localhost": host_vars}}},
        extra_vars={},
    )


def test_the_health_gate_ends_at_its_timeout_when_the_app_hangs(tmp_path, capfd):
    # The app accepts the connection and never answers. Each try alone could
    # wait for uri's default of 30 s, so a gate of 30 s took up to 8 minutes.
    with socket.create_server(("127.0.0.1", 0)) as server:
        started = time.monotonic()
        result = run_health_gate(tmp_path, server.getsockname()[1])
        duration = time.monotonic() - started

    assert result != 0
    assert "Status code was -1" in capfd.readouterr().out
    assert duration < 15


@pytest.mark.parametrize(("status", "serves"), [(204, True), (308, True), (404, False)])
def test_the_health_gate_takes_an_empty_answer_or_a_redirect(tmp_path, status, serves):
    class App(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Location", "https://example.com/")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), App) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        result = run_health_gate(tmp_path, server.server_port)
        server.shutdown()

    assert (result == 0) == serves
