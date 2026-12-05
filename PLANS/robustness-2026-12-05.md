# depp — robustness, speed & UX plan (living document)

Status: **§3.1–§3.6 merged to `main` (2026-12-05); the test on a real host
(§8) is still open** ·
started 2026-11-03 · owner: Thomas Breitner
Convention: each item has a checkbox, a *why*, a *what*, the files it touches and
a **code budget** (rough added/removed lines, tests excluded). An item that
blows its budget during implementation gets re-discussed instead of merged.

---

## Context

depp already deploys several production apps, by hand and from CI/CD
pipelines. The goal now is not more features but a tool that is **more
robust, more predictable, faster and simpler to use** — while the codebase
stays small, boring and reviewable. This document collects:

1. where depp falls short compared with Kamal and flyctl,
2. concrete shortcomings found in the current code,
3. the proposed changes, ordered so that cheap and safe things come first,
4. the decisions we take along the way and a progress log.

Since the plan was written, `main` gained `[build.args]` (passed to the build
as `--build-arg`, tagged `!unsafe` in the inventory), `.env` values reaching
the ConfigMap verbatim (`runner.Unsafe`), and `deploy --check` building and
inspecting the image locally. None of them changes a decision below; the
build command now carries depp's build args, the `depp.app` label and the
project's `[build.args]`, in that order.

Hard constraints (from AGENTS.md, unchanged):

- Existing config keys stay accepted; the generated systemd unit must not
  change for a project that uses no new option (`tests/expected/`).
- Deploy runs unprivileged; only `provision` uses `become`.
- Secrets never on a command line; `no_log: true` on tasks touching them.
- Ansible modules over `command`/`shell`; argv lists, no `shell=True`.
- `tox` green before every merge.

Design rules for this plan:

- **Interactive and CI use are equal citizens.** Every feature must work
  without a TTY and without a persistent `$HOME` (ephemeral CI runners), and
  must report failure through the exit status.
- Prefer deleting code over adding it; prefer a constant over a config key;
  prefer one shared Ansible tasks file over copies in several playbooks.

---

## 1. Gap analysis: depp vs. Kamal and flyctl

| Capability | Kamal 2 | flyctl | depp today | Verdict |
| --- | --- | --- | --- | --- |
| Cutover | zero-downtime via kamal-proxy | rolling / bluegreen / canary | stop-then-start, ~1 s+, 503 page | **Keep** (see §3.5 why); shorten window |
| Rollback | `kamal rollback VERSION` (old containers kept) | redeploy previous release image | none — old images are pruned | **Gap → §3.5** |
| Release list / status | `kamal app details`, `app containers` | `fly status`, `fly releases` | none | **Gap → §3.5** |
| Logs | `kamal app logs -f` | `fly logs` | only via `depp exec --host` | **Gap → §3.6** |
| Audit trail | `kamal audit` (on the server) | releases list with user | none | **Gap → §3.4 + §3.5** |
| Deploy lock | `kamal lock` | server-side | none | Later (§3.8); CI concurrency groups first |
| Image transfer | registry (or local registry), layer dedup | registry, layer dedup | full OCI tar every deploy | **Gap → §3.2** |
| Secrets | `.kamal/secrets` + password-manager adapters | `fly secrets` (server-side) | local `deploy/.env` | Keep; document CI pattern |
| Hooks / release command | `.kamal/hooks/*` | `release_command` | manual `depp exec … migrate` | Later (§3.8) |
| Multi-host / roles | yes | regions | one host per `depp.toml` | Non-goal |
| Cross-arch builds | buildx, remote builders | remote builders | local build for local arch | Cheap guard (§3.1) |
| Volume backup / restore | — | snapshots (volumes) | **built in** | depp strength |
| Proxy / TLS | kamal-proxy + Let's Encrypt | fly edge | Apache + mod_md, per-app vhost | depp strength |
| Install footprint | Ruby gem / Docker | single Go binary | pip + ~450 MB Ansible | Known gap; binary dropped for now (§3.7) |

Where depp is already better and should stay that way: no registry, no extra
proxy container, rootless by construction, standard `kube.yaml`, health-gated
deploys, built-in volume backup/restore/reset, small enough to read in an hour.

---

## 2. Findings in the current code

Ranked by impact; each one points to the plan item that addresses it.

0c. **doctor showed a dependency warning instead of the error** (found while
   splitting the branch, 2026-12-05): with `cryptography` 51, Ansible's
   stderr starts with a DSA deprecation warning, and doctor printed the first
   line. It now prints Ansible's `[ERROR]` line. **Fixed.**
0b. **depp's own output came after Ansible's in CI logs** (found while
   implementing §3.4): `print()` is block-buffered when stdout is a pipe and
   was not flushed before Ansible started. **Fixed.**
0. **rsync transfers skipped host-key verification** (found while
   implementing §3.1). `ansible.posix.synchronize` defaults to
   `verify_host: false` and then runs ssh with `StrictHostKeyChecking=no` and
   `UserKnownHostsFile=/dev/null` — for the image transfer, backup and
   restore, regardless of `--host-key-policy`. **Fixed** (§3.1).
1. **No rollback is possible.** `deploy.yml` ends with `podman_prune image:
   true, dangling: false`, which removes every image not used by a container
   — i.e. every previous release (`depp/ansible_deploy/deploy.yml:226`).
   A failed health gate leaves the broken release running (README "Deployment
   downtime"). In CI, nobody is watching when that happens. → §3.5
2. **Every deploy ships the whole image.** `podman save` writes a full OCI
   archive into a fresh temp dir; rsync `--compress` sends it all and the
   remote copy is deleted afterwards (`deploy.yml:80-136, 254-257`), so rsync
   never has a basis file for its delta algorithm. Base layers (often 90 % of
   the bytes) cross the wire every time. → §3.2
3. **`depp reset` deletes volume contents under a running pod**
   (`reset.yml:111`, README says the pod stays running). An in-pod Postgres
   whose data directory is deleted underneath it can write files back or
   crash half-way. `restore.yml` already stops the pod; reset should too. → §3.5
4. **Restore restarts without a health gate** (`restore.yml:79`); only deploy
   checks that the app serves. → §3.5 (shared restart+health tasks)
5. **`-v` jumps straight to `-vvv`** (`runner.py:108`); there is no middle
   ground between the noisy default output and SSH debug output. → §3.3
6. **No SSH `IdentitiesOnly`.** With several keys in ssh-agent, OpenSSH may
   offer them all before `~/.ssh/id_ed25519.depp` and hit the server's
   `MaxAuthTries` ("Too many authentication failures"). The key path is also
   fixed, which forces CI jobs to write the key to exactly that path. → §3.1
7. **Ansible runs without pipelining and gathers all facts** in every
   playbook (`gather_facts: true`), although deploy only needs `HOME`. Both
   cost SSH round-trips on every run. → §3.1
8. **`depp doctor` starts `ansible-doc` 15 times** (`depp/doctor.py:81`), one
   Python start per module, and the module list must be kept in sync with
   the playbooks by hand. → §3.1
9. **Build-arg cache busting.** depp always passes `VERSION`/`COMMIT`. A
   Containerfile that declares `ARG VERSION` early invalidates every later
   layer on every commit: slower builds and bigger transfers. Undocumented. → §3.1
10. **Provisioning writes the vhost before `apachectl configtest`.** If the
    test fails, the running Apache is fine, but the broken file stays on disk
    and the next Apache *restart* (reboot) fails for every site on the host.
    → §3.8
11. **To verify:** `podman kube down` may stop containers without a grace
    period (podman issue #19135). If so, every deploy SIGKILLs an in-pod
    database — recoverable, but not graceful. Must be measured on a test host
    before deciding anything; a fix would change the unit, so it must be
    opt-in. → §8
12. `cli.py` is 1339 lines. New commands must reuse `load_project`,
    `ssh_connection_string`, `print_summary`, `resolve_exec_container` and
    stay ≤ ~40 lines each; no split of the file is planned.

CLI review (asked explicitly):

- The shape `depp <command> [DEPLOY_TOML] [options]` is fine and close to
  Kamal/fly. Unusual: the **optional positional** config path. It collides
  with other positionals (`restore [DEPLOY_TOML] RESTORE_PATH`) and needs a
  special-case parser for `exec … --` (`cli.py:1316`). Kamal and fly use
  `-c/--config`. → §3.6
- Missing everyday commands: `status`, `logs`, `rollback`, `restart`. → §3.5/§3.6
- `--yes` has no `-y`. → §3.6
- Help texts call the path `DEPP_TOML` in the module docstring and
  `DEPLOY_TOML` elsewhere. → §3.6
- Exit codes are documented and sane; keep them. A deploy that failed and
  was rolled back exits `1` (it *did* fail), with a message saying so.

---

## 3. Proposed work

### 3.1 Quick wins (small, independent, low risk)

- [x] **rsync host-key verification.** `verify_host: true` and
  `use_ssh_args: true` on every `synchronize` task, so rsync's ssh gets the
  same `--host-key-policy` options as Ansible's own connection; a test walks
  all playbooks to keep it that way.
- [x] **SSH pipelining.** `ANSIBLE_PIPELINING=True` in `run_ansible_playbook()`
  (`depp/ansible_common/runner.py`). Saves one SSH round-trip per task.
  Works with `become` on Debian (no `requiretty`). Budget: +2.
- [x] **Minimal facts.** `gather_subset: [min]` in every playbook
  (`ansible_*/*.yml`). `min` still contains `env` (deploy's `HOME`) and
  `platform` (architecture). Budget: +1 per playbook.
- [x] **SSH identity.** Add `-o IdentitiesOnly=yes` for deploy-user
  connections **only when the key file exists**, so CI jobs that rely on
  ssh-agent keep working. Optional `DEPP_SSH_KEY` env var to point at a key
  elsewhere (CI writes secrets to a temp path). One place computes the key
  path, used by `inventory._apply_connection`, `cli.ssh_connection_string`
  and `console/exec.build_exec_command`. Budget: +12.
- [x] **Faster, list-free doctor.** Replace the 15 `ansible-doc` calls and
  `REQUIRED_MODULES` with **one** `ansible-playbook --syntax-check` over all
  bundled playbooks (syntax-check resolves every module name, as
  `tests/test_playbooks.py` already relies on). Nothing to keep in sync.
  Budget: −20 net.
- [x] **Architecture guard.** In `deploy.yml`, fail before the transfer when
  the built image's `Architecture` does not match the host
  (`ansible_facts.architecture`, mapping `x86_64→amd64`, `aarch64→arm64`).
  Catches the Apple-silicon-laptop → amd64-server mistake in seconds instead
  of as a crash-looping pod. Budget: +8. Runs under `deploy --check` too,
  since `main` builds the image there.
- [x] **Drop tasks the new output makes redundant**: "Record/Report
  synchronize duration" (the callback shows per-task time) — done; and the
  `systemctl status` dump after deploy/restore (`depp status` replaces it).
  Budget: −20.
- [x] **Docs:** declare `ARG VERSION`/`ARG COMMIT` as late as possible in the
  Containerfile (just before the final `LABEL`/`ENV`). README only.

### 3.2 Faster image transfer

Measured baseline first (see §8): build, save, transfer and load times and
bytes on the wire for one real app.

- [x] **rsync delta against the previous archive.** Keep the remote archive
  under a *stable* name, `~/.cache/depp/<image_name>.tar`, and stop deleting
  it after load. rsync then uses it as the basis and sends only changed blocks
  (layers are stored uncompressed in an OCI archive saved from local storage,
  so unchanged layers are byte-identical). Cost: one image-sized file per app
  on the host — documented under "Remote Directory Structure".
  Budget: ~+3/−5 in `deploy.yml`.
- [x] **Skip the transfer when the host already has the image.** After the
  local build, look the image ID up on the host with `podman_image_info`
  (returns an empty list for a missing image — verified in the bundled module).
  If present: skip save, transfer and load; just tag the ID as `:<version>`
  and `:latest`. A redeploy of an unchanged image after a `.env`/`kube.yaml`
  change, or a re-run in CI, then transfers nothing. Tag by ID in all cases.
  Budget: ~+12 in `deploy.yml`. The lookup is read-only and also runs under
  `deploy --check`, which then says whether a transfer would follow.
- CI note: ephemeral runners rebuild without cache, so image IDs change and
  the skip rarely triggers there — but the rsync delta still saves the base
  layers, which is the bulk. (A later experiment: `podman build --timestamp
  <commit time>` for reproducible layers.)
- Rejected for now: a local registry over an SSH tunnel (Kamal-style),
  `skopeo`, or `podman image scp` — more moving parts for a smaller gain than
  rsync's delta.

### 3.3 Compact Ansible output — done

**Recommendation: a small depp stdout callback, not `community.general.diy`.**
diy is configured with Jinja templates inside env vars/ini — hard to read,
untestable in isolation, and it exposes no task duration. `unixy`, `dense` and
`tasks_only` are close but none gives one aligned line per task. A focused
callback is ~100 lines of plain Python that pytest can drive with a real
`ansible-playbook` run against `localhost` (no host needed), like
`tests/test_playbooks.py` does.

Target output (one line per task, aligned, durations right-aligned):

```
  ok        0.4s  Build local Podman image: localhost/myapp:3f2a91c…
  changed   3.1s  Save local image as a .tar-archive
  changed   6.8s  Synchronize image archive to remote server
  skipped         Load image from archive
  ok        4.2s  Wait for the app to serve on http://127.0.0.1:8100/
  FAILED   30.0s  Wait for the app to serve on http://127.0.0.1:8100/
                  Status code was -1 and not [200, 301, …]: Connection refused
  13 ok · 5 changed · 2 skipped · 0 failed · 52.3s
```

Behaviour:

- One line per task when it finishes; loops are one line, not one per item.
- On a TTY only: a live "running" line for the current task, rewritten in
  place on completion, and `(attempt n/m)` for `until` retries (health gate).
  Without a TTY (CI) nothing is rewritten — plain lines only.
- `debug` messages are printed indented below their task line (backup/reset
  listings, sizes).
- Failures print `msg` plus the last ~20 lines of `stderr`/`stdout`.
  `no_log` results arrive already censored.
- Colours via Ansible's own `stringc`/`C.COLOR_*`, so `NO_COLOR`,
  `ANSIBLE_NOCOLOR` and `ANSIBLE_FORCE_COLOR` (CI) behave as usual.
- Full result JSON goes to the run log only (`display(…, log_only=True)`),
  see §3.4 — the screen stays compact and nothing is lost for diagnosis.

Verbosity: `-v` becomes a counter. `0` = compact (new default), `-v` =
Ansible's default output (today's normal output), `-vv` = default + `-vvv`
(today's `-v`). `run_reset` no longer forces `verbose=True`. Documented in
UPGRADING.md.

Files: new `depp/ansible_callback/__init__.py` + `depp/ansible_callback/depp.py`
(its own directory: Ansible loads every `.py` in a callback path);
`runner.py` sets `ANSIBLE_CALLBACK_PLUGINS` and `ANSIBLE_STDOUT_CALLBACK=depp`
unless verbose; `cli.py` `-v` → `action="count"`.
Budget: ~+110 callback, +8 runner/cli.

### 3.4 Journal (local) and run logs — done

Location: **`$XDG_STATE_HOME/depp/`, default `~/.local/state/depp/`**. The
XDG Base Directory spec names exactly this case ("actions history: logs,
history, …") for state, and depp already uses XDG for its operator config
(`~/.config/depp.toml`). `~/.depp/` would be a third, legacy-style location.

```
~/.local/state/depp/            (0700)
  journal.jsonl                 (0600) one JSON object per depp command
  runs/2026-11-03T101503Z-deploy-myapp.log   full Ansible log of that run
```

- **journal.jsonl** — written once per command at the end of `main()`, also
  after a helper's `sys.exit` and Ctrl-C. Fields: `time`, `duration_s`,
  `command`, `argv` (so `exec` command lines too, D3), `toml`, `app`, `fqdn`,
  `version` (deploy), `exit`, `log`, `actor`, `depp`.
  JSON Lines: append-only, greppable, `jq`-able, new fields never break old
  readers. Never contains `.env` values or the ACME EAB.
- **Run log** — `main()` names `runs/<UTC time>-<command>.log` and hands it to
  `runner.log_runs_to()`, which sets `ANSIBLE_LOG_PATH` for every playbook of
  that command (restore and reset run several). Not via `os.environ`, so tests
  cannot leak it. Keeps the newest 100 earlier run logs.
- A journal write error prints a warning and never changes the exit status.
- `actor` = `DEPP_ACTOR` if set, else `user@hostname`. CI sets
  `DEPP_ACTOR="${{ github.actor }} run ${{ github.run_id }}"` or similar.
- CI: `$HOME` is ephemeral, so the local journal is lost unless the job sets
  `XDG_STATE_HOME` to the workspace and uploads `runs/` as an artifact
  (documented). The **durable** audit trail for CI is the server-side history
  from §3.5.
- No viewer command for now (`tail … | jq` is documented); revisit if missed.

Files: new `depp/journal.py`, small hook in `cli.main()` / `load_project()`.
Budget: ~+50.

### 3.5 Releases, rollback, restart, status

**Why not blue/green "hot-swap":** a real zero-downtime switch needs two pods
running at once. depp's pods may bundle a database on a shared PVC (the
bundled wagtail-postgres example does), and two Postgres instances on one
data directory corrupt it. It would also need two loopback ports, an Apache
balancer, per-colour pod names (they come from the developer's `kube.yaml`),
and colour-aware `exec`/`backup`/`reset`. That is a lot of code for apps that
are stateless only. Instead: keep the ~1 s window (image pre-loaded, 503
page), make **rollback take seconds**, and **roll back automatically** when
the health gate fails. Blue/green stays in §3.8 as an opt-in idea for
stateless pods.

Remote layout (the unit keeps reading the same live paths → unit unchanged):

```
~/config/<app>/
  kube.yaml, configmap.yaml            live files (as today)
  history.log                          one line per deploy/rollback, never pruned
  releases/
    20261103T101503Z-<version>/        newest dir = what is running
      kube.yaml
      configmap.yaml                   only if that release had one (0600)
      <app>.service
      release.yml                      version, action, time, actor, depp version
```

Invariant: **a release = those files + the image `localhost/<image>:<version>`.**

Shared task files (in `depp/ansible_common/tasks/`, outside the `ansible_*/*.yml`
glob that `tests/test_playbooks.py` syntax-checks as playbooks):

- `restart_and_check.yml` — daemon-reload, restart the unit, health gate
  (moved out of `deploy.yml`). Used by deploy, rollback, restart, restore, reset.
- `record_release.yml` — snapshot the live files into a new release dir,
  append to `history.log`, then retention: keep the newest **5** release dirs
  (constant, no config key) and remove every tag of the app's image that no
  kept release uses (old releases *and* deploys that failed their health
  gate). The prune after it removes all other unused images except those
  labelled `depp.app` (the label is set at build time and constant, so it
  does not bust the build cache). Replaces today's prune-everything step.
- `restore_release.yml` — copy a release dir's files back to the live paths
  and tag its image `:latest`.
- `rollback_failed_release.yml` — the deploy's `rescue`: note the failure in
  `history.log`, put the newest release back, restart it, fail.

Changes:

- [x] **deploy.yml**: restart+check in a `block`; on success →
  `record_release` (recording + retention + label-based prune); the rescue
  lives in `tasks/rollback_failed_release.yml` so tests can drive it. On failure (`rescue`) → `restore_release` of the newest
  existing release, `restart_and_check` again, then fail with
  "deploy of X failed its health check; rolled back to Y" (exit 1). If no
  release exists yet (first deploy with the new depp), say so and leave the
  failed release in place, as today. On by default (D1);
  `depp deploy --no-rollback` skips the rescue and leaves the failed release
  running for diagnosis. (Rolling back removes the failed containers; their
  output survives only in the user journal when podman logs to journald.)
- [x] **`depp rollback [--to VERSION]`** (an option: a second optional
  positional would clash with `DEPLOY_TOML`) — new `ansible_deploy/rollback.yml`:
  target = given version (prefix match, so `3f2a91c` works) or the
  second-newest release. `restore_release` → `restart_and_check` →
  `record_release` (so the newest dir is again what runs; a second
  `depp rollback` goes back, like `cd -`). Summary warns: **volumes are not
  rolled back** (database migrations stay applied).
- [x] **`depp restart`** — new `ansible_deploy/restart.yml` = `restart_and_check`.
- [x] **`depp status`** — new read-only `ansible_deploy/status.yml`: unit and
  pod state, current release, rollback targets, last 10 lines of
  `history.log`.
- [x] **reset.yml**: list (pod running, needed to resolve mount paths) →
  confirm → stop the unit → delete → `restart_and_check`. README updated.
- [x] **restore.yml**: use `restart_and_check` instead of a bare start.
- [x] README: "Releases and rollback" section; UPGRADING.md: rollback is
  available from the second deploy with the new depp; old images are no
  longer pruned wholesale (5 releases kept); reset now restarts the pod.

Budget: tasks files ~+70, three small playbooks ~+60, deploy/reset/restore
~±30, CLI ~+80 (three commands reusing `load_project`, `print_summary`,
`confirm`, `run_ansible_playbook`).

### 3.6 CLI polish

- [x] **`depp logs [-f] [-n N] [--since T] [--container NAME]`** — `podman logs` through
  the existing `build_exec_command(host_only=True, …)`; container resolved by
  `resolve_exec_container` like `exec`. Works for `--connection local` too.
  Budget: ~+20.
- [x] **`-c/--config PATH`** on every command; the positional path keeps
  working unchanged (no warning for now — CI pipelines use it). Budget: ~+10.
- [x] **`-y`** as short form of `--yes`. Budget: +1.
- [x] One name, `DEPLOY_TOML`, in the docstring and help texts.

### 3.7 Distribution: single binary — dropped for now (D4)

Kept here so the reasoning is not lost:

- A truly static binary is fragile with Ansible: depp runs
  `sys.executable -P -m ansible playbook` (a frozen PyInstaller/Nuitka binary
  has no real interpreter behind `sys.executable`); Ansible builds the
  payloads it ships to the host from module **source files** and scans
  436 MB of collections by path; a one-file bundle would unpack that on every
  run. And `podman`, `git`, `rsync`, `ssh` are still needed — only Python is
  saved.
- If the topic comes back, in increasing effort: document
  `uv tool install` / `uvx --from git+…@<tag> depp` (uv is a static binary
  that also fetches Python; zero depp code, good for CI); a tag-triggered
  release workflow attaching wheel + sdist; slimming to `ansible-core` + the
  four collections depp uses (≈ 31 MB vs. 436 MB) vendored at release time;
  a PyApp launcher as a time-boxed experiment.

### 3.8 Later / not planned now

- **Deploy lock** — CI first: document `concurrency:` (GitHub Actions) /
  `resource_group` (GitLab) so two pipelines never deploy one app at once.
  If humans and CI both deploy: `mkdir` lock dir with owner info, removed in
  `always`, taken over with a warning when older than 30 min (no unlock
  command needed). ~+15 YAML.
- **Vhost safety** — `template backup: true` and restore the previous vhost
  when `apachectl configtest` fails, so no broken file stays on disk. ~+15 YAML.
- **Post-deploy command** (`[deploy] post_command`, e.g. migrations) — run via
  `podman exec` after the health gate. Interacts with auto-rollback
  (migrations are not reversible) — needs its own design.
- **Blue/green for stateless pods** — opt-in only; see §3.5 for the cost.
- **Graceful stop** — depends on the podman#19135 measurement (§8).
- `depp init` scaffolding, multi-host, secret-manager adapters: not planned.

### CI/CD checklist (applies to every item above) — README "CI/CD" section written

- Non-interactive: `--yes`/`-y` required, as today; no prompts anywhere new.
- Plain, uncoloured, non-rewritten output when stdout is not a TTY.
- Exit status: `0` only when the app serves the new release; a rolled-back
  deploy exits `1`.
- No dependency on `$HOME` surviving: journal is best-effort; server-side
  `history.log` is the record.
- SSH: README CI section shows writing the key (`DEPP_SSH_KEY`) and a pinned
  `known_hosts` entry, not `ssh-keyscan` and not `--host-key-policy insecure`.
- `.env` materialised from CI secrets into `deploy/.env` (gitignored, so the
  tree stays clean).

---

## 4. Decisions

| # | Question | Decision |
| --- | --- | --- |
| D1 | Auto-rollback on failed health gate: default? | **On by default**; `deploy --no-rollback` keeps the failed release for diagnosis (2026-11-03) |
| D2 | Rollback restores the release's `.env`/ConfigMap too? | **Yes, full snapshot** — exactly what ran before; README warns that a secret rotated since comes back old (2026-11-03) |
| D3 | Journal records the `depp exec` command line? | **Yes**, like shell history; file 0600, dir 0700 (2026-11-03) |
| D4 | Distribution / single binary | **Dropped for now** (2026-11-03); reasoning kept in §3.7 |
| D5 | Blue/green | Not now; opt-in idea in §3.8 |
| D6 | Releases kept | 5, constant |
| D7 | Callback vs. diy | Own callback (`depp/ansible_callback/depp.py`) |
| D8 | Journal location | `$XDG_STATE_HOME/depp/` |
| D9 | `depp rollback` target syntax | `--to VERSION` option, prefix match; a positional would clash with the optional `DEPLOY_TOML` |
| D10 | Image retention vs. prune | release images labelled `depp.app=<app>`; prune spares the label, retention removes unkept tags |
| D11 | Graceful stop (podman#19135) blocks the merge of `halloween-stage2`? | **No**: measured on the host test, fixed later if needed (2026-12-05) |
| D12 | Merge `halloween-stage2` before the host test? | **Yes**: merged after review and green CI on 3.12–3.14; §8 runs before the next release (2026-12-05) |

## 5. Verified without a host

Verified locally: `--syntax-check` over several playbooks names a missing
module clearly (doctor); `log_only=True` results reach `ANSIBLE_LOG_PATH` and
not the screen, in ansible-core 2.21 (tests/test_callback.py); release
recording, retention, rollback selection and the failed-deploy rescue run
under real Ansible against temp dirs and a fake podman (tests/test_releases.py);
`depp status` and `deploy --check` with `--connection local`, end to end.
Nothing has run against a real Debian host yet: that is §8.

## 6. Verification (every phase)

- `tox` (pytest, ruff check, ruff format --check, ansible-lint on 3.12–3.14).
- `tests/expected/` unchanged: unit and vhost renders must not move.
- New tests: callback output from a real `ansible-playbook` run against
  `localhost` (TTY off), journal entry contents and file modes, CLI parsing
  for `rollback`/`restart`/`status`/`logs`/`-c`/`-y`/`-vv`, runner env vars
  (pipelining, callback, log path), `IdentitiesOnly` only with an existing key.
- Manual end-to-end on a real host: §8.

## 7. Suggested order

1. §3.1 quick wins → 2. §3.2 transfer → 3. §3.3 output → 4. §3.5 releases &
rollback → 5. §3.4 journal → 6. §3.6 CLI.
One commit (or PR) per item; README + UPGRADING.md updated in the same commit.

Total budget if everything lands: roughly +470 / −60 lines of non-test code
on a ~3 600-line base. §3.5 is the biggest piece (~240) and the most valuable.

This file is kept up to date as items land: checkboxes ticked, decisions and
measurements added, progress log appended per commit batch.

## 8. Test on a real host

`halloween-stage2` was merged to `main` before this test (decided
2026-12-05). Run it on a disposable Debian 13 host with
`examples/wagtail-postgres` before the next release; measurements go into the
progress log.

- [ ] **Baseline**, from `main`, before switching to the branch:
  `time depp deploy -y`, and the size of the transferred archive.
- [ ] **rsync delta**: on the branch, deploy twice with only the app layer
  changed in between. For the test, add `--stats` to the transfer's
  `rsync_opts` in `deploy.yml` and run with `-vv`, which shows rsync's
  output: "Matched data" should be far larger than "Literal data". `podman
  load` should skip layers already in storage. Compare the times with the
  baseline.
- [ ] **Transfer skipped**: deploy with only `.env` changed. The output says
  the host already has the image; save, transfer and load are skipped.
- [ ] **Automatic rollback**: deploy a release whose health path fails. The
  previous release is back and serving, depp exits 1, and `history.log`
  records the failure. With `--no-rollback` the failed release keeps running.
- [ ] **`depp rollback`**: run it twice; it switches back and forth.
  `--to <version prefix>` picks an older release.
- [ ] **Retention**: after six deploys, five release directories are left,
  and only their images keep a tag. Images of other apps on the host are
  untouched.
- [ ] **Other commands**: `depp status`, `depp logs -f`, `depp restart`,
  `depp reset` (stops the pod, restarts it through the health check) and
  `depp restore` (restarts through the health check).
- [ ] **Provision**: `depp provision` works with `ANSIBLE_PIPELINING` and
  `become` (already on `main`, not yet run against a host).
- [ ] **CI**: the same deploy from a CI job: no TTY, a fresh `$HOME`,
  `DEPP_SSH_KEY` and `DEPP_ACTOR`. The output is plain, and `history.log`
  shows the CI actor.
- [ ] **Graceful stop (podman#19135)**, measured, not a release blocker (D11): time a
  deploy with the in-pod Postgres and look in its log for "database system
  was not properly shut down". The result decides §3.8's graceful stop; a
  fix would change the unit, so it must be opt-in.

## Progress log

- 2026-11-03 — plan drafted from code review; D1–D4 decided.
- 2026-11-03 — implemented on `halloween-review`, one commit per item:
  rsync host-key fix, pipelining + minimal facts, SSH identity /
  `DEPP_SSH_KEY`, list-free doctor, architecture guard, late-ARG docs;
  rsync delta basis, skip-transfer-by-ID; compact callback + `-v` levels;
  shared restart/health tasks (restore gets the gate), reset stops the pod,
  release recording + retention, `depp rollback`, tag-based retention,
  auto-rollback, `depp restart`, `depp status`; journal + run logs; stdout
  flush (CI log order); release dir up front; `-c/--config`, `-y`;
  `depp logs`; README CI/CD section. pytest/ruff/ansible-lint green on each
  commit. Full `tox`: 340 passed on 3.13 and 3.14 (3.12 not installed on the
  dev machine, so not run locally; CI covers it); the built wheel contains the
  new task files and the callback. Open: §5 host verification, §3.8.
- Size, measured against the budgets above: `depp/` grew by +1258/−197 lines
  (≈ +1060 net, ≈ 950 of them non-comment), about twice the ≈ +410 net
  planned. Largest: `cli.py` +327 (four commands, journal hook), the
  callback +203, the release task files and playbooks ≈ +400. Candidates to
  cut if that is too much: `depp status` (≈ 100 lines) and `depp restart`
  (≈ 60), the summary boxes of the new commands, comment density.
- 2026-12-05 — branch split onto the changed `main`. §3.1 (rsync host-key
  check, pipelining and minimal facts, SSH identity, list-free doctor,
  architecture guard, late-ARG docs, shared restart+health tasks, reset
  stopping the pod, stdout flush, `-c`/`-y`) merged to `main`, plus two
  follow-ups: the architecture guard and (on `halloween-stage2`) the host image
  lookup run under `deploy --check`; doctor reports Ansible's error line
  (finding 0c). The rest cherry-picked onto `halloween-stage2`, keeping
  `main`'s `[build.args]`, `Unsafe` and check-mode build. `status` and
  `restart` kept (decided 2026-12-05). §5 still open.
- 2026-12-05 — the open host checks from §5 and §6 collected as a checklist
  in §8.
- 2026-12-05 — `halloween-stage2` merged to `main` (D12) after a review and
  green CI on 3.12–3.14; the host test (§8) is still open.
