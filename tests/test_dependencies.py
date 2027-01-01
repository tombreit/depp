"""Every depp version runs with the same Python packages."""

import tomllib
from importlib.metadata import requires, version
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_pyproject_names_the_exact_version_of_every_package_depp_runs_with():
    project = tomllib.loads(PYPROJECT.read_text())["project"]
    declared = [Requirement(line) for line in project["dependencies"]]

    # Start at the packages that depp itself uses, and follow what each installed
    # package needs, without its extras.
    installed = {}
    names = ["ansible", "argcomplete", "pyyaml"]
    while names:
        name = canonicalize_name(names.pop())
        if name in installed:
            continue
        installed[name] = f"=={version(name)}"
        needed = [Requirement(line) for line in requires(name) or []]
        names += [
            package.name
            for package in needed
            if not package.marker or package.marker.evaluate({"extra": ""})
        ]

    # A difference in a version only: run pip install -e ".[dev]" again.
    assert {
        canonicalize_name(package.name): str(package.specifier) for package in declared
    } == installed
