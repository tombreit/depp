"""Shared SSH option handling."""

import os
from pathlib import Path

HOST_KEY_POLICIES = ("strict", "accept-new", "insecure")
DEFAULT_SSH_KEY = "~/.ssh/id_ed25519.depp"


def host_key_options(policy: str) -> list[str]:
    """Return OpenSSH arguments for a host-key verification policy."""
    if policy == "strict":
        return ["-o", "StrictHostKeyChecking=yes"]
    if policy == "accept-new":
        return ["-o", "StrictHostKeyChecking=accept-new"]
    if policy == "insecure":
        return [
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
        ]
    raise ValueError(f"Unknown SSH host-key policy: {policy}")


def depp_ssh_key() -> str:
    """The private key depp logs in with: ``$DEPP_SSH_KEY``, else the default.

    A CI job usually writes the key from a secret to a temporary file; the
    variable points depp at it without copying it into ``~/.ssh``.
    """
    return os.environ.get("DEPP_SSH_KEY") or DEFAULT_SSH_KEY


def identity_options(key: str) -> list[str]:
    """``IdentitiesOnly=yes`` when the key file exists, else nothing.

    Without it, ssh offers every ssh-agent key before the depp key and can hit
    the server's MaxAuthTries ("Too many authentication failures"). When the
    file is missing — a CI job that loads the key into ssh-agent instead —
    the agent must stay usable, so nothing is added.
    """
    if Path(key).expanduser().is_file():
        return ["-o", "IdentitiesOnly=yes"]
    return []
