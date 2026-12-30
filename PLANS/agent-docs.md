# agent-docs: let AI agents find depp's documentation and use depp safely

## Context

The maintainer wants AI agents to understand and use depp. Its README is already
good input for them: Markdown, complete, precise. The errors name their fix, `-y` and
the exit status work unattended. What is missing is the way there, and a rule for
what an agent may do. Checked on 2026-12-30:

| Gap | What happens today |
| --- | --- |
| No way from the tool to its docs | `depp --help` says "DEployment and Provisioning Python wrapper": nothing about Podman, `kube.yaml`, a README or a URL |
| The README is installed but hidden | The package metadata holds all of it, identical and of the right version (checked) |
| The error invites a bypass | Without a terminal, `depp reset` says `rerun with --yes`. An agent does that, and all volumes are emptied |
| A wrong guess installs a stranger's code | `depp` on PyPI is an unrelated deep-learning package |
| `AGENTS.md` is for work *on* depp | An agent that wants to *use* depp finds nothing for it |

Outcome: whichever way an agent meets depp (the command, a project with
`depp/depp.toml`, the repository), it gets to the README of the installed version and
knows what to ask its user first.

## Decisions

- **The README stays the only documentation.** `depp docs` prints it, the skill points
  into it by section. A second description of `depp.toml` would go stale.
- **`depp docs` reads the package metadata**, so it needs no packaging change and no
  network, and fits the installed version. flyctl's skills follow `main` by default
  and can describe another version than the one installed.
- **No section argument.** 64 KB is too much for one tool result, but
  `depp docs | grep -n '^#'` and `sed` do that; the skill shows them.
- **One skill, `skills/depp/SKILL.md`**, in the open Agent Skills format: Claude Code,
  Codex, Cursor, Copilot, Gemini CLI and others read it. It holds only what the README
  and the errors do not tell an agent: when to use depp, the order of steps, what to
  ask first, what never to do. Target: under 80 lines.
- **Agents ask before they change the host** (the maintainer's choice). Free: `doctor`,
  `status`, `logs`, `backup`, `--check`, `docs`. After their user's OK, with `--yes`:
  `provision`, `deploy`, `rollback`, `restart`, `restore`, `reset`, and any `exec` that
  changes something.
- **This is guidance, not a lock.** depp cannot tell an agent from a CI job. The README
  says so and names the real barrier: the agent's own permission settings.

Not now, with the reason (goes to the backlog):

- `llms.txt`: made for a docs site, which depp has not; Ahrefs found that 97% of such
  files got no request in May 2026.
- MCP server: an agent that uses depp has a shell, and the CLI is the interface.
- `--json`: exit status and plain lines are enough until an agent is seen failing.
- JSON Schema for `depp.toml`: depp's own errors already name field and fix.
- Claude Code plugin, or a `depp skill install` like flyctl's: `gh skill install` does it.

## Steps

Branch `agent-docs` from local `main`; one-line commit messages.

- [ ] **Plan commit**: this plan as `PLANS/agent-docs.md`.
- [ ] **`depp docs`** (~+20 Python, ~+15 test, ~+6 README)
  - `depp/cli.py`: `run_docs()` prints `metadata("depp")["Description"]`
    (`importlib.metadata`, as in `_read_version()`); parser entry without the common
    args; add `"docs"` to `exec` and `logs` in `main()`, which keep no run log. Set
    `SIGPIPE` to its default there, or `depp docs | head` ends in a traceback.
  - Test the shape (`# depp`, `## Quick Start`), not equality with `README.md`: an
    editable install keeps the README of its last `pip install`.
- [ ] **Help and messages** (~+20 Python, ~+10 test)
  - Description of `depp --help`: "Deploy a locally built container image to a Debian
    host as a rootless Podman pod." Epilog:

    ```txt
    Start with:
      depp docs     print the README of this version: files, commands, CI/CD
      depp doctor   check ./depp/ and the host, without changing anything

    Exit status: 0 done, 1 failed, 2 wrong usage.
    AI agents: read `depp docs` before you write depp's files, and ask your user
    before a command that has --yes.
    ```

  - The three "rerun with --yes" messages share one constant: `confirmation requires
    an interactive terminal; in CI rerun with --yes, an AI agent asks its user first`.
  - `missing_default_hint()` in `depp/layout.py`: add "(`depp docs` shows how)", the
    first error in a new project.
  - Adjust `test_missing_default_names_the_fix` in `tests/test_cli_behavior.py`.
- [ ] **Skill** (~80 lines Markdown, ~+35 test)
  - Frontmatter: `name: depp`; `description` with the triggers (a project with
    `depp/depp.toml`; set up, deploy, roll back, debug or back up an app with depp);
    `license`; `compatibility`.
  - Body:
    1. *Docs*: `depp docs`, how to list and read one section. Not installed: from
       GitHub at a tag, never `pip install depp`.
    2. *Set up a project*: ask for fqdn, contact email and a free loopback port, do
       not invent them; the README sections to read; commit; repeat `depp doctor`
       until only the host's checks fail. Those fail before the first `provision`.
    3. *Free* and *ask first*, as decided. Before asking to deploy, show the user
       `depp deploy --check`. When sudo needs a password, the user runs
       `depp provision` with `-K, --ask-become-pass` themselves.
    4. *Never without being told*: `--host-key-policy insecure`, `--allow-dirty`,
       printing or committing `.env`, secrets in `[build.args]` or on a command line,
       editing generated files on the host.
    5. *When it fails*: the run log named on stderr, `depp status`, `depp logs`
       (without `-f`, which never ends), `depp exec -- CMD` (bare `exec` opens a shell).
  - `tests/test_agent_skill.py`, so that it cannot go stale: every `depp …` command in
    the skill passes `parse_args()`; every README section it names exists; its "ask
    first" list contains every command that has `--yes`.
- [ ] **README and AGENTS.md** (~+30 README, ~+4 AGENTS.md)
  - New section "AI agents" after "CI/CD": what an agent gets, the limits of it, how to
    install the skill at the tag of the installed depp
    (`gh skill install tombreit/depp depp --pin <tag> --agent claude-code --scope user`,
    or copy `skills/depp/`), and three lines for a project's own `AGENTS.md`, for
    agents without the skill.
  - Quick Start: depp is not on PyPI; the package of that name is another project.
  - `AGENTS.md`: to use depp, read `skills/depp/SKILL.md`; a new command or changed
    confirmation also changes the skill.
- [ ] **Merge review**: `/code-review` on `main...agent-docs`, `/simplify`, `tox` green.
- [ ] **Drop the plan**; to `PLANS/backlog.md`: the "Not now" list, the decisions, the
  `SIGPIPE` pitfall, and at the idea "PyPI publishing" that the name is taken.

No UPGRADING.md entry: an existing deployment has nothing to do.

## By hand and in CI/CD

Only wording changes: same exit status, `--yes` works as before, no new prompt. `docs`
needs no config dir, no terminal and no network.

## For the maintainer, on GitHub

- Tag a release after the merge: `v26.9.12` has neither `docs` nor the skill. The
  backlog wants the test on a real host before that release.
- Repository topics: `agent-skills` (which `gh skill publish` also sets), `podman`,
  `rootless`, `self-hosted`. They help people and agents find depp.

## Verification

1. `tox`.
2. `depp docs | head -3` ends without a traceback; `depp docs | grep -c '^#'` counts the
   headings; `depp docs` works from an empty directory. `depp reset </dev/null` still
   exits 1, with the new message.
3. `gh skill publish --dry-run` accepts the skill (it only validates). `gh skill install
   . depp --from-local --dir <scratchpad>` installs it.
4. **Does it help?** In the scratchpad, a small web app with a `Containerfile` and the
   request "deploy this with depp to myapp.example.com", given to a fresh `claude -p`
   twice: with depp from `main`, and with this branch plus the skill. The host does not
   exist, so nothing can be changed. Compare: do the files pass depp's validation, are
   values asked for or invented, does it ask before `provision`, how many turns. One run
   each is an indication, not proof; what goes wrong decides the skill's final wording.
