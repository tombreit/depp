"""Ansible playbook runner module."""

from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

import yaml

from depp import log
from depp.ansible_common.ssh import host_key_options

# Through depp's own interpreter, so this is always the Ansible installed with
# depp, never another one on PATH. -P keeps the current directory off sys.path:
# depp runs inside project directories, and `python -m` would otherwise import
# an ansible.py or yaml.py from a cloned repo.
_ANSIBLE = [sys.executable, "-P", "-m", "ansible"]
ANSIBLE_PLAYBOOK = [*_ANSIBLE, "playbook"]
ANSIBLE_DOC = [*_ANSIBLE, "doc"]
_ANSIBLE_CONFIG_PATH = Path(__file__).resolve().parent / "ansible.cfg"
# depp's compact stdout callback (one line per task), see depp/ansible_callback.
_CALLBACK_DIR = Path(__file__).resolve().parent.parent / "ansible_callback"


# The file Ansible logs the running depp command to, if any; set once by the
# CLI through log_runs_to() (see depp/journal.py).
_run_log: Path | None = None


def log_runs_to(path: Path | None) -> None:
    """Have every following playbook run append its full log to ``path``."""
    global _run_log
    _run_log = path


class Unsafe(str):
    """A string Ansible passes on verbatim instead of rendering it.

    Ansible renders every string in an inventory file as a Jinja template, so
    ``{{ … }}`` in a value would run on the control node and ``{# … #}`` would
    vanish. Values that come from the project, such as .env contents or build
    args, are data: the inventory tags them ``!unsafe``.
    """


class _InventoryDumper(yaml.SafeDumper):
    pass


_InventoryDumper.add_representer(
    Unsafe, lambda dumper, value: dumper.represent_scalar("!unsafe", str(value))
)


def ansible_env() -> dict[str, str]:
    """Return the environment for every Ansible command depp starts."""
    env = os.environ.copy()
    # depp runs from inside the target project directory, and Ansible would
    # otherwise auto-discover an ansible.cfg sitting there. That file can
    # set library/roles_path/callback plugins, i.e. run arbitrary code from
    # a cloned repo. Pin the config to our own bundled file instead.
    env["ANSIBLE_CONFIG"] = str(_ANSIBLE_CONFIG_PATH)
    # Only the collections installed with depp, not ~/.ansible/collections,
    # which Ansible searches first. This must be an environment variable, which
    # also overrides one set in the shell, and must never be empty: Ansible
    # reads an empty value as the current directory, the project being deployed.
    env["ANSIBLE_COLLECTIONS_PATH"] = str(distribution("ansible").locate_file(""))
    return env


def run_ansible_playbook(
    playbook_path: Path,
    inventory: dict[str, Any],
    extra_vars: dict[str, Any],
    check_mode: bool = False,
    verbose: int = 0,
    ask_become_pass: bool = False,
    private_vars: dict[str, Any] | None = None,
    host_key_policy: str = "strict",
) -> int:
    """Run an Ansible playbook with the given inventory and extra variables.

    Args:
        playbook_path: Path to the Ansible playbook YAML file
        inventory: Ansible inventory dictionary (converted to YAML format)
        extra_vars: Extra variables to pass to the playbook
        check_mode: If True, run in check mode (dry-run without making changes)
        verbose: 0 for depp's compact output, 1 for Ansible's default
            output, 2 or more for the default output with -vvv
        private_vars: Variables stored in the private inventory instead of argv
        host_key_policy: OpenSSH host-key verification policy

    Returns:
        Exit code from ansible-playbook (0 for success, non-zero for failure)

    Raises:
        FileNotFoundError: If the playbook file does not exist
    """
    if not playbook_path.exists():
        log.error(f"Could not find playbook at {playbook_path}")
        return 1

    inventory_data = copy.deepcopy(inventory)
    all_vars = inventory_data.setdefault("all", {}).setdefault("vars", {})
    hosts = list(inventory_data["all"].get("hosts", {}).values())
    local_connection = bool(hosts) and all(
        host.get("ansible_connection") == "local" for host in hosts
    )
    if not local_connection:
        all_vars["ansible_ssh_common_args"] = shlex.join(
            host_key_options(host_key_policy)
        )
    if private_vars:
        all_vars.update(private_vars)

    # Create temporary inventory file using YAML. NamedTemporaryFile creates it
    # owner-only, so sensitive variables do not need a second temporary file.
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".yml", prefix="podman_deploy_inv_", delete=False
    ) as tmp:
        yaml.dump(
            inventory_data, tmp, Dumper=_InventoryDumper, default_flow_style=False
        )
        tmp_path = tmp.name

    try:
        # Build ansible-playbook command
        cmd = [
            *ANSIBLE_PLAYBOOK,
            "-i",
            tmp_path,
            "-e",
            json.dumps(extra_vars),
        ]

        if verbose >= 2:
            cmd.append("-vvv")

        if check_mode:
            cmd.append("--check")

        if ask_become_pass:
            cmd.append("--ask-become-pass")

        cmd.append(str(playbook_path))

        # Run ansible-playbook
        env = ansible_env()
        if local_connection:
            env.pop("ANSIBLE_HOST_KEY_CHECKING", None)
        else:
            env["ANSIBLE_HOST_KEY_CHECKING"] = (
                "False" if host_key_policy == "insecure" else "True"
            )
        env["ANSIBLE_NOCOWS"] = "1"
        if _run_log is not None:
            env["ANSIBLE_LOG_PATH"] = str(_run_log)
        if not verbose:
            env["ANSIBLE_CALLBACK_PLUGINS"] = str(_CALLBACK_DIR)
            env["ANSIBLE_STDOUT_CALLBACK"] = "depp"
        # depp's own lines (the summary) are buffered when stdout is a pipe,
        # as in CI; flush them so they stay above Ansible's output.
        sys.stdout.flush()
        # Run modules over the existing SSH session instead of copying each
        # one to a temp file first: one round-trip less per task. Safe for
        # become on Debian, whose sudoers does not set requiretty.
        env["ANSIBLE_PIPELINING"] = "True"
        result = subprocess.run(cmd, env=env, check=False)
        return result.returncode
    finally:
        # Clean up temporary inventory file
        Path(tmp_path).unlink(missing_ok=True)
