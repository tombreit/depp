"""The skill for AI agents must not promise what depp or its README does not have."""

import re
import shlex
from pathlib import Path

import pytest

from depp.cli import parse_args

ROOT = Path(__file__).resolve().parents[1]
SKILL = (ROOT / "skills" / "depp" / "SKILL.md").read_text()
FREE, ASK_FIRST = (
    SKILL.partition("## What you may run")[2]
    .partition("\n## ")[0]
    .split("Only after your user has agreed")
)


def commands_in(text: str) -> list[str]:
    """Each `depp …` in backticks, and in a code block each line, up to a pipe."""
    blocks = "".join(re.findall(r"^```bash\n(.*?)^```", text, re.MULTILINE | re.DOTALL))
    return re.findall(r"`(depp [^`]+)`", text) + re.findall(
        r"^(depp [^|\n]+)", blocks, re.MULTILINE
    )


def help_text(capsys, *command: str) -> str:
    with pytest.raises(SystemExit):
        parse_args([*command, "--help"])
    return capsys.readouterr().out


@pytest.mark.parametrize("command", sorted(set(commands_in(SKILL))))
def test_every_command_in_the_skill_is_valid(command):
    parse_args(shlex.split(command)[1:])


def test_every_section_the_skill_names_is_in_the_readme():
    headings = re.findall(r"^##+ (.+)$", (ROOT / "README.md").read_text(), re.MULTILINE)
    named = re.findall(r'"([^"]+)"', SKILL)

    assert named
    assert set(named) <= set(headings)


def test_the_skill_says_of_every_command_whether_to_ask(capsys):
    listed = re.search(r"\{(.+?)\}", help_text(capsys))
    every = set(listed[1].split(","))
    confirmed = {name for name in every if "--yes" in help_text(capsys, name)}
    ask_first = {line.split()[1] for line in commands_in(ASK_FIRST)}
    free = {line.split()[1] for line in commands_in(FREE) if "--check" not in line}

    assert ask_first == confirmed | {"exec"}
    assert free == every - ask_first
