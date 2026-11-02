"""Walk the tasks of a bundled playbook for structural tests."""

from pathlib import Path

import yaml

import depp

PACKAGE = Path(depp.__file__).parent


def all_tasks(playbook: Path) -> list[dict]:
    """Every task in a playbook, blocks and their rescue/always included."""
    return list(_walk(yaml.safe_load(playbook.read_text(encoding="utf-8"))))


def _walk(node):
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        if any(key in node for key in ("tasks", "pre_tasks", "block")):
            for key in ("tasks", "pre_tasks", "handlers", "block", "rescue", "always"):
                yield from _walk(node.get(key, []))
        else:
            yield node
