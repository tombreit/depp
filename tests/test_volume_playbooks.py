"""The volume playbooks must work for a container that runs as a non-root uid.

Rootless podman maps that uid to a subuid of the deploy user, so anything the
container writes with mode 0600/0700 is unreadable from outside the user
namespace. Every read, write and delete of volume contents therefore has to go
through `podman unshare`. These tests pin that down structurally; the CI
syntax check and ansible-lint cover the rest.
"""

from pathlib import Path

import pytest
import yaml

import depp
from tests.playbook_tasks import PACKAGE, all_tasks

PLAYBOOKS = Path(depp.__file__).parent / "ansible_backup"
UNSHARE_RSYNC = "podman unshare rsync"


def _tasks(playbook: str) -> list[dict]:
    play = yaml.safe_load((PLAYBOOKS / playbook).read_text())[0]
    return play["tasks"]


def _module_tasks(playbook: str, module: str) -> list[dict]:
    return [task for task in _tasks(playbook) if module in task]


@pytest.mark.parametrize("playbook", ["backup.yml", "restore.yml"])
def test_rsync_runs_inside_the_user_namespace(playbook):
    tasks = _module_tasks(playbook, "ansible.posix.synchronize")

    assert tasks, f"{playbook} has no synchronize task"
    for task in tasks:
        module = task["ansible.posix.synchronize"]
        assert module["rsync_path"] == UNSHARE_RSYNC
        # synchronize passes --archive itself; a second copy is noise.
        assert "--archive" not in module.get("rsync_opts", [])


@pytest.mark.parametrize("playbook", ["backup.yml", "restore.yml"])
def test_backup_and_restore_need_no_running_pod(playbook):
    # An app that does not start is what a restore, and the backup it takes
    # first, are for.
    assert not _module_tasks(playbook, "containers.podman.podman_pod_info")
    assert not _module_tasks(playbook, "ansible.builtin.fail")


def test_restore_sets_ownership_to_the_volume_owner():
    (task,) = _module_tasks("restore.yml", "ansible.posix.synchronize")
    opts = task["ansible.posix.synchronize"]["rsync_opts"]
    chown = [opt for opt in opts if opt.startswith("--chown=")]

    assert len(chown) == 1
    assert "item.volumes[0].UID | default(0)" in chown[0]
    assert "item.volumes[0].GID | default(0)" in chown[0]


def test_reset_lists_and_deletes_inside_the_user_namespace():
    tasks = _tasks("reset.yml")

    # The find/file modules run as the plain deploy user and cannot enter a
    # subuid-owned directory; nothing may use them any more.
    assert not _module_tasks("reset.yml", "ansible.builtin.find")
    assert not _module_tasks("reset.yml", "ansible.builtin.file")

    commands = _module_tasks("reset.yml", "ansible.builtin.command")
    assert len(commands) == 2
    for task in commands:
        argv = task["ansible.builtin.command"]["argv"]
        assert argv[:3] == ["podman", "unshare", "find"]
        assert argv[4:6] == ["-mindepth", "1"]

    listing, deletion = commands
    assert "-delete" not in listing["ansible.builtin.command"]["argv"]
    assert listing["changed_when"] is False
    assert listing.get("when") is None

    assert deletion["ansible.builtin.command"]["argv"][-1] == "-delete"
    assert deletion["changed_when"] is True
    assert deletion["when"] == "do_delete | bool"

    # The listing is what the operator sees before confirming the deletion.
    display = next(
        task
        for task in tasks
        if task.get("name") == "Display volume contents as container-internal paths"
    )
    assert "item.stdout_lines" in display["vars"]["paths"]
    assert "paths[:shown]" in display["ansible.builtin.debug"]["msg"]


def test_reset_deletes_only_while_the_pod_is_stopped():
    tasks = _tasks("reset.yml")
    names = [task.get("name") for task in tasks]
    stop = tasks[names.index("Stop the pod before deleting")]
    restart = tasks[names.index("Restart the pod and wait until the app serves")]

    assert stop["ansible.builtin.import_tasks"].endswith("stop_pod.yml")
    assert stop["when"] == restart["when"] == "do_delete | bool"
    assert restart["ansible.builtin.import_tasks"].endswith("restart_and_check.yml")
    assert (
        names.index("Stop the pod before deleting")
        < names.index("Delete all contents of each volume")
        < names.index("Restart the pod and wait until the app serves")
    )


def test_no_image_update_starts_the_pod_while_its_volumes_change():
    # podman auto-update restarts the pod after its pull, also a pod that was
    # stopped meanwhile: a database would start on half-restored files. Ending the
    # update first is not enough, as the timer may fire while the pod goes down.
    (stop,) = all_tasks(PACKAGE / "ansible_common" / "tasks" / "stop_pod.yml")

    assert stop["ansible.builtin.systemd_service"]["state"] == "stopped"
    assert stop["loop"] == [
        "{{ app_name }}.service",
        "podman-auto-update.service",
        "{{ app_name }}.service",
    ]
    for playbook in ("restore.yml", "reset.yml"):
        names = str(_tasks(playbook))
        assert "tasks/stop_pod.yml" in names
        assert "systemd_service" not in names
