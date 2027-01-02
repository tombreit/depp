# AGENTS.md

Instructions for AI coding agents working on depp. To deploy something with
depp, read [skills/depp/SKILL.md](skills/depp/SKILL.md) instead. User-facing
documentation lives in [README.md](README.md), which is the accurate source for
how depp behaves — prefer it over this file when the two disagree.

## What depp is

A CLI that provisions a remote host and deploys a locally built container image
to it as a rootless Podman pod, using bundled Ansible playbooks. No registry is
involved: the image is transferred directly.

## Constraints

- Target host: Debian 13 Trixie, rootless Podman 5.4+, Apache 2 as the
  host-level reverse proxy.
- Control node: Python 3.13 to 3.15, and the exact package versions in
  `pyproject.toml`, Ansible included.
- Deployment runs entirely as a non-privileged user; only provisioning uses
  `become`.
- The pod is defined by a developer-authored `kube.yaml` in the config dir,
  the directory holding `depp.toml` (`depp/` in the project by convention, or
  anywhere, named with `-c`; the required `project_root` names the build
  context, never the config dir itself; see `depp/layout.py`). An optional
  `vhost.snippet.conf` there is root-parsed Apache config installed by `provision`.
  depp generates only the systemd unit, the Apache vhost and the drop-in with the
  app's limits, from Jinja2 templates pinned by expected renders in `tests/expected/`.
- `depp.toml` says where the app runs, `kube.yaml` what runs. depp reads facts about
  the pod (volumes, the port named `http`) from `kube.yaml`; no key in `depp.toml`
  repeats one.
- depp has few users, so breaking changes are allowed when UPGRADING.md
  documents them and depp itself names the fix, in an error that says what to
  change (for a key that is gone: `FORMER_KEYS` in `inventory.py`). A change to
  the generated unit or vhost stays deliberate: update `tests/expected/` and
  note it in UPGRADING.md.

## Conventions

- Prefer Ansible modules over the `command` and `shell` modules.
- Never pass secrets on a command line — they belong in the generated inventory
  or a ConfigMap, and tasks that touch them need `no_log: true`.
- Build subprocess calls as argument lists; no `shell=True`.
- README, UPGRADING.md and the skill describe depp. For the tools around it, link
  their docs instead of explaining their setup; explain only what depp does with them.
- Plans, the backlog and commit messages name no user's host, domain or
  address, as git history keeps them after a plan is dropped: write
  `example.com` and `192.0.2.x` (RFC 2606, RFC 5737).
- A new command, or one that starts or stops asking for confirmation, also
  changes `skills/depp/SKILL.md`: it tells agents what to ask their user first.
- Run `tox` in the merge review. It runs `pytest`, `ruff check .`,
  `ruff format --check .` and `ansible-lint` on each supported Python. See
  the Development section of the README for setup.

## How we work

The maintainer and the agent pair on depp feature by feature: plan, discuss,
review, implement, drop the plan.

- **Plan first.** Each feature or task starts as a living plan,
  `PLANS/<slug>.md`: context, decisions with their reasons, steps with
  checkboxes and a rough code budget, manual and CI/CD notes, verification.
  It is the first commit on branch `<slug>`, cut from local `main`. Read
  `PLANS/backlog.md` first; items the plan takes over move into it. Discuss
  the plan before writing code; for an open design question, look at how
  comparable tools (Kamal, flyctl, Compose) solve it and recommend one way.
- **Upstream docs.** Before you add or refactor something, read the docs of the
  components it uses, in the version depp runs with; don't go by memory. The plan
  links the page that a decision rests on.
  - Ansible: the version installed with depp, not the website or another Ansible
    on your machine. `.venv/bin/ansible-doc <module>` shows it; the file named in
    its first line must be inside `.venv`.
  - Podman, `kube.yaml` and systemd: the man pages of Debian 13,
    <https://manpages.debian.org/trixie/>, as those on your own machine may be
    newer. `podman-kube-play(1)` lists the Kubernetes fields that Podman supports.
  - Apache: <https://httpd.apache.org/docs/2.4/>.
- **Lean.** The smallest change that does the job, readable and boring; no
  speculative options or config keys. A step that outgrows its budget is
  discussed again, not merged.
- **By hand and in CI/CD.** Every change works interactively and unattended:
  `-y`, a meaningful exit status, no prompts, secrets from env or files, no
  reliance on a persistent `$HOME`.
- **Commits.** Grouped by purpose, with a message that says why: preferably one
  line, with a body where one line is not enough. Tests, README and UPGRADING.md
  go in the commit of the change.
- **Merge review.** Before merging: `/code-review` on `main...<branch>`,
  `tox` green, README and UPGRADING.md updated, no open plan items. Fix what
  the review finds on the branch. All tests have to pass here, not on every
  commit.
- **Drop the plan.** Leftovers worth keeping (open items, decisions with
  their why, pitfalls, ideas) move to `PLANS/backlog.md`; the last commit
  deletes the plan file. Git history keeps it; shipped behaviour is
  documented in README, AGENTS.md and UPGRADING.md.
- **Tidy the commits.** Commits can be squashed before the merge, so that someone
  who was not there can follow `git log main..<branch>`: a review fix goes into the
  commit it corrects, a second attempt replaces the first, and a whole change can
  become one commit. Ask the maintainer how far to go. The plan stays, in its final
  form, as the first commit, and its removal as the last. Build the new commits on a
  branch `<slug>-tidy` and compare: `git diff <slug> <slug>-tidy` prints nothing, so
  the tests need no second run. Never rewrite pushed commits.
- **Skills.** `/code-review` for the merge review, `/simplify` to check that
  a change is lean, `/security-review` for changes that touch secrets or
  provisioning.

## Git and GitHub

- Agents work in the local repository only: branches and commits. Start a
  branch from the current local `main`. Once the commits are tidy, stop and say
  the command; the maintainer runs the fast-forward
  (`git switch main && git merge --ff-only <branch>`), so history stays one
  straight line and `main` has a manual gate. The next branch starts from
  `main` once that merge is done.
- The maintainer does everything on GitHub: pushing, opening and merging
  pull requests, and commenting on or closing issues. Agents do not push or
  use `gh` to change anything there; reading (issues, PRs, CI results) is
  fine. When work is ready, say what to push.
