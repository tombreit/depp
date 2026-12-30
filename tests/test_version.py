"""Tests for what the package metadata provides: `depp --version`, `depp docs`.

The version is derived from the git tag by setuptools-scm at build time, so it
changes with every commit and every day. These tests therefore assert its shape
and provenance, never a literal string.
"""

import os
import re
import subprocess
import sys

import pytest

from depp.cli import _read_version, parse_args


def test_read_version_comes_from_package_metadata():
    """A miswired packaging change makes `_read_version` fall back to "unknown"."""
    version = _read_version()
    assert version != "unknown"
    assert re.match(r"^\d+\.\d+", version), version


def test_version_flag_prints_and_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        parse_args(["--version"])

    assert excinfo.value.code == 0
    assert re.match(r"^depp \d+\.\d+", capsys.readouterr().out)


# Its shape, not its text: an editable install keeps the README of its last
# `pip install`.
def test_docs_prints_the_readme_in_any_locale():
    docs = subprocess.run(
        [sys.executable, "-m", "depp", "docs"],
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "latin-1"},
    )

    assert (docs.returncode, docs.stderr) == (0, "")
    assert docs.stdout.startswith("# depp\n")
    assert "\n## Quick Start\n" in docs.stdout


def test_docs_ends_quietly_when_its_reader_has_enough():
    with subprocess.Popen(
        [sys.executable, "-m", "depp", "docs"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as docs:
        docs.stdout.close()  # as `head` does

        assert docs.stderr.read() == b""
