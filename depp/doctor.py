"""Non-mutating control-node checks for ``depp doctor``."""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from depp.ansible_common.runner import ANSIBLE_PLAYBOOK, ansible_env

# Every playbook depp runs. A syntax check resolves each module name, so it
# proves the installed collections provide all of them without a hand-kept
# list. Shared task files live one level deeper and are checked through the
# playbooks that include them.
BUNDLED_PLAYBOOKS = sorted(Path(__file__).resolve().parent.glob("ansible_*/*.yml"))
# A floor, not an exact match: depp uses stable collection APIs, so a newer
# Ansible major should not make `depp doctor` report a hard failure.
MINIMUM_ANSIBLE_MAJOR = 14
# Lines of Ansible's output doctor shows under a failed check.
OUTPUT_TAIL_LINES = 20


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str
    # What the check's command printed, shown under a failed check.
    output: str = ""


def control_node_checks(*, connection: str) -> list[DoctorCheck]:
    """Check required executables and Ansible modules without changing state."""
    executable_names = ["git", "podman", "rsync"]
    if connection == "ssh":
        executable_names.append("ssh")

    checks = []
    ansible_installed = True
    try:
        ansible_version = version("ansible")
        ansible_major = int(ansible_version.split(".", 1)[0])
        checks.append(
            DoctorCheck(
                name="Ansible package",
                ok=ansible_major >= MINIMUM_ANSIBLE_MAJOR,
                detail=(
                    f"{ansible_version} on Python {platform.python_version()}"
                    if ansible_major >= MINIMUM_ANSIBLE_MAJOR
                    else f"{ansible_version}; needs {MINIMUM_ANSIBLE_MAJOR}.x or newer"
                ),
            )
        )
    except (PackageNotFoundError, ValueError):
        ansible_installed = False
        checks.append(DoctorCheck("Ansible package", False, "not installed"))

    for executable in executable_names:
        path = shutil.which(executable)
        checks.append(
            DoctorCheck(
                name=executable,
                ok=path is not None,
                detail=path or "not found in PATH",
            )
        )

    if ansible_installed:
        checks.append(bundled_playbooks_check())
    return checks


def bundled_playbooks_check() -> DoctorCheck:
    """Syntax-check all bundled playbooks in one Ansible run."""
    result = subprocess.run(
        [*ANSIBLE_PLAYBOOK, "-i", "localhost,", "--syntax-check", *BUNDLED_PLAYBOOKS],
        # Captured, and shown in the summary and the run log: never coloured.
        env={**ansible_env(), "ANSIBLE_FORCE_COLOR": "false"},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return DoctorCheck("Bundled playbooks", True, "all modules available")
    # Python warnings (a deprecation in a dependency) can come first on stderr;
    # the line worth showing is Ansible's own error. When Ansible crashes
    # instead (a Python it does not support), there is no such line and the
    # traceback ends with the exception.
    lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
    lines = lines or ["syntax check failed"]
    errors = [line for line in lines if "ERROR" in line]
    return DoctorCheck(
        "Bundled playbooks",
        False,
        errors[0] if errors else lines[-1].strip(),
        output="\n".join(lines[-OUTPUT_TAIL_LINES:]),
    )
