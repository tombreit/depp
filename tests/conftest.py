"""Fixtures every test gets."""

import pytest

from depp import log


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path, monkeypatch):
    """No test writes depp's journal or run logs into the real home, or
    leaves a run log open for the next."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(log, "_run_log", None)
    monkeypatch.setattr(log, "_file", None)
    yield
    if log._file is not None:
        log._file.close()
