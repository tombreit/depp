"""Tab completion, asked for in the way argcomplete's shell code does it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_bash_finds_out_that_depp_has_completion():
    # It looks for a marker in the file that the command `depp` starts in.
    depp = Path(sys.executable).parent / "depp"
    check = [sys.executable, "-m", "argcomplete._check_console_script", depp]

    assert subprocess.run(check, capture_output=True).returncode == 0


@pytest.mark.parametrize(
    ("typed", "suggested"),
    [
        (
            "depp ",
            "backup deploy docs doctor exec logs provision reset restart restore "
            "rollback status",
        ),
        ("depp logs --connection ", "local ssh"),
    ],
)
def test_tab_suggests_commands_and_values(tmp_path, typed, suggested):
    answer = tmp_path / "answer"
    env = {
        **os.environ,
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_STDOUT_FILENAME": str(answer),
        "_ARGCOMPLETE_IFS": " ",
        "COMP_LINE": typed,
        "COMP_POINT": str(len(typed)),
    }

    subprocess.run([sys.executable, "-m", "depp"], env=env, capture_output=True)

    assert answer.exists(), "depp ran as usual instead of answering the shell"
    assert " ".join(sorted(answer.read_text().split())) == suggested
