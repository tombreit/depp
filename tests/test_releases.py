"""Release snapshots and retention on the host, run by real Ansible locally."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml

from depp.ansible_common import runner
from tests.playbook_tasks import PACKAGE, all_tasks

TASKS = PACKAGE / "ansible_common" / "tasks"
DEPLOY = PACKAGE / "ansible_deploy" / "deploy.yml"
ROLLBACK = PACKAGE / "ansible_deploy" / "rollback.yml"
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


@pytest.fixture
def podman(tmp_path, monkeypatch):
    """Put tests/fake_podman.py first on PATH; return a reader for its images."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "podman"
    source = (Path(__file__).parent / "fake_podman.py").read_text()
    script.write_text(f"#!{sys.executable}\n{source}")
    script.chmod(0o755)
    state = tmp_path / "images.json"
    monkeypatch.setenv("FAKE_PODMAN_STATE", str(state))
    monkeypatch.setenv("PATH", f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin")

    def images(*tags_per_image):
        if tags_per_image:
            state.write_text(
                json.dumps(
                    [
                        {"Id": f"id{n}", "RepoTags": list(tags)}
                        for n, tags in enumerate(tags_per_image)
                    ]
                )
            )
        return sorted(
            tag for i in json.loads(state.read_text()) for tag in i["RepoTags"]
        )

    return images


def host_dirs(tmp_path):
    config = tmp_path / "config" / "app"
    units = tmp_path / "systemd"
    (config / "releases").mkdir(parents=True)
    units.mkdir()
    (config / "kube.yaml").write_text("kind: Pod\n")
    (config / "configmap.yaml").write_text("data: {SECRET: s3cret}\n")
    (units / "app.service").write_text("[Unit]\n")
    return config, units


def record(tmp_path, config, units, version):
    playbook = tmp_path / "record.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "all",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "name": "Record",
                            "ansible.builtin.import_tasks": str(
                                TASKS / "record_release.yml"
                            ),
                        }
                    ],
                }
            ]
        )
    )
    return runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory=LOCALHOST,
        extra_vars={
            "app_name": "app",
            "image_name": "app",
            "remote_config_dir": str(config),
            "systemd_user_dir": str(units),
            "release_version": version,
            "release_action": "deploy",
            "release_actor": "ci run 42",
            "depp_version": "26.11.3",
        },
    )


def test_release_snapshot_history_and_retention(tmp_path, podman):
    config, units = host_dirs(tmp_path)
    releases = config / "releases"
    # Seven releases once the new one is recorded, so the two oldest go.
    for name in [
        "20260101T000001Z-zzz",
        "20260101T000002Z-aaa",
        "20260101T000003Z-aaa",
        "20260101T000004Z-bbb",
        "20260101T000005Z-ccc",
        "20260101T000006Z-ddd",
    ]:
        (releases / name).mkdir()
    podman(
        ["localhost/app:zzz"],
        ["localhost/app:aaa"],
        ["localhost/app:bbb", "localhost/app:ccc"],
        ["localhost/app:ddd"],
        ["localhost/app:eee", "localhost/app:latest"],
        ["localhost/app:fff"],  # failed its health check, never recorded
        ["docker.io/library/caddy:2"],  # not depp's to remove
    )

    assert record(tmp_path, config, units, "eee") == 0

    names = sorted(path.name for path in releases.iterdir())
    newest = releases / names[-1]
    assert names[:-1] == [
        "20260101T000003Z-aaa",
        "20260101T000004Z-bbb",
        "20260101T000005Z-ccc",
        "20260101T000006Z-ddd",
    ]
    # aaa survives: a kept release still uses it, though its first one went.
    assert podman() == [
        "docker.io/library/caddy:2",
        "localhost/app:aaa",
        "localhost/app:bbb",
        "localhost/app:ccc",
        "localhost/app:ddd",
        "localhost/app:eee",
        "localhost/app:latest",
    ]
    assert names[-1].endswith("Z-eee")
    assert sorted(path.name for path in newest.iterdir()) == [
        "app.service",
        "configmap.yaml",
        "kube.yaml",
        "release.yml",
    ]
    assert stat.S_IMODE(newest.stat().st_mode) == 0o700
    assert stat.S_IMODE((newest / "configmap.yaml").stat().st_mode) == 0o600
    meta = yaml.safe_load((newest / "release.yml").read_text())
    assert meta["version"] == "eee"
    assert meta["action"] == "deploy"
    assert meta["actor"] == "ci run 42"
    history = (config / "history.log").read_text().splitlines()
    assert len(history) == 1
    assert history[0].endswith(" deploy eee by ci run 42 (depp 26.11.3)")


def test_release_without_configmap_snapshots_none(tmp_path, podman):
    podman(["localhost/app:aaa"])
    config, units = host_dirs(tmp_path)
    (config / "configmap.yaml").unlink()

    assert record(tmp_path, config, units, "aaa") == 0

    (newest,) = (config / "releases").iterdir()
    assert not (newest / "configmap.yaml").exists()


def test_a_release_names_its_image_not_only_its_commit():
    # A rebuild of the same commit (newer base image, other build args, no
    # cache) is another image. Under the commit's tag alone it would replace
    # the running release's image before the health gate, and the rollback
    # would put the failed image back.
    play = yaml.safe_load(DEPLOY.read_text())[0]
    (tag,) = [
        task["containers.podman.podman_tag"]
        for task in all_tasks(DEPLOY)
        if "containers.podman.podman_tag" in task
    ]
    (record_task,) = [
        task
        for task in all_tasks(DEPLOY)
        if str(task.get("ansible.builtin.import_tasks")).endswith("record_release.yml")
    ]

    assert play["vars"]["release_version"] == "{{ app_version }}-{{ image_id[:12] }}"
    assert tag["target_names"] == [
        "localhost/{{ image_name }}:{{ release_version }}",
        "{{ image_latest }}",
    ]
    assert "release_version" not in record_task["vars"]
    # Nor may the build or the load on the host move the tag of a release that
    # an older depp recorded under its commit alone.
    assert play["vars"]["image_tag"] == (
        "localhost/{{ image_name }}:build-{{ app_version }}"
    )


def test_deploy_records_the_release_after_the_health_gate():
    imports = [
        task["ansible.builtin.import_tasks"].rsplit("/", 1)[-1]
        for task in all_tasks(DEPLOY)
        if "ansible.builtin.import_tasks" in task
    ]
    prune_tasks = [
        task for task in all_tasks(DEPLOY) if "containers.podman.podman_prune" in task
    ]
    prune, prune_untagged = [
        task["containers.podman.podman_prune"] for task in prune_tasks
    ]
    (build,) = [
        task["containers.podman.podman_image"]
        for task in all_tasks(DEPLOY)
        if "containers.podman.podman_image" in task
    ]

    assert imports.index("restart_and_check.yml") < imports.index("record_release.yml")
    # Prune must spare the retained release images: they are unused but
    # labelled, and the label must not change per release (build cache).
    assert prune["image_filters"] == {"dangling_only": False, "label!": "depp.app"}
    assert "--label depp.app={{ app_name }}" in build["build"]["extra_args"]
    # With --connection local, these would be the operator's own images.
    for task in prune_tasks:
        assert 'ansible_connection != "local"' in task["when"]
    # Nothing else removes a depp image that lost its tag.
    assert prune_untagged == {"image": True}


def rollback_check(
    tmp_path,
    monkeypatch,
    capfd,
    names,
    rollback_to="",
    playbook=ROLLBACK,
    check_mode=True,
):
    """Run rollback.yml in check mode: selects and reports, changes nothing."""
    home = tmp_path
    (home / ".config" / "systemd" / "user").mkdir(parents=True, exist_ok=True)
    for name in names:
        release = home / "config" / "app" / "releases" / name
        release.mkdir(parents=True, exist_ok=True)
        (release / "kube.yaml").write_text("kind: Pod\n")
        (release / "app.service").write_text("[Unit]\n")
    monkeypatch.setenv("HOME", str(home))
    inventory = {
        "all": {
            "hosts": {
                "localhost": {
                    **LOCALHOST["all"]["hosts"]["localhost"],
                    "app_name": "app",
                    "image_name": "app",
                    "host_loopback_port": 8100,
                    "health_path": "/",
                    "health_timeout": 30,
                }
            }
        }
    }
    rc = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={
            "rollback_to": rollback_to,
            "release_actor": "tester",
            "depp_version": "0",
        },
        check_mode=check_mode,
    )
    captured = capfd.readouterr()
    return rc, captured.out + captured.err


RELEASES = ["20260101T000001Z-aaa1", "20260101T000002Z-bbb2", "20260101T000003Z-ccc3"]


def test_rollback_defaults_to_the_release_before_the_current_one(
    tmp_path, monkeypatch, capfd
):
    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES)

    assert rc == 0, out
    assert "Rolling back from 20260101T000003Z-ccc3 to 20260101T000002Z-bbb2" in out
    # Task names are templated for skipped tasks too: check mode skips the
    # release recording, so a name must not need what that sets.
    assert "template" not in out.lower()
    assert "Create the release directory\n" in out
    assert "Tag the release image as latest: localhost/app:bbb2" in out


def test_rollback_to_a_version_prefix(tmp_path, monkeypatch, capfd):
    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES, "aaa")

    assert rc == 0, out
    assert "to 20260101T000001Z-aaa1" in out


def test_rollback_refuses_the_running_release(tmp_path, monkeypatch, capfd):
    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES, "ccc")

    assert rc != 0
    assert "No earlier release matches ccc" in out


def test_rollback_needs_an_earlier_release(tmp_path, monkeypatch, capfd):
    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES[-1:])

    assert rc != 0
    assert "No earlier release is recorded" in out


def test_rollback_without_a_releases_directory(tmp_path, monkeypatch, capfd):
    # An app last deployed by an older depp has no releases/ yet.
    rc, out = rollback_check(tmp_path, monkeypatch, capfd, [])

    assert rc != 0
    assert "No earlier release is recorded" in out
    assert "WARNING" not in out


def failed_deploy_check(tmp_path, capfd, names, auto_rollback=True, check_mode=True):
    """A health gate that fails, rescued by rollback_failed_release.yml.

    Check mode: the rescue selects, reports and fails, changing nothing.
    """
    config, units = host_dirs(tmp_path)
    (config / "failed-release").write_text("new1\n")  # as deploy.yml leaves it
    for name in names:
        (config / "releases" / name).mkdir()
        (config / "releases" / name / "kube.yaml").write_text("kind: Pod\n")
        (config / "releases" / name / "app.service").write_text("[Unit]\n")
    playbook = tmp_path / "failed.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "all",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "name": "Deploy",
                            "block": [
                                {
                                    "name": "Health gate",
                                    "ansible.builtin.fail": {"msg": "unhealthy"},
                                }
                            ],
                            "rescue": [
                                {
                                    "name": "Roll back",
                                    "ansible.builtin.import_tasks": str(
                                        TASKS / "rollback_failed_release.yml"
                                    ),
                                }
                            ],
                        }
                    ],
                }
            ]
        )
    )
    rc = runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory=LOCALHOST,
        extra_vars={
            "app_name": "app",
            "image_name": "app",
            "remote_config_dir": str(config),
            "systemd_user_dir": str(units),
            "app_version": "new1",
            "auto_rollback": auto_rollback,
            "release_actor": "tester",
            "depp_version": "0",
            "host_loopback_port": 8100,
            "health_path": "/",
            "health_timeout": 2,
        },
        check_mode=check_mode,
    )
    return rc, capfd.readouterr().out


def test_failed_deploy_rolls_back_to_the_newest_release(tmp_path, capfd):
    rc, out = failed_deploy_check(tmp_path, capfd, RELEASES)

    assert rc != 0
    assert "new1 failed its health check; rolled back to" in out
    assert "20260101T000003Z-ccc3, which serves again" in out


def test_no_rollback_keeps_the_failed_release(tmp_path, capfd):
    rc, out = failed_deploy_check(tmp_path, capfd, RELEASES, auto_rollback=False)

    assert rc != 0
    assert "stays in place (deploy --no-rollback)" in out
    assert "rolled back" not in out


def test_failed_first_deploy_has_nothing_to_roll_back_to(tmp_path, capfd):
    rc, out = failed_deploy_check(tmp_path, capfd, [])

    assert rc != 0
    assert "no earlier release is recorded on this host yet" in out


@pytest.mark.parametrize(
    ("rollback_to", "target"), [("", RELEASES[-1]), ("aaa", RELEASES[0])]
)
def test_rollback_after_a_kept_failed_release(
    tmp_path, monkeypatch, capfd, rollback_to, target
):
    # deploy --no-rollback leaves a release running that is not recorded, so
    # the newest recorded one is the last good release, not what runs now.
    failed_deploy_check(
        tmp_path, capfd, RELEASES, auto_rollback=False, check_mode=False
    )

    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES, rollback_to)

    assert rc == 0, out
    assert f"Rolling back from new1 to {target}" in out


@pytest.mark.parametrize(
    ("running", "rollback_to", "target"),
    [
        (RELEASES[0], "", RELEASES[2]),
        (RELEASES[2], "", RELEASES[1]),
        (RELEASES[0], "aaa", RELEASES[0]),
    ],
)
def test_rollback_after_a_rollback_that_failed(
    tmp_path, monkeypatch, capfd, running, rollback_to, target
):
    # The newest release that is not the failing one, unless it is asked for.
    (tmp_path / "config" / "app").mkdir(parents=True)
    (tmp_path / "config" / "app" / "failed-release").write_text(f"{running}\n")

    rc, out = rollback_check(tmp_path, monkeypatch, capfd, RELEASES, rollback_to)

    assert rc == 0, out
    assert f"Rolling back from {running} to {target}" in out


def test_rollbacks_after_a_kept_failed_release_go_further_back(
    tmp_path, monkeypatch, capfd, podman
):
    # The first one puts back the newest recorded release. Recorded once more,
    # it would be its own predecessor, and every further rollback would restart
    # it until the retention had dropped the good ones.
    failed_deploy_check(
        tmp_path, capfd, RELEASES, auto_rollback=False, check_mode=False
    )
    podman(["localhost/app:aaa1"], ["localhost/app:bbb2"], ["localhost/app:ccc3"])
    # Everything for real but the restart, which needs systemd and a pod.
    (tmp_path / "no-restart.yml").write_text("[]")
    playbook = tmp_path / "rollback.yml"
    playbook.write_text(
        ROLLBACK.read_text()
        .replace(
            "../ansible_common/tasks/restart_and_check.yml",
            str(tmp_path / "no-restart.yml"),
        )
        .replace("../ansible_common/tasks", str(TASKS))
    )
    config = tmp_path / "config" / "app"

    def rollback():
        return rollback_check(
            tmp_path, monkeypatch, capfd, [], playbook=playbook, check_mode=False
        )

    rc, out = rollback()

    assert rc == 0, out
    assert f"Rolling back from new1 to {RELEASES[2]}" in out
    assert sorted(path.name for path in (config / "releases").iterdir()) == RELEASES
    assert not (config / "failed-release").exists()

    rc, out = rollback()

    assert rc == 0, out
    assert f"Rolling back from {RELEASES[2]} to {RELEASES[1]}" in out
    names = sorted(path.name for path in (config / "releases").iterdir())
    assert names[:-1] == RELEASES
    assert names[-1].endswith("-bbb2")
    history = (config / "history.log").read_text().splitlines()
    assert [line.split()[1:3] for line in history[-2:]] == [
        ["rollback", "ccc3"],
        ["rollback", "bbb2"],
    ]


def test_the_pod_stops_by_the_kube_yaml_it_was_started_with(tmp_path, podman):
    # Started from the new file, `podman kube down` would look for a renamed pod's
    # new name, and the old one's database would run on beside the new database.
    podman(["localhost/app:latest"])
    config, _units = host_dirs(tmp_path)
    (config / "kube.yaml").unlink()
    playbook = tmp_path / "switch.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "all",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "name": "Switch",
                            "ansible.builtin.import_tasks": str(
                                TASKS / "switch_kube.yml"
                            ),
                        }
                    ],
                }
            ]
        )
    )

    # Nothing to stop on the first deploy.
    for name in ("first", "renamed"):
        (config / "kube.yaml.new").write_text(f"name: {name}\n")
        rc = runner.run_ansible_playbook(
            playbook_path=playbook,
            inventory=LOCALHOST,
            extra_vars={"remote_config_dir": str(config)},
        )
        assert rc == 0
        assert (config / "kube.yaml").read_text() == f"name: {name}\n"
        assert not (config / "kube.yaml.new").exists()

    downs = Path(f"{os.environ['FAKE_PODMAN_STATE']}.down").read_text()
    assert downs == "name: first\n"


@pytest.mark.parametrize(
    "path", [DEPLOY, TASKS / "restore_release.yml"], ids=lambda path: path.stem
)
def test_only_the_switch_replaces_kube_yaml_once_the_image_is_there(path):
    tasks = list(all_tasks(path))

    def position(text):
        (index,) = [i for i, task in enumerate(tasks) if text in str(task)]
        return index

    assert "/kube.yaml'," not in str([t.get("ansible.builtin.copy") for t in tasks])
    copied = next(i for i, task in enumerate(tasks) if "/kube.yaml.new" in str(task))
    # A missing image, or a full disk, must leave the running release running.
    assert copied < position("podman_tag") < position("switch_kube.yml")


def test_a_deploy_is_marked_as_failed_before_the_pod_stops():
    # An interrupted deploy leaves a release running that nobody recorded:
    # rollback would take the last good one for it, and go back one too far.
    tasks = list(all_tasks(DEPLOY))
    (mark,) = [
        i
        for i, task in enumerate(tasks)
        if task.get("ansible.builtin.copy", {}).get("dest")
        == "{{ remote_config_dir }}/failed-release"
    ]
    (switch,) = [i for i, task in enumerate(tasks) if "switch_kube.yml" in str(task)]

    assert tasks[mark]["ansible.builtin.copy"]["content"] == "{{ app_version }}\n"
    assert mark < switch


def test_a_restored_release_is_marked_until_it_serves():
    # Marked once it is in place, not before: a restore that stops half-way,
    # at a missing image for instance, leaves the running release running.
    def position(tasks, text):
        return next(i for i, task in enumerate(tasks) if text in str(task))

    restore = yaml.safe_load((TASKS / "restore_release.yml").read_text())
    assert restore[-1]["ansible.builtin.copy"] == {
        "content": "{{ restore_from | basename }}\n",
        "dest": "{{ remote_config_dir }}/failed-release",
        "mode": "0600",
    }
    rescue = yaml.safe_load((TASKS / "rollback_failed_release.yml").read_text())
    serves = position(rescue, "restart_and_check.yml")
    assert position(rescue, "restore_release.yml") < serves
    assert serves < position(rescue, "'state': 'absent'")


def test_a_new_release_replaces_the_kept_failed_one(
    tmp_path, monkeypatch, capfd, podman
):
    failed_deploy_check(
        tmp_path, capfd, RELEASES, auto_rollback=False, check_mode=False
    )
    podman(["localhost/app:ddd4", "localhost/app:latest"])
    config = tmp_path / "config" / "app"
    assert record(tmp_path, config, tmp_path / "systemd", "ddd4") == 0
    names = sorted(path.name for path in (config / "releases").iterdir())

    rc, out = rollback_check(tmp_path, monkeypatch, capfd, names)

    assert rc == 0, out
    assert f"Rolling back from {names[-1]} to {RELEASES[-1]}" in out
