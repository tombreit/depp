# Backlog

What finished plans left behind: open work, ideas for later, decisions worth
keeping with their reasons, and pitfalls. A new plan starts here; items it
takes over move into it. Behaviour that shipped is documented in README,
AGENTS.md and UPGRADING.md, not here.

## Open

### Test on a real host

Nothing from the robustness work (rsync delta, transfer skip, releases,
rollback, `status`/`logs`/`restart`, pipelining) has run against a real
Debian 13 host yet. Run this before the next release, on a disposable host
with `examples/wagtail-postgres`; record the numbers in the release notes or
the plan that follows up.

- [ ] **Baseline**: `time depp deploy -y`, and the size of the transferred
  archive.
- [ ] **rsync delta**: deploy twice with only the app layer changed. For the
  test, add `--stats` to the transfer's `rsync_opts` in `deploy.yml` and run
  with `-vv`: "Matched data" should be far larger than "Literal data", and
  `podman load` should skip layers already in storage.
- [ ] **Transfer skipped**: deploy with only `.env` changed. The host already
  has the image; save, transfer and load are skipped.
- [ ] **Automatic rollback**: deploy a release whose health path fails. The
  previous release serves again, depp exits 1, `history.log` records the
  failure. With `--no-rollback` the failed release keeps running, `depp
  status` names it, and `depp rollback` puts back the last good release.
- [ ] **`depp rollback`**: twice switches back and forth; `--to <prefix>`
  picks an older release.
- [ ] **Retention**: after six deploys, five release directories are left and
  only their images keep a tag; other apps' images are untouched.
- [ ] **Other commands**: `status`, `logs -f`, `restart`, `reset` (stops the
  pod, restarts through the health gate), `restore` (restarts through it),
  also with the app stopped before.
- [ ] **Reboot**: the pods come up by themselves. Decides "Start after the
  network" below.
- [ ] **Provision again** on a host set up by an earlier depp: the account and
  port checks let every existing site pass.
- [ ] **Provision** with `ANSIBLE_PIPELINING` and `become`; then with a
  broken `vhost.snippet.conf`: the run fails with Apache's error, and the host's
  vhost and site link are unchanged (so far checked in a Debian 13
  container only).
- [ ] **One Apache file**: provision a site that an earlier depp set up with a
  `vhost.snippet.conf`. `/etc/apache2/depp/<fqdn>.vhost.conf` is gone, and after the last
  site the directory; `sites-available/<fqdn>.conf` holds its lines, and the reload
  logs no `AH01146` (so far checked in a Debian 13 container only).
- [ ] **CI**: the same deploy from a CI job (no TTY, fresh `$HOME`,
  `DEPP_SSH_KEY`, `DEPP_ACTOR`): plain output, CI actor in `history.log`.
- [ ] **Config dir**: deploy `examples/wagtail-postgres` from its `depp/`
  end to end; the config-dir work checked it with `doctor` only. Then
  migrate the deployed apps (depp's errors name each move).
- [ ] **Console and run log**: an interactive deploy shows the margin
  markers and the `+` summary and ends with `Run log: <path>`; that file
  holds depp's lines and Ansible's in one format, without markers or
  `\033[`. A failed deploy's rollback narrative and error are in it. Ctrl-C
  mid-playbook keeps the running task's line, then `Error: Interrupted.` on
  its own line. (The logging work checked this with `doctor --connection
  local` and in tests only.)
- [ ] **Graceful stop** (podman#19135): `podman kube down` may stop
  containers without a grace period, SIGKILLing an in-pod database. Time a
  deploy with the in-pod Postgres and look for "database system was not
  properly shut down" in its log. Decides "Graceful stop" below. Podman 5.8
  sends SIGTERM and waits 10 seconds; check Debian's 5.4.
- [ ] **Cancelled deploy**: cancel a running deploy job in the CI. The runner's
  `/tmp` keeps no `depp-vars-*` or `depp-image-*`, nothing goes on on the host, and
  the next deploy succeeds.
- [ ] **Renamed pod**: change `metadata.name`, deploy, roll back. `podman pod ps`
  lists one pod each time (checked with Podman 5.8 and `--connection local`).
- [ ] **Image updates**: a deploy of a `kube.yaml` with Caddy and without an
  annotation enables `podman-auto-update.timer`, and `podman auto-update
  --dry-run` lists the container. With an older image in place, starting
  `podman-auto-update.service` brings the pod back on the new one, and the app's
  own image is still there, also when only an init container uses it (README, "A
  language runtime"). `depp restore` and `depp reset` end a run in progress.

- [ ] **Limits** (so far checked in a Debian 13 container only, without a pod):
  after `depp provision`, and again after a reboot,
  `/sys/fs/cgroup/user.slice/user-<uid>.slice/memory.max` is half of the memory,
  and the pod's containers are below that slice. An app that goes over it is killed
  and restarts while a second site keeps answering, and `depp status` counts it.
- [ ] **First certificate** (Let's Encrypt staging): a fresh
  `depp provision -y` ends with the wait `changed` and a second reload, and
  `curl -skv https://<fqdn>/ 2>&1 | grep issuer` shows the staging CA, not
  mod_md's fallback; `error.log` has no `AH10069`. A re-run reports both
  `stat`s `ok`, no wait, no reload. A host stuck since an earlier provision
  serves its staged certificate after one provision, with and without a
  changed `vhost.snippet.conf`. With DNS not pointed, provision exits 0 after two
  minutes with the notice, and a re-run once DNS is in place gets the
  certificate (mod_md's backoff reset by the reload). While a first
  certificate waits, it is `staging/<fqdn>/pubcert.pem` and `domains/<fqdn>/`
  has no `pubcert.pem`. On a host provisioned before, the pinned
  `MDPrivateKeys RSA 2048` triggers no new certificate.
- [ ] **Host README and headers**: after a deploy,
  `~/config/<app>/README.depp.txt` names the app and links to depp, and a
  second deploy reports its task `ok`. `systemctl --user cat <app>` starts
  with depp's header; after `depp provision`, so does
  `/etc/apache2/sites-available/<fqdn>.conf`.
- [ ] **sudo with a password**: on a host whose sudo needs one and whose language is
  not English, `depp provision --check` names `-K, --ask-become-pass`, and with it a
  real run goes through, although sudo and what it starts now run with `LC_ALL=C`. (So
  far checked with stand-ins for ssh and sudo only.)
- [ ] **Port**: with a second port declared in `kube.yaml`, `podman port` lists only
  the one named `http`, on `127.0.0.1` (checked with Podman 5.8; Debian has 5.4).

### Small findings of the 2026-12-28 review

- [ ] **Start after the network.** `network-online.target` does not exist for
  user units, so the generated unit's `After=` does nothing. If the reboot test
  shows a pod started too early: `podman-user-wait-network-online.service`,
  which the units generated by Podman 5.4.2 (Quadlet) wait for. It changes the
  generated unit.
- [ ] **`authorized_key` in `provision`** works as root in the app user's home. An app that
  puts a pipe in place of `~/.ssh/authorized_keys` makes `provision` wait for good.
- [ ] **Metadata service**: on a cloud host, pods reach 169.254.169.254. Idea:
  `IPAddressDeny` in the user slice's drop-in (`user-slice.conf.j2`). It would not
  cover the user's cron jobs, see Decisions. Test DNS with it: some clouds serve it
  at the same address.

### Waiting for others

- [ ] **Hidden DSA warning**: once ansible-core no longer imports DSA from
  `cryptography`, remove `PYTHONWARNINGS` from `runner.py`, with its test and its
  sentence in the README. ansible-core 2.22.1 still does.

## Ideas

- **Remove the clean-up of the second Apache file and its directory**
  (`apache_old_snippet_path` and the `rmdir` after it in `provision.yml`), a release
  or two after the one that brought it.
- **Ask for the site through Apache at the end of a deploy** and report a 503. The health
  check asks the pod itself, so a deploy is green when Apache does not reach it, as after a
  change of `pod_host_port` without `provision`.
- **WebSockets without a `vhost.snippet.conf`**: `upgrade=websocket` among depp's own
  `DEPP_PROXY_PARAMS`. Each open one takes one of the 15 requests, so measure first.
- **Notice a broken app after a nightly image update.** Podman goes back to the
  old image only when the unit fails to start, and `podman kube play` returns
  once the containers run. With a `livenessProbe` and the Pod annotation
  `io.containers.sdnotify/<container>: healthy` it waits for the probe, also in
  depp's unit (tried with 5.8). Against it: a failed start stops the pod for good,
  also at boot, when an app is only slow; the unit needs a `TimeoutStartSec`, or a
  deploy waits forever; Podman's docs do not list the value for `kube.yaml`, and
  its own test is partly disabled for a race (podman#22760).
- **Ask for sudo's password only when it is needed**, as pyinfra does: check with
  `sudo -n true` first, so that nobody has to know `-K, --ask-become-pass`. Against it:
  one more connection, and it must leave `ANSIBLE_BECOME_PASSWORD_FILE` alone and not
  prompt with `-y`.
- **Quadlet `.kube` file instead of depp's own unit**, which is what Podman
  recommends. The unit would then follow the pod's state (`Type=notify` and a
  service container), and Podman would maintain it. It moves the file to
  `~/.config/containers/systemd/`, such units cannot be enabled with `systemctl`,
  and every release snapshot holds a copy of today's unit: it needs a migration.
- **PyPI publishing.** Under another name: `depp` there is a deep-learning package.
- **More for AI agents**, once one is seen failing for want of it: `--json` for
  `status` and `doctor`, a JSON Schema for `depp.toml`.
- **Instances sharing a `kube.yaml`** (staging and production), like Kamal's
  destinations. Today each instance is its own config dir
  (`depp/staging/`, `project_root = "../.."`) with its own copy.
- **Deploy lock.** CI first: README already documents `concurrency` /
  `resource_group`. If humans and CI both deploy: a `mkdir` lock dir with
  owner info, removed in `always`, taken over with a warning when older than
  30 min (no unlock command). ~+15 YAML.
- **Post-deploy command** (`[deploy] post_command`, e.g. migrations) via
  `podman exec` after the health gate. Needs its own design: migrations are
  not reversible, so it interacts with auto-rollback.
- **Graceful stop.** Depends on the measurement above. A fix changes the
  generated unit, so it must be opt-in.
- **Blue/green, opt-in, stateless pods only.** Not the default because two
  pods at once corrupt a database on a shared PVC (the bundled example has
  one), and it needs two loopback ports, an Apache balancer, per-colour pod
  names (they come from the developer's `kube.yaml`) and colour-aware
  `exec`/`backup`/`reset`.
- **Reproducible layers**: `podman build --timestamp <commit time>`, so CI
  rebuilds without cache keep image IDs and the transfer skip triggers.
- **Show what the image prune removed** (`podman_prune` returns the IDs).
- **Rename `~/config/<app>` to `~/depp/<app>`**, as Kamal keeps `~/.kamal/`:
  every other path depp writes on a host names depp. It needs a migration:
  the generated unit hard-codes `%h/config/<app>/` and every release snapshot
  keeps a copy of it, so deploy must move the directory and rewrite the
  snapshots' units, and `status` and `rollback` must refuse on a host not yet
  moved (~+50 YAML). Meanwhile `README.depp.txt` explains the directory.
- **Slimming.** The robustness work landed at about twice its budget
  (`depp/` +1060 net). Candidates if that is too much: `depp status` (~100
  lines), `depp restart` (~60), the summary boxes of the new commands,
  comment density. Vhost safety also landed at about three times its budget
  (`provision.yml` +57 net, ~20 of them comments). The logging work landed
  near its net budget (`depp/` +101 against +95) but rewrote more than
  planned (+315/−214); `depp/log.py` is 190 lines.
- Not planned: `depp init` scaffolding, multi-host, secret-manager adapters.
  Rejected: a local registry over an SSH tunnel, `skopeo`, `podman image
  scp` — more moving parts for a smaller gain than rsync's delta.
- **A faster failure.** When a container cannot start, systemd waits 90 s for the pod's
  other containers before the unit fails, and only then the rollback begins.
  `ExecStopPost=-podman kube down` in the unit would end them at once, but the failed
  containers' logs would go with them.
- **Name the port after a failed health check**, should a wrong number in `kube.yaml`
  come up: `Status code was -1` says only that nothing answered. In the deploy's
  rescue (`rollback_failed_release.yml`), not in the shared health gate: after a
  rollback, the unit may publish another port than `kube.yaml` names.

## Decisions

| Decision | Why | Date |
| --- | --- | --- |
| Auto-rollback on a failed health gate is on by default; `deploy --no-rollback` keeps the failed release | In CI nobody watches a broken release; diagnosis is the exception | 2026-11-03 |
| Rollback restores the release's ConfigMap too (full snapshot) | Exactly what ran before; README warns a secret rotated since comes back old | 2026-11-03 |
| The journal records `depp exec` command lines | Like shell history; file 0600, dir 0700 | 2026-11-03 |
| No blue/green by default | Shared-PVC databases; see Ideas | 2026-11-03 |
| 5 releases kept, a constant | Prefer a constant over a config key | 2026-11-03 |
| Own stdout callback, not `community.general.diy` | diy is Jinja in env vars, untestable, and has no task duration | 2026-11-03 |
| Journal in `$XDG_STATE_HOME/depp/` | XDG names this case; depp already uses XDG for its operator config | 2026-11-03 |
| The pod gets its own pasta address `10.0.2.15/24` (QEMU's user-mode net, as slirp4netns), IPv4 only, for every app, no config key | Rootless podman copies the host's addresses into its namespace: the pod could not reach a site on the same host (an app fetching a site served by the same host's Apache). Apache's requests now come from `10.0.2.15`. A copied IPv6 address shadows the host's the same way, so `-4`, as podman's kube network had no IPv6 either. `-n 24`, not `-a …/24`: Debian 13's pasta (2025-05) has no CIDR in `-a`, so check pasta options against that version, not a newer local one. `--map-guest-addr none`: podman's default `169.254.1.2` is sent to the address given with `-a`, off the host; without it podman points `host.containers.internal` at the host's address | 2026-12-09 |
| `depp rollback --to VERSION`, prefix match | An option reads clearer than a second positional | 2026-11-03 |
| Release images carry the label `depp.app`; prune spares it, retention removes unkept tags | A constant label keeps the build cache; retention stays per app | 2026-11-03 |
| The config dir is the directory of `depp.toml`; its files sit next to it, wherever it is | One rule instead of one keyed on a directory name | 2026-12-05 |
| `-c CONFIG_DIR` is the only way to name a config; no positional, no `DEPP_CONFIG` env var; without `-c`, `./depp/` only | Kamal, flyctl and Compose each use one flag and one default spot; the positional clashed with `restore` and `exec` | 2026-12-05 |
| `[app] project_root` is required and never the config dir | A config dir that is the build context ships its `.env` and `backups/` in the image | 2026-12-05 |
| Old layouts stop with an error naming the move; no fallback | Few users; one lookup path in the code | 2026-12-05 |
| `provision` backs up depp's Apache files, writes, runs `apachectl configtest`, and puts them back on failure | A rejected file left on disk fails the next restart for every site; certbot's Apache plugin does the same; `validate:` tests one file alone | 2026-12-06 |
| Apache modules via `a2enmod` + `creates:`, not `community.general.apache2_module` (an exception to "prefer modules") | The module parses the whole live config; `a2enmod` also enables dependencies and `.conf` files | 2026-12-06 |
| The run log stays on the control node: one file per command, depp's lines and Ansible's in Ansible's format (`n=depp`); no host-side copy | Kamal keeps no deploy log, flyctl its last 10 logs in `~/.fly/logs`, also on the control node; `history.log` stays the host's record; one format reads and sorts as one log | 2026-12-06 |
| `depp/log.py` is a few hand-rolled functions, not stdlib `logging` and not `rich` | One place defines a depp line; handler machinery or a new dependency costs more than a level word, colour and a file need | 2026-12-06 |
| `exec` and `logs` keep no run log, only a journal line | Their ssh stream is not captured (it would break the TTY); a one-line log from every Ctrl-C of `logs -f` would push the deploys' logs out of the 100 kept | 2026-12-06 |
| Ctrl-C ends the live line with a newline, not a clear | A clear cannot reach a line Ansible already wrote to; the interrupted task stays visible | 2026-12-06 |
| `provision` reloads Apache while mod_md's store has no served certificate (`domains/<fqdn>/pubcert.pem`) and, for a new site, waits up to 120 s for `staging/<fqdn>/pubcert.pem`, then reloads again | mod_md keeps a new certificate unused until a reload, and nothing reloads Apache for a site's first one: it answered 503 for up to a day. A reload also makes mod_md start a failed request over (`AH10064`). Renewals need no help: Debian's daily logrotate reload comes long before expiry | 2026-12-11 |
| The store is checked, not the log (`AH10059` in `error.log`) | A file answers the question; a grep matches stale lines and misses rotated ones | 2026-12-11 |
| A certificate that does not arrive in time is a notice, exit 0 | Provisioning before DNS points at the host is a valid order of steps; the next provision activates what mod_md got later | 2026-12-11 |
| The vhost pins `MDPrivateKeys RSA 2048` (mod_md's default) | A host-wide `MDPrivateKeys` renames the files provision looks for; with two keys the wait could match one chain early, and the reload would discard the set | 2026-12-11 |
| Rejected: `MDMessageCmd` plus a systemd path unit that reloads Apache on every `renewed` | Four host files and a trigger file `www-data` can write (not in `/tmp`: Apache's is private), for renewals the daily reload already covers. `MDMessageCmd` is one per server, and the last one parsed wins | 2026-12-11 |
| `~/config/<app>/README.depp.txt` says what the directory is, instead of a rename to `~/depp/` | certbot leaves a `README` in `/etc/letsencrypt/live/` the same way; a rename breaks the units in the release snapshots (see Ideas) | 2026-12-11 |
| The file's name contains `depp` | `ls` and `find -name '*depp*'` show it, and nobody takes it for the app's own README | 2026-12-11 |
| `deploy` writes it into `~/config/<app>/`; `provision` writes nothing into the home | deploy owns that directory, in `--connection local` mode too, where the home is the operator's and a file at its root could overwrite theirs | 2026-12-11 |
| It links to the README's layout section instead of listing the files | A second list goes stale | 2026-12-11 |
| Every string depp hands to Ansible is `!unsafe`, marked in one place in `runner.py` | Nothing depp passes is meant as a template. Marking single values missed most of them, and would miss the next new key | 2026-12-28 |
| Extra vars go through `-e @file` | JSON on the command line cannot carry the tag; in the inventory they would lose against the play vars that hold their defaults | 2026-12-28 |
| A running release that failed its health check is named in a marker file (`failed-release`), not recorded as a release | Recorded, the next automatic rollback would put the broken one back. The name keeps `depp rollback` from choosing it again | 2026-12-28 |
| The image ID is part of the release name | A commit does not identify an image: base image, build args and cache differ. Tag, retention and rollback rules work unchanged | 2026-12-28 |
| depp builds with its own ignore file: the project's plus the `.env` and `backups/` next to every `depp.toml` and below `depp/` | A warning is missed in CI; `vhost.snippet.conf` or a `Caddyfile` next to them may be wanted in the build. Patterns such as `/*/backups` would hit an app's own package of that name | 2026-12-28 |
| The build and the transfer use the tag `build-<commit>` | The tag moves on the host before the health gate, so no release may go by it | 2026-12-28 |
| `provision` knows its accounts by their comment (`Deployment user for <fqdn>`) | Written since the first release, so existing sites pass, and an administrator can set it to hand an account over | 2026-12-28 |
| `depp deploy` enables `podman-auto-update.timer` when there is a container to update, and never disables it | A warning would leave a step to forget on every host. Without such a container the timer updates nothing | 2026-12-28 |
| Suitable images are updated every night by default, from a short list in `depp/manifest.py`; the Pod annotation opts others in and these out | Without the annotation, Caddy stayed at the version first pulled and nobody noticed. A list, as the tag alone does not tell: Meilisearch refuses to start on the data of another patch release (read in its source), and Podman does not undo that | 2026-12-29 |
| PostgreSQL is on the list only with a system in the tag (`18-alpine`, `18-trixie`) | Minor releases keep the data directory. Plain `18` moves to the next Debian release, whose sorting breaks text indexes (PostgreSQL wiki, "Locale data changes"). `18-alpine` moves between Alpine releases, but its default collation does not come from ICU (checked); README names the exception | 2026-12-29 |
| Python is on the list only with a minor version, Debian also by codename | `python:3` moves to the next minor release, which breaks compiled packages; `debian:trixie-slim` stays on its release, `stable` does not | 2026-12-29 |
| Redis, Valkey and MariaDB are not on the list | No official statement found that a newer release of the same tag always runs on the old data. Check before adding one | 2026-12-29 |
| The default goes into the unit (`kube play --annotation`), not into the copied `kube.yaml` | `kube.yaml` on the host stays the developer's. In Podman the option beats the file, so depp leaves containers with a policy out | 2026-12-29 |
| Every build uses `--pull=newer`, no flag | Docker, Compose and Kamal need one, but an empty CI runner already builds on the current base image. Offline, the local one is used: at once without a connection, after 30 s when the registry never answers | 2026-12-28 |
| Annotations that Podman ignores or fails on every night stop a deploy, not a backup | Nobody reads the timer's journal; but the pod may run with one already | 2026-12-28 |
| Limits sit on the user's slice, in a root-owned drop-in | One app is one user, so they cover the pod, Podman and SSH sessions. depp's own unit does not hold the containers, and the app could change it | 2026-12-28 |
| `MemoryMax` at 50% by default, no `MemoryHigh` | An app over it is killed and restarts; throttled, it would hang. One that leaks leaves half of the host to the others | 2026-12-28 |
| No CPU limit by default, no process limit | The kernel shares the CPU equally between users, a limit wastes idle time and slows short bursts, as systemd counts it per 100 ms (four processes with 40 ms of work each took 106 ms instead of 42 with `cpus = 1`, at 0.32 CPUs on average); Debian caps a user's processes at 33% | 2026-12-28 |
| depp does not block `crontab` for an app's user, although Debian runs cron jobs in cron's own unit, outside the limits | The maintainer's choice. Only an attacker who has already broken out of the container gains from the gap, and README names it | 2026-12-29 |
| Limits are applied on every provision, not by a handler | A run that breaks off after writing the file would leave them unapplied, and the next sees no change | 2026-12-29 |
| Apache `max=15 acquire=100`, no config key; a project sets `DEPP_PROXY_PARAMS` | Measured with 600 clients on one site: other sites answer within a second. With a wait of 300 ms they hang; with 10 ms, 9 of the 60 requests of one page over HTTP/2 are refused | 2026-12-28 |
| SIGTERM stops depp like Ctrl-C, and does not let it finish the deploy | A CI kills the job a few seconds later (GitHub 10), and the secrets would stay after all. The host may be left between two steps; the next deploy puts that right | 2026-12-29 |
| Every deploy and rollback stops the pod before `kube.yaml` changes, not only after a rename | Under a second of downtime, and no comparison of names. The new file waits as `kube.yaml.new`, so that a missing image or a full disk leaves the running release running | 2026-12-29 |
| `podman kube down` stops the pod there, not `systemctl stop` | After a start that failed, the unit is `failed`, `stop` does nothing, and some containers still run | 2026-12-29 |
| Every deploy sets the `failed-release` mark before it touches the pod | Interrupted during the health check, the new release runs unrecorded, and `depp rollback` went back one release too far | 2026-12-29 |
| CI actions by tag, not pinned by commit | The maintainer's choice. The token can only read, so a hijacked action can do little | 2026-12-29 |
| No command that removes an app; README has the steps | Rare, and it deletes data: worth reading each step | 2026-12-29 |
| sudo runs as `env LC_ALL=C sudo`, set in `ANSIBLE_SUDO_EXE` | Ansible knows a missing password only by sudo's English text, and the host may ignore a language sent over ssh. Not `C.UTF-8`: `LANGUAGE` may still translate there. Not `ANSIBLE_BECOME_EXE`: `su` and `doas` read it too, and would run sudo | 2026-12-29 |
| No count per command for the 100 run logs, no logs in the project | The maintainer's choice (issue #8). The journal and `history.log` keep a line of every deploy anyway | 2026-12-29 |
| Without `-v`, depp hides one Python warning by its text (DSA is deprecated), not all of them | Nobody can act on this one, and it came with every command; another may matter. Not an older `cryptography` instead: it would miss security fixes | 2026-12-29 |
| `depp docs` prints the README from the package metadata; the skill only points into it | It is installed anyway and fits the version. flyctl's skills follow `main` and may describe another version. A second description goes stale | 2026-12-30 |
| AI agents ask their user before each command that has `--yes`; depp only says so | The maintainer's choice. depp cannot tell an agent from a CI job; an agent's permission settings can stop it | 2026-12-30 |
| No `llms.txt`, MCP server, Claude Code plugin or `depp skill install` | depp has no docs site, and few such files are ever read (Ahrefs, 2026). An agent that uses depp has a shell. `gh skill install` installs the skill, at a tag | 2026-12-30 |
| A failed playbook is status 1, whatever Ansible's own status | README said so, and Ansible's 2 (a failed task) is wrong usage in depp | 2026-12-30 |
| The pod's port is the one named `http` in `kube.yaml`; no default, no `listen_port` in `depp.toml` | It belongs to a container, and a second place is forgotten: with 80 as the default, that showed only when the deploy failed. The maintainer's choice: explicit is better than implicit | 2026-12-30 |
| The port is not detected, neither from `EXPOSE` (Traefik, Dokku) nor from a single unnamed `containerPort` | In the bundled example `EXPOSE` names the app behind Caddy: depp would go past Caddy, and the health check would still pass | 2026-12-30 |
| `http` names what depp does: Apache and the health check send plain HTTP to one port | Not what an app may do: FastCGI or several web servers always needed a Caddy in front, and a pod without a web server never worked. Kubernetes wants port names unique in a pod, and probes can use the name | 2026-12-30 |
| The name decides, not "the only declared port" as on Cloud Run | Declaring a database's port for information is common, and must not break or redirect a site | 2026-12-30 |
| A key that depp no longer reads is an error with the fix (`FORMER_KEYS`), not a warning | Accepting, warning, storing and comparing `listen_port` took more code than the new port. An upgrade needs edits anyway | 2026-12-30 |
| `kube.yaml` is checked by one set of rules, for every command that reads it | A second, softer rule for `logs` or `backup` saves one edit per project, once | 2026-12-30 |
| No notice when a deploy changes the published port | It would compare the installed unit for good, for one upgrade. UPGRADING.md starts with the case, and `Port:` is in `doctor` and in the deployment summary | 2026-12-30 |
| The pod's port on the host is computed from the `fqdn` (CRC-32, 20000 to 29999); `pod_host_port` overrides it. The formula never changes | Everyone had to find a free number that says nothing about the app. Not from the user's number: two apps under `--connection local` would share it. Not a free port picked on the host: every command would have to read it back. Not a `hostPort` in `kube.yaml`: a forgotten `hostIP` opens the app to the network, past Apache | 2027-01-01 |
| No guard for a changed `pod_host_port`: after a change, run `provision` and `deploy` | The number hardly ever changes. A guard needed a third place for it on the host (`/etc/depp`) and checks in five playbooks | 2027-01-02 |
| `pod_host_port` and `DEPP_POD_URL`, not `loopback_port` and `DEPP_BACKEND` | The maintainer's choice: "backend" was a second word for the pod, and "loopback" says where the port is, not what it is for. Podman calls the two sides `hostPort` and `containerPort` | 2027-01-01 |
| One Apache file per site: the project's `vhost.snippet.conf` is written into the vhost, not included | The maintainer's choice: an administrator looks into `sites-available/<fqdn>.conf` and must find every setting there | 2026-12-31 |
| The project's lines are in `vhost.snippet.conf`; a `vhost.conf` stops every command | The maintainer's choice: the old name read like a whole vhost. Ignored, its access rules would vanish from the site without a word | 2026-12-31 |
| Only depp writes `ProxyPass /`; a project sets its parameters with `Define DEPP_PROXY_PARAMS` | Of two lines for one address Apache takes the first one's parameters and warns at every reload; without a `max`, the project's lifted the site's limit | 2026-12-31 |
| Apache's line numbers are not converted to those of the project's `vhost.snippet.conf` | Apache names the directive, as for any vhost; depp says that the number is one of the rejected file | 2026-12-31 |
| The comment of the account is the only record of a site's user | The `Define DEPP_USER` in the vhost was a second one, and hosts of 0.0.1 needed a third way. Lost: a site that shared its user and then names another is no longer refused; UPGRADING.md says how to move it | 2026-12-31 |
| No HSTS by default | The maintainer's choice. Browsers keep it for months, also after a site goes back to HTTP | 2026-12-31 |
| The vhost has one short comment per setting, the same in the template and on the host; longer reasons are in the docstrings of `test_apache_vhost_template.py` | The maintainer's choice: a reviewer reads what the administrator reads. Half of the file was comments for depp's developers | 2026-12-31 |
| `pyproject.toml` names the exact version of every package depp runs with | The maintainer's choice: the same depp must behave the same everywhere; two environments on one machine had Ansible 14.3 and 14.7. The Python Packaging Guide advises against it, for libraries' sake; depp is an application. The price: a security fix needs a new depp. No lock file: `pip` and `pipx` use one only if the user passes it | 2026-12-31 |
| Tab completion with argcomplete; depp ships no shell files and has no `depp completion` command | Debian's `pipx` depends on argcomplete, which brings the shell side: on 13 it is on for every program with argcomplete's marker. The README only links argcomplete's docs, as the setup differs between systems. A script made with shtab has to be generated again after each change of the CLI | 2027-01-01 |

## Pitfalls

- `provision` must run no module as the app's user (`become_user`), nor read or write in
  that home as root. A module that runs as that user loads Python code from its home, and
  Ansible believes the facts in its answer, such as which program `sudo` is: a hostile app
  becomes root. As root, a link or a pipe in that home leads to another file or to a hang.
- An editable install keeps the metadata of its last `pip install`: `depp docs` and
  `depp --version` are then older than the code. Test their shape, not their text.
- A command that prints much needs `SIGPIPE` at its default, or `| head` ends in a
  traceback, and UTF-8 set on stdout, or a Latin-1 locale does.
- `PYTHONWARNINGS` takes no category from an installed package (`Invalid -W option
  ignored`): Python reads it before it can import one. Filter by the message's start.
- A line that starts with `sudo:` need not be about a password (`sudo: unable to resolve
  host …`), and one that is may come from a `RUN` line of the local image build: look for
  the exact text, and only in tasks with `become`.
- Ansible exits at once when the locale in `LC_ALL` is not installed: a test sets
  `C.UTF-8`, which every machine has.
- `systemctl restart` runs the new unit's `ExecStop` with the files as they are then: a
  pod that `kube.yaml` no longer names runs on without its monitor, and holds the
  volumes. The deploy still looks fine.
- `subprocess.run()` kills its child 0.25 s after a Ctrl-C, too early for Ansible to
  stop its task. Ansible's own temp directory may survive any signal: it lies in
  depp's (`ANSIBLE_LOCAL_TEMP`), which depp deletes. A shell script starts background jobs with Ctrl-C
  ignored, and children inherit that: tests set the handler themselves.
- systemd takes a percentage in `MemorySwapMax` of the memory, not of the swap, and
  ignores an amount too large for it: write megabytes, with an upper bound.
- `systemctl daemon-reload` leaves a slice in use at its old limits until a unit in
  it starts (systemd 257).
- mod_proxy keeps one set of parameters per backend URL, that of the first
  `ProxyPass`; those of a later one are ignored. Its `max` counts per process, and
  HTTP/2 sends a whole page to one process.
- Apache only warns about an unknown `${VARIABLE}` and uses the text as it stands. A
  `Define` holds for the whole server, also when it is inside a `<VirtualHost>`:
  depp ends its vhost with `UnDefine`.
- `getent passwd` lists an account twice that is local and in LDAP, and Ansible's
  `getent` then returns a list of lists for it: ask for `service: files`.

- PyYAML takes the last of two equal keys without a word, Podman refuses the file:
  read `kube.yaml` with `_ManifestLoader`, also in tests that patch one.
- YAML reads `no` and `off` as false, and Podman starts a pod with such an update
  policy: compare annotations as strings, and never by whether they are true.
- `podman auto-update` restarts a unit that was stopped while it pulled: before
  working on volumes, stop the pod, then `podman-auto-update.service`, then the
  pod again (`stop_pod.yml`).
- `podman kube play` applies a Pod-wide `io.containers.autoupdate` to init
  containers too, and pulls a newer image at every start only for `:latest`.
- Ansible loads `host_vars/` and `group_vars/` from the inventory's directory:
  never write the inventory straight into a shared directory such as `/tmp`.
- Ansible ignores the quotes of a single string tagged `!unsafe`: `"0123456"`
  becomes a number, `"on"` a bool. Tag the mapping or the document instead.
- `until` with `retries: N` makes N + 1 tries, and `uri` waits 30 s per try by
  default: only a deadline bounds the time.
- `podman build --ignorefile` replaces the project's ignore files, also
  `<Containerfile>.containerignore`: take their lines over.
- `ansible.builtin.find` with `contains` matches from the start of each line,
  and fails on a file that is not in `encoding`.
- Docs and tests that follow a change in later commits break AGENTS.md's
  "in the commit of the change", and fixing it afterwards means rewriting the
  branch: write them with the change (the logging branch kept its history).
- `ansible.posix.synchronize` skips host-key checks unless `verify_host:
  true` and `use_ssh_args: true` are set (a test walks all playbooks).
- Ansible's `Display.display()` writes a message to `ANSIBLE_LOG_PATH` as
  passed, colour codes included: split screen and file with `screen_only`
  and `log_only`, as the callback does.
- Ansible reads `ANSIBLE_FORCE_COLOR`, never `FORCE_COLOR`; an Ansible run
  whose output depp parses (doctor's syntax check) sets it to `false`.
- pytest's capture is strict UTF-8 where the real stderr escapes: a test
  that prints a non-UTF-8 path needs a `backslashreplace` stream.
- `print()` is block-buffered on a pipe: flush before Ansible runs, or CI
  logs show depp's lines after Ansible's.
- Ansible's stderr may start with a dependency warning (cryptography's DSA
  deprecation): look for the `[ERROR]` line, not the first one.
- An early `ARG VERSION`/`ARG COMMIT` busts every later build layer per
  commit: declare them late (README says so).
- Ansible loads every `.py` in a callback directory: the callback has its own
  package, `depp/ansible_callback/`.
- Shared task files live in `depp/ansible_common/tasks/`, outside the
  `ansible_*/*.yml` glob that the tests syntax-check as playbooks.
- A task delegated to localhost reads `ansible_connection` from localhost:
  decide on the target, then delegate (`deploy.yml`, image transfer).
- Task names are templated for skipped tasks too, so a name may only use
  variables defined on every path, `--check` included.
- `community.general.apache2_module` runs `apache2ctl -M`, which parses the
  whole live Apache config: it fails on any broken site on the host.
- `backup: true` (copy, template) copies only when the content changes: a
  mode-only change reports changed without a `backup_file`.
- `exec` without `--` takes its first word as the command, so a leftover
  0.0.1 `depp exec deploy/depp.toml` runs that path and fails; with `--`,
  words before it are a usage error (they were dropped silently).
- A character in an aligned column must be East-Asian *narrow* or
  *neutral*: an *ambiguous* one (`…`, `·`, `—`, `→`) is drawn two columns
  wide in a CJK locale and shifts the columns after it. `✓`/`✗` and braille
  spinner frames are neutral; check with `unicodedata.east_asian_width`.
  depp's status markers and running-task placeholder are ASCII anyway: the
  same in every font and console.
- mod_md writes `pubcert.pem` in place (`md_chain_fsave`), not by a rename:
  wait for its content. A reload that finds a staged set incomplete makes
  mod_md discard it and request the certificate again (`AH10069`).
- `domains/<fqdn>/` exists before any certificate (`md.json`,
  `fallback-pubcert.pem`): only `pubcert.pem` means a served certificate.
- mod_md's notices (`AH10059`, `AH10064`) go to the main
  `/var/log/apache2/error.log`, not to the vhost's error log.
