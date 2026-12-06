"""depp's own output: plain console lines, timestamped run-log lines."""

import re
import stat
import sys

import pytest

from depp import log


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """No colour leaks in from the environment; no sink outlives a test."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    yield
    log.stop()
    log.start(None)


class FakeStream:
    """A stand-in for a terminal: records what is written, claims isatty()."""

    def __init__(self):
        self.text = ""

    def isatty(self):
        return True

    def write(self, chunk):
        self.text += chunk

    def flush(self):
        pass


def test_info_reaches_console_and_run_log(tmp_path, capsys):
    path = tmp_path / "run.log"
    log.start(path)
    log.info("Deploying wagtail@1.2.3 to example.org...")
    log.stop()

    assert capsys.readouterr().out == "Deploying wagtail@1.2.3 to example.org...\n"
    content = path.read_text()
    assert re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z info "
        r"Deploying wagtail@1\.2\.3 to example\.org\.\.\.$",
        content,
    )


def test_level_words_come_from_the_sinks(tmp_path, capsys):
    path = tmp_path / "run.log"
    log.start(path)
    log.warn("the operator config is group-readable")
    log.error("give the configuration file once")
    log.stop()

    err = capsys.readouterr().err
    assert "Warning: the operator config is group-readable\n" in err
    assert "Error: give the configuration file once\n" in err
    lines = path.read_text().splitlines()
    assert lines[0].endswith(" warning the operator config is group-readable")
    assert lines[1].endswith(" error give the configuration file once")


def test_lines_before_start_are_console_only(capsys):
    log.warn("early")
    assert "Warning: early" in capsys.readouterr().err


def test_no_markers_or_colour_off_a_terminal(capsys):
    # capsys' stdout and stderr are not terminals.
    log.start(None)
    log.info("Deploying...")
    log.warn("careful")
    log.error("broken")
    log.summary("Deployment Summary for example.org", ["App: wagtail"], ok=True)

    captured = capsys.readouterr()
    assert "\033[" not in captured.out + captured.err
    assert "✓" not in captured.out
    assert captured.out.splitlines() == [
        "Deploying...",
        "",
        "Deployment Summary for example.org",
        "  App: wagtail",
    ]


def test_summary_on_a_terminal_marks_and_colours(monkeypatch):
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.start(None)
    log.summary("Deployment successful", ["App: wagtail"], ok=True)
    assert tty.text.startswith("\n")
    assert "✓ Deployment successful" in tty.text
    assert "\033[32m" in tty.text and "\033[0m" in tty.text

    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.summary("Deployment failed", ["Health: refused"], ok=False)
    assert "✗ Deployment failed" in tty.text
    assert "\033[31m" in tty.text

    # A plan or a pre-flight notice gets no marker, on a terminal too.
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.summary("Rollback Summary for example.org", ["Puts back that release"])
    assert "Rollback Summary for example.org" in tty.text
    assert "✓" not in tty.text and "✗" not in tty.text


def test_summary_reaches_the_run_log_plain(tmp_path):
    path = tmp_path / "run.log"
    log.start(path)
    log.summary(
        "Deployment Summary for example.org",
        ["App: wagtail @ 1.2.3", "", "URL: https://example.org"],
        ok=True,
    )
    log.stop()

    content = path.read_text()
    assert "✓" not in content and "\033[" not in content
    lines = content.splitlines()
    assert lines[0].endswith(" info Deployment Summary for example.org")
    assert lines[1] == "  App: wagtail @ 1.2.3"
    assert lines[2] == ""
    assert lines[3] == "  URL: https://example.org"


def test_force_color_beats_no_color_and_the_terminal(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    log.start(None)
    log.error("broken")
    assert "\033[31mError: broken\033[0m" in capsys.readouterr().err


def test_no_color_keeps_the_terminal_plain(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.start(None)
    log.summary("Deployment successful", ["App: wagtail"], ok=True)
    # The marker is not colour, so it stays; the colour goes.
    assert "✓ Deployment successful" in tty.text
    assert "\033[" not in tty.text


def test_run_log_is_owner_only(tmp_path):
    path = tmp_path / "run.log"
    log.start(path)
    log.info("hello")
    log.stop()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_silence_leaves_no_run_log_behind(tmp_path):
    # A command depp says nothing about must not leave an empty file, or the
    # journal would point at logs that hold nothing.
    path = tmp_path / "run.log"
    log.start(path)
    log.stop()
    assert not path.exists()


def test_a_broken_run_log_only_warns(tmp_path, capsys):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    log.start(blocker / "run.log")
    log.info("still printed")
    log.warn("warned")

    captured = capsys.readouterr()
    assert "still printed" in captured.out
    assert captured.err.count("could not write depp's run log") == 1
