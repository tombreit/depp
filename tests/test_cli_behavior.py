"""Tests for top-level CLI behavior and exit codes."""

import io
import re
import sys
from argparse import Namespace

import pytest

from depp import cli


class FakeStdin:
    def __init__(self, *, interactive: bool, answer: str = ""):
        self.interactive = interactive
        self.answer = answer

    def isatty(self):
        return self.interactive

    def readline(self):
        return self.answer


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("y\n", True), ("Y\n", True), ("n\n", False), ("\n", False)],
)
def test_confirm_accepts_only_explicit_yes(monkeypatch, answer, expected):
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin(interactive=True, answer=answer))

    assert cli.confirm("Continue?") is expected


def test_confirm_rejects_noninteractive_input(monkeypatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin(interactive=False))

    # Not only "rerun with --yes": an AI agent would do just that.
    with pytest.raises(
        cli.ConfirmationUnavailableError,
        match="--yes in CI, or .* once your user has agreed",
    ):
        cli.confirm("Continue?")


def test_confirm_rejects_closed_interactive_input(monkeypatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin(interactive=True, answer=""))

    with pytest.raises(cli.ConfirmationUnavailableError, match="input closed"):
        cli.confirm("Continue?")


def test_deploy_rejects_noninteractive_input_before_loading_project(
    monkeypatch,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin(interactive=False))
    monkeypatch.setattr(
        cli,
        "load_project",
        lambda _args: pytest.fail("project loaded before confirmation check"),
    )

    with pytest.raises(cli.ConfirmationUnavailableError, match="--yes"):
        cli.run_deployment(Namespace(check=False, yes=False))


def test_main_dispatches_registered_handler(monkeypatch):
    args = Namespace(handler=lambda received: cli.EXIT_SUCCESS)
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit, match=str(cli.EXIT_SUCCESS)):
        cli.main()


def test_main_reports_unavailable_confirmation(monkeypatch, capsys):
    def unavailable(_args):
        raise cli.ConfirmationUnavailableError("rerun with --yes")

    monkeypatch.setattr(cli, "parse_args", lambda: Namespace(handler=unavailable))

    with pytest.raises(SystemExit, match=str(cli.EXIT_ERROR)):
        cli.main()

    assert "rerun with --yes" in capsys.readouterr().err


def test_main_maps_keyboard_interrupt_to_130(monkeypatch, capsys):
    def interrupted(_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "parse_args", lambda: Namespace(handler=interrupted))

    with pytest.raises(SystemExit, match=str(cli.EXIT_INTERRUPTED)):
        cli.main()

    assert "Interrupted" in capsys.readouterr().err


def test_interrupt_ends_the_cut_short_line_on_a_terminal(monkeypatch, capsys):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    def interrupted(_args):
        raise KeyboardInterrupt

    terminal = Terminal()
    monkeypatch.setattr(cli, "parse_args", lambda: Namespace(handler=interrupted))
    monkeypatch.setattr(sys, "stdout", terminal)

    with pytest.raises(SystemExit):
        cli.main()

    # The running-task line (or prompt) ends, so the error starts its own.
    assert terminal.getvalue() == "\n"
    assert capsys.readouterr().err == "Error: Interrupted.\n"


def test_load_project_prints_deprecation_once(tmp_path, monkeypatch, capsys):
    toml_path = tmp_path / "depp" / "depp.toml"
    toml_path.parent.mkdir()
    toml_path.write_text(
        "[app]\nname = 'example'\nproject_root = '..'\n"
        "[host]\nfqdn = 'example.com'\ncaddy_host_port = 8100\n"
        "[acme]\ncontact_email = 'ops@example.com'\n"
    )
    monkeypatch.setattr(cli, "_PRINTED_DEPRECATIONS", set())
    args = Namespace(config=toml_path.parent)

    _path, config, _fqdn, _app = cli.load_project(args)
    cli.load_project(args)

    assert config.host.loopback_port == 8100
    err = capsys.readouterr().err
    assert err.count("caddy_host_port is deprecated") == 1


def test_resolve_toml_path_defaults_to_the_depp_dir(tmp_path, monkeypatch):
    (tmp_path / "depp").mkdir()
    (tmp_path / "depp" / "depp.toml").write_text("")
    monkeypatch.setattr(cli.Path, "cwd", classmethod(lambda _cls: tmp_path))

    found = cli.resolve_toml_path(Namespace(config=None))

    assert found == (tmp_path / "depp" / "depp.toml").resolve()


@pytest.mark.parametrize(
    ("existing", "hint"),
    [
        (None, "create depp/depp.toml (`depp docs` shows how), or name the config"),
        ("depp.toml", "into depp/ and set project_root"),
        ("deploy/depp.toml", "run `git mv deploy depp` and add project_root"),
    ],
)
def test_missing_default_names_the_fix(tmp_path, monkeypatch, existing, hint):
    if existing:
        (tmp_path / existing).parent.mkdir(exist_ok=True)
        (tmp_path / existing).write_text("")
    monkeypatch.setattr(cli.Path, "cwd", classmethod(lambda _cls: tmp_path))

    with pytest.raises(cli.CommandError, match=re.escape(hint)) as error:
        cli.resolve_toml_path(Namespace(config=None))

    assert error.value.code == cli.EXIT_ERROR


def test_connection_string_without_user_is_the_operator_login(tmp_path, monkeypatch):
    monkeypatch.delenv("DEPP_SSH_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no key file: no IdentitiesOnly
    assert cli.ssh_connection_string("h.example.com", "accept-new") == (
        "ssh -o StrictHostKeyChecking=accept-new h.example.com "
        "(your own account, via your ssh config)"
    )
    assert cli.ssh_connection_string("h.example.com", "strict", user="app") == (
        "ssh -i '~/.ssh/id_ed25519.depp' -o StrictHostKeyChecking=yes app@h.example.com"
    )


def test_release_actor_prefers_depp_actor(monkeypatch):
    monkeypatch.setenv("DEPP_ACTOR", "ci: run 42")

    assert cli.release_actor() == "ci: run 42"


def test_release_actor_is_one_line(monkeypatch):
    # A CI user's display name must not add lines to the release history.
    monkeypatch.setenv("DEPP_ACTOR", "eve\n2026-01-01T00:00:00Z deploy fake")

    assert cli.release_actor() == "eve 2026-01-01T00:00:00Z deploy fake"


def test_release_actor_defaults_to_user_at_host(monkeypatch):
    monkeypatch.delenv("DEPP_ACTOR", raising=False)
    monkeypatch.setattr(cli.getpass, "getuser", lambda: "alice")
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "laptop")

    assert cli.release_actor() == "alice@laptop"
