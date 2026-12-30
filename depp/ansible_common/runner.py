"""Ansible playbook runner module."""

from __future__ import annotations

import copy
import os
import shlex
import signal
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


def _write_vars(path: Path, data: dict[str, Any]) -> None:
    """Write variables for Ansible, with every value in them kept verbatim.

    Ansible renders each string it is given as a Jinja template, so ``{{ … }}``
    in one would run on the control node and ``{# … #}`` would vanish. What
    depp passes is data, never a template: depp.toml, .env, ``$DEPP_ACTOR``.
    One ``!unsafe`` covers all below it. On a single string it would also drop
    the quotes, and ``"0123456"`` would become a number.
    """
    text = yaml.safe_dump(data, default_flow_style=False)
    path.write_text(f"--- !unsafe\n{text}", encoding="utf-8")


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
    # One switch colours depp's lines and Ansible's alike: Ansible reads only
    # its own ANSIBLE_FORCE_COLOR, never FORCE_COLOR (force-color.org).
    if os.environ.get("FORCE_COLOR"):
        env.setdefault("ANSIBLE_FORCE_COLOR", "1")
    return env


def _run_ansible(cmd: list[str], env: dict[str, str]) -> int:
    """Run Ansible, and end it properly when depp itself is interrupted.

    Interrupted, Ansible stops the task that runs, which takes it a moment.
    subprocess.run() would kill it before that, and leave the task running.
    """
    with subprocess.Popen(cmd, env=env) as process:
        try:
            return process.wait()
        except KeyboardInterrupt:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                process.kill()
            raise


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
        extra_vars: Extra variables to pass to the playbook; they win over
            the play's own vars
        check_mode: If True, run in check mode (dry-run without making changes)
        verbose: 0 for depp's compact output, 1 for Ansible's default
            output, 2 or more for the default output with -vvv
        private_vars: Variables stored in the private inventory instead of argv
        host_key_policy: OpenSSH host-key verification policy

    Returns:
        0 for success, 1 for any failure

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

    # Owner-only, and a directory of its own: Ansible also loads group_vars/ and
    # host_vars/ from the inventory's directory. In a shared /tmp any local user
    # could put them there, and they win over the inventory.
    with tempfile.TemporaryDirectory(prefix="depp-vars-") as vars_dir:
        inventory_file = Path(vars_dir) / "inventory.yml"
        extra_vars_file = Path(vars_dir) / "extra_vars.yml"
        _write_vars(inventory_file, inventory_data)
        _write_vars(extra_vars_file, extra_vars)

        # Build ansible-playbook command
        cmd = [
            *ANSIBLE_PLAYBOOK,
            "-i",
            str(inventory_file),
            "-e",
            f"@{extra_vars_file}",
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
        # Holds the files Ansible is copying, the ConfigMap too. In here they go
        # with the rest, also when Ansible is killed before it can clean up.
        env["ANSIBLE_LOCAL_TEMP"] = vars_dir
        # The running command's run log: Ansible's lines join depp's there.
        if (run_log := log.run_log()) is not None:
            env["ANSIBLE_LOG_PATH"] = str(run_log)
        if not verbose:
            env["ANSIBLE_CALLBACK_PLUGINS"] = str(_CALLBACK_DIR)
            env["ANSIBLE_STDOUT_CALLBACK"] = "depp"
            # ansible-core imports DSA from cryptography, which warns about it
            # since version 51. By message: Python cannot load a category from an
            # installed package this early.
            env.setdefault("PYTHONWARNINGS", "ignore:DSA is deprecated")
        # Whatever depp printed is buffered when stdout is a pipe, as in CI;
        # flush it so it stays above Ansible's output.
        sys.stdout.flush()
        # Run modules over the existing SSH session instead of copying each
        # one to a temp file first: one round-trip less per task. Safe for
        # become on Debian, whose sudoers does not set requiretty.
        env["ANSIBLE_PIPELINING"] = "True"
        # Ansible knows a missing sudo password only by sudo's English text. Set
        # in the command, as the host may ignore the language that ssh sends. Other
        # become methods read ANSIBLE_BECOME_EXE too, and this one would outrank it.
        if "ANSIBLE_BECOME_EXE" not in env:
            env.setdefault("ANSIBLE_SUDO_EXE", "env LC_ALL=C sudo")
        # Ansible's own status would mislead: 2 is a failed task there, and wrong
        # usage in depp.
        return 1 if _run_ansible(cmd, env) else 0
