"""The local journal: one line per command, run logs, never in the way."""

import datetime
import json
import re
import stat
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from depp import cli, log
from depp.ansible_common import runner


def run_main(monkeypatch, handler, command="deploy"):
    monkeypatch.setattr(
        cli, "parse_args", lambda: Namespace(command=command, handler=handler)
    )
    monkeypatch.setattr(sys, "argv", ["depp", command, "--yes"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    return exit_info.value.code


def journal_lines():
    path = log.state_dir() / "journal.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_each_command_appends_one_line(monkeypatch):
    def handler(args):
        args.journal = {"app": "myapp", "fqdn": "myapp.example.com"}
        args.journal_version = "3f2a91c"
        return 0

    monkeypatch.setenv("DEPP_ACTOR", "ci run 42")

    assert run_main(monkeypatch, handler) == 0
    assert run_main(monkeypatch, lambda _args: 1, command="status") == 1

    first, second = journal_lines()
    assert first["command"] == "deploy"
    assert first["argv"] == ["deploy", "--yes"]
    assert first["app"] == "myapp"
    assert first["fqdn"] == "myapp.example.com"
    assert first["version"] == "3f2a91c"
    assert first["exit"] == 0
    assert first["actor"] == "ci run 42"
    assert datetime.datetime.fromisoformat(first["time"]).tzinfo is not None
    # No playbook ran, so no run log exists to point at.
    assert first["log"] is None
    assert (second["command"], second["exit"]) == ("status", 1)


def test_journal_is_owner_only(monkeypatch):
    run_main(monkeypatch, lambda _args: 0)

    path = log.state_dir() / "journal.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_failed_command_that_exits_is_recorded(monkeypatch):
    def handler(_args):
        sys.exit(cli.EXIT_ERROR)

    assert run_main(monkeypatch, handler) == cli.EXIT_ERROR
    assert journal_lines()[0]["exit"] == cli.EXIT_ERROR


def test_helper_error_is_printed_and_recorded(monkeypatch, capsys):
    # Helpers raise CommandError; main() prints it and exits with its code.
    def handler(_args):
        raise cli.CommandError("give the configuration file once", cli.EXIT_USAGE)

    assert run_main(monkeypatch, handler) == cli.EXIT_USAGE
    assert "Error: give the configuration file once" in capsys.readouterr().err
    assert journal_lines()[0]["exit"] == cli.EXIT_USAGE


def test_a_command_names_its_run_log(monkeypatch, capsys):
    # Every run that wrote a run log ends by naming it, failed or not, on
    # stderr so that `depp exec … > file` stays clean.
    def failing(_args):
        raise cli.CommandError("boom", cli.EXIT_ERROR)

    def succeeding(_args):
        log.info("Deploying...")
        return 0

    assert run_main(monkeypatch, failing) == cli.EXIT_ERROR
    captured = capsys.readouterr()
    assert "Run log:" not in captured.out
    last = captured.err.splitlines()[-1]
    assert last.startswith("Run log: ")
    log_path = Path(last.removeprefix("Run log: "))
    assert "n=depp ERROR| boom" in log_path.read_text()
    assert journal_lines()[0]["log"] == str(log_path)

    # The same command again, in the same second: its own run log.
    assert run_main(monkeypatch, succeeding) == 0
    err = capsys.readouterr().err
    assert err.startswith("Run log: ")
    assert Path(err.removeprefix("Run log: ").strip()) != log_path

    # A command depp says nothing about writes no run log, and names none.
    assert run_main(monkeypatch, lambda _args: 0) == 0
    assert "Run log:" not in capsys.readouterr().err


@pytest.mark.parametrize("command", ["exec", "logs"])
def test_passthrough_commands_keep_no_run_log(monkeypatch, capsys, command):
    # exec and logs run no playbook: a warning or a Ctrl-C prints, but leaves
    # no one-line run log to push the deploys' logs out.
    def handler(_args):
        log.warn("a deprecated setting")
        raise KeyboardInterrupt

    assert run_main(monkeypatch, handler, command=command) == cli.EXIT_INTERRUPTED
    err = capsys.readouterr().err
    assert "Warning: a deprecated setting" in err
    assert "Run log:" not in err
    assert journal_lines()[0]["log"] is None
    assert not (log.state_dir() / "runs").exists()


def test_a_crash_is_journaled_with_its_run_log(monkeypatch, capsys):
    def crashing(_args):
        log.info("Deploying...")
        raise RuntimeError("a bug")

    monkeypatch.setattr(
        cli, "parse_args", lambda: Namespace(command="deploy", handler=crashing)
    )
    with pytest.raises(RuntimeError, match="a bug"):
        cli.main()

    (line,) = journal_lines()
    assert line["exit"] == cli.EXIT_ERROR
    assert capsys.readouterr().err == f"Run log: {line['log']}\n"


def test_no_home_directory_only_warns(monkeypatch, capsys):
    # A container uid with neither HOME nor a passwd entry: no journal, but
    # the command runs.
    monkeypatch.delenv("XDG_STATE_HOME")

    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", no_home)
    assert run_main(monkeypatch, lambda _args: 0) == 0
    assert "could not write depp's journal" in capsys.readouterr().err


def test_the_run_log_holds_depp_and_ansible_together(tmp_path):
    # One file per command tells the whole story: depp's plain, timestamped
    # lines first, then Ansible's full results, appended to the same path.
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        "---\n"
        "- hosts: all\n"
        "  gather_facts: false\n"
        "  tasks:\n"
        "    - name: Say something\n"
        "      ansible.builtin.debug:\n"
        "        msg: hello\n"
    )
    inventory = {
        "all": {
            "hosts": {
                "localhost": {
                    "ansible_connection": "local",
                    "ansible_python_interpreter": "auto_silent",
                }
            }
        }
    }
    log.start("deploy", datetime.datetime.now(datetime.UTC))
    run_log = log.run_log()
    log.info("Deploying example@1.2.3 to example.com...")
    rc = runner.run_ansible_playbook(
        playbook_path=playbook, inventory=inventory, extra_vars={}
    )
    log.finish({})

    assert rc == 0
    content = run_log.read_text()
    lines = content.splitlines()
    # depp's lines and Ansible's share one format and clock, so the file
    # reads and sorts as one log; only the name differs.
    stamp = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} p=\d+ u=\S+ "
    assert re.match(
        stamp + r"n=depp INFO\| Deploying example@1\.2\.3 to example\.com\.\.\.$",
        lines[0],
    )
    ansible = [line for line in lines if re.match(stamp + r"n=ansible ", line)]
    # Ansible's side of the same file followed: the task's line and its full
    # result.
    assert any(line.endswith("  Say something") for line in ansible)
    assert '"msg": "hello"' in content
    # The log stays plain: no colour.
    assert "\033[" not in content


def test_unwritable_journal_only_warns(monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))

    assert run_main(monkeypatch, lambda _args: 0) == 0
    assert "could not write depp's journal" in capsys.readouterr().err


def test_run_logs_are_capped(monkeypatch):
    runs = log.state_dir() / "runs"
    runs.mkdir(parents=True)
    for n in range(log.RUN_LOGS_KEPT + 5):
        (runs / f"2026-01-01T{n:06d}Z-deploy.log").write_text("")
    started = datetime.datetime(2026, 11, 3, 10, 15, 3, tzinfo=datetime.UTC)

    log.start("deploy", started)

    assert log.run_log() == runs / "2026-11-03T101503Z-deploy.log"
    remaining = sorted(runs.iterdir())
    # The earlier ones kept, and the new one.
    assert len(remaining) == log.RUN_LOGS_KEPT + 1
    assert remaining[0].name == "2026-01-01T000005Z-deploy.log"


def test_commands_started_in_the_same_second_never_share_a_run_log():
    # Two deploys from one script, or two CI jobs on one runner, start in the
    # same second: each gets its own file, never the other's lines.
    started = datetime.datetime(2026, 11, 3, 10, 15, 3, tzinfo=datetime.UTC)
    runs = log.state_dir() / "runs"
    paths = []
    for message in ("first", "second", "third"):
        log.start("deploy", started)
        paths.append(log.run_log())
        log.info(message)
        log.finish({})

    assert [path.name for path in paths] == [
        "2026-11-03T101503Z-deploy.log",
        "2026-11-03T101503Z-deploy-2.log",
        "2026-11-03T101503Z-deploy-3.log",
    ]
    assert [path.parent for path in paths] == [runs] * 3
    for path, message in zip(paths, ("first", "second", "third"), strict=True):
        assert path.read_text().splitlines()[-1].endswith(f"| {message}")


def test_playbook_runs_log_to_the_run_log(tmp_path, monkeypatch):
    playbook = tmp_path / "playbook.yml"
    playbook.write_text("---\n- hosts: all\n  tasks: []\n")
    captured = {}

    def fake_run(command, **kwargs):
        captured["log"] = kwargs["env"].get("ANSIBLE_LOG_PATH")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    log.start("deploy", datetime.datetime.now(datetime.UTC))

    runner.run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"example.com": {}}}},
        extra_vars={},
    )

    assert captured["log"] == str(log.run_log())
