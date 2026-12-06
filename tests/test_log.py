"""depp's own output: plain console lines, timestamped run-log lines."""

import datetime
import io
import re
import stat
import sys

from depp import log

STARTED = datetime.datetime(2026, 12, 6, 10, 15, 3, tzinfo=datetime.UTC)
# Ansible's log line, local time with milliseconds, named for depp.
DEPP_LINE = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} p=\d+ u=\S+ n=depp "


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


def test_info_reaches_console_and_run_log(capsys):
    log.start("deploy", STARTED)
    log.info("Deploying wagtail@1.2.3 to example.org...")

    assert capsys.readouterr().out == "Deploying wagtail@1.2.3 to example.org...\n"
    content = log.run_log().read_text()
    assert re.match(
        DEPP_LINE + r"INFO\| Deploying wagtail@1\.2\.3 to example\.org\.\.\.\n$",
        content,
    )


def test_level_words_come_from_the_sinks(capsys):
    log.start("deploy", STARTED)
    log.warn("the operator config is group-readable")
    log.error("give the configuration file once")

    err = capsys.readouterr().err
    assert "Warning: the operator config is group-readable\n" in err
    assert "Error: give the configuration file once\n" in err
    lines = log.run_log().read_text().splitlines()
    assert re.match(DEPP_LINE + r"WARNING\| the operator config", lines[0])
    assert re.match(DEPP_LINE + r"ERROR\| give the configuration file once$", lines[1])


def test_lines_before_start_are_console_only(capsys):
    log.warn("early")
    assert "Warning: early" in capsys.readouterr().err


def test_no_markers_or_colour_off_a_terminal(capsys):
    # capsys' stdout and stderr are not terminals.
    log.info("Deploying...")
    log.warn("careful")
    log.error("broken")
    log.summary("Deployment Summary for example.org", ["App: wagtail"], ok=True)

    captured = capsys.readouterr()
    assert "\033[" not in captured.out + captured.err
    assert "+" not in captured.out
    assert captured.out.splitlines() == [
        "Deploying...",
        "",
        "Deployment Summary for example.org",
        "  App: wagtail",
    ]


def test_summary_on_a_terminal_marks_and_colours(monkeypatch):
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.summary("Deployment successful", ["App: wagtail"], ok=True)
    assert tty.text.startswith("\n")
    assert "+ Deployment successful" in tty.text
    assert "\033[32m" in tty.text and "\033[0m" in tty.text

    # A plan or a pre-flight notice gets no marker, on a terminal too.
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.summary("Rollback Summary for example.org", ["Puts back that release"])
    assert tty.text.splitlines()[1] == "Rollback Summary for example.org"


def test_summary_reaches_the_run_log_plain():
    log.start("deploy", STARTED)
    log.summary(
        "Deployment Summary for example.org",
        ["App: wagtail @ 1.2.3", "", "URL: https://example.org"],
        ok=True,
    )

    content = log.run_log().read_text()
    assert "+" not in content and "\033[" not in content
    # One record, as Ansible writes a multi-line message: the title carries
    # the prefix, the lines follow as they are.
    lines = content.splitlines()
    assert re.match(
        DEPP_LINE + r"INFO\| Deployment Summary for example\.org$", lines[0]
    )
    assert lines[1] == "  App: wagtail @ 1.2.3"
    assert lines[2] == ""
    assert lines[3] == "  URL: https://example.org"


def test_force_color_beats_no_color_and_the_terminal(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    log.error("broken")
    assert "\033[31mError: broken\033[0m" in capsys.readouterr().err


def test_no_color_keeps_the_terminal_plain(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    tty = FakeStream()
    monkeypatch.setattr(sys, "stdout", tty)
    log.summary("Deployment successful", ["App: wagtail"], ok=True)
    # The marker is not colour, so it stays; the colour goes.
    assert "+ Deployment successful" in tty.text
    assert "\033[" not in tty.text


def test_run_log_is_owner_only():
    # Created when the command starts, so it is owner-only even when a
    # playbook writes to it first.
    log.start("deploy", STARTED)
    path = log.run_log()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    log.info("hello")
    log.finish({})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_silence_leaves_no_run_log_behind(capsys):
    # A command depp says nothing about must not leave an empty file, or the
    # journal would point at logs that hold nothing.
    log.start("deploy", STARTED)
    path = log.run_log()
    log.finish({})
    assert not path.exists()
    assert "Run log:" not in capsys.readouterr().err


def test_a_broken_run_log_only_warns(monkeypatch, capsys):
    class Full:
        def write(self, _text):
            raise OSError("disk full")

        def close(self):
            pass

    log.start("deploy", STARTED)
    path = log.run_log()
    log.info("reaches the file")
    log._file.close()
    monkeypatch.setattr(log, "_file", Full())
    log.info("still printed")
    log.warn("warned")

    captured = capsys.readouterr()
    assert "still printed" in captured.out
    assert "Warning: warned" in captured.err
    assert captured.err.count("could not write depp's journal: disk full") == 1
    # depp stops writing, but what the file holds is still named.
    log.finish({})
    assert capsys.readouterr().err == f"Run log: {path}\n"
    assert path.read_text().rstrip().endswith("| reaches the file")


def test_a_path_that_is_not_utf8_is_escaped_not_fatal(monkeypatch):
    # Python's own stderr escapes such a path; the run log must not crash.
    stderr = io.TextIOWrapper(io.BytesIO(), "utf-8", errors="backslashreplace")
    monkeypatch.setattr(sys, "stderr", stderr)
    log.start("restore", STARTED)
    log.error("Restore path not found: /tmp/caf\udce9")  # os.fsdecode(b"caf\xe9")

    assert log.run_log().read_text().rstrip().endswith("/tmp/caf\\udce9")
