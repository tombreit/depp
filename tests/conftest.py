"""Fixtures every test gets."""

import pytest

from depp.ansible_common import runner


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path, monkeypatch):
    """No test writes depp's journal or run logs into the real home."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runner, "_run_log", None)
