# Fix what the code and security review of 2026-12-28 found

Status: **in progress** · started 2026-12-28 · branch `review-fixes`

## Context

A review of the whole code base, before per-app resource limits are built on it
(branch `resource-limits`, next). The base is sound: one Linux user per app,
rootless pods, loopback publishing, strict host keys, argument-list
subprocesses, 407 tests. The findings sit in the gaps between those pieces.
All high and medium ones are fixed here; the small ones go to the backlog.

## Review findings

"Checked" means confirmed against the installed Ansible 2.21 / Podman / systemd
or by running it. "Read" means it follows from depp's code and still needs a
failing test first.

### High

| # | Finding | Where | Basis |
| --- | --- | --- | --- |
| H1 | **Local code execution through `/tmp`.** The inventory is written directly into `/tmp`. Ansible also loads `group_vars/` and `host_vars/` from the inventory's directory, and these outrank depp's values. Any local user can create `/tmp/host_vars/<fqdn>.yml` and run code as the operator. Matters on shared machines and CI runners. | `runner.py:119` | Checked (Ansible source) |
| H2 | **Template injection.** Only `.env` and build args are marked `!unsafe`. `health_path`, `containerfile`, `contact_email`, `certificate_authority`, `DEPP_ACTOR` and `--to` are rendered as Jinja, so `{{ lookup('pipe', …) }}` runs on the control node. Worst case: `DEPP_ACTOR` set from a CI user's display name. | `runner.py:104-135`, `inventory.py:569-604` | Checked (ran it for extra vars) |
| H3 | **`depp rollback` after `deploy --no-rollback` restores the wrong release.** The failed release is never recorded, but rollback assumes the newest recorded one is running and skips it. The last good release is unreachable, even with `--to`. README promises the opposite. | `rollback.yml:26-30`, `rollback_failed_release.yml:27` | Read |

### Medium

| # | Finding | Where |
| --- | --- | --- |
| M1 | **Same commit, different image: rollback restores the broken image.** The `<sha>` tag moves to the new image before the health gate. Happens with a newer base image, changed build args in an external config dir, or a CI build without cache. The old image also loses its tag and is never pruned (disk leak). | `deploy.yml:273-307`, `restore_release.yml:44` |
| M2 | **`.env` and `backups/` can end up in the image.** With `COPY . .` and no `.containerignore`, secrets and database dumps are baked in. depp neither prevents nor mentions it at deploy time. | no check in `depp/` |
| M3 | **`[host] user` can take over an existing account.** Naming an admin's account, or `root`, locks its password, changes its home and authorizes the depp key. | `provision.yml:134-156` |
| M4 | **Restore is refused when the app is down**, which is when it is needed: the forced safety backup requires a running pod. Neither step uses the pod; volumes are read on the host. | `backup.yml:44`, `restore.yml:48`, `cli.py:917` |
| M5 | **Two apps with the same `loopback_port`:** provisioning the second one makes its domain serve the first app. | `provision.yml` |
| M6 | **`deploy --connection local` deletes all unused images** of the developer's own Podman storage. | `deploy.yml:301` |
| M7 | **`health_timeout` is not a limit.** An app that accepts connections but hangs takes up to 8 minutes instead of 30 s (15 tries of 30 s each). | `restart_and_check.yml:22-31` |
| M8 | **`provision` does not install rsync**, so on a minimal host the first deploy fails after the full build. | `provision.yml:69` |
| M9 | **Third-party images are never updated.** `caddy:2-alpine`, `postgres:18-alpine` and the build's base image stay at the version first pulled, without security fixes. | build args, `kube.yaml` tags |

### Small (to the backlog)

- A renamed pod in `kube.yaml` makes every deploy fail: the stop step reads the
  new file, so the old pod keeps the port.
- `network-online.target` does not exist for user units, so the pod may start
  before the network at boot. A reboot test on a real host decides the fix.
- The health gate rejects 204, 303, 307 and 308.
- CI workflow: no `permissions:` block, actions pinned by tag.
- README: the `createsuperuser` example puts a password on the command line; one
  SSH key for all apps is risky in CI; only the last `X-Forwarded-For` entry is
  trustworthy.
- Pods can reach a cloud provider's metadata service (169.254.169.254).

## Steps

One commit per item, with its test, README and UPGRADING text.

- [x] **H1 + H2, `runner.py`** (~+20 net). Write the inventory and the extra vars
  into one private `TemporaryDirectory` (0700). Mark every string value
  `!unsafe` there with a small recursive helper, using the existing `Unsafe`
  dumper; pass extra vars as `-e @file`, which keeps their precedence. The two
  `Unsafe(...)` calls in `cli.py:588` and `inventory.py:578` go away.
  `release_actor()` collapses line breaks.
- [x] **H3** (~+15 YAML). A kept failed release leaves a marker file in
  `~/config/<app>/`. While it exists, `rollback.yml` treats all recorded
  releases as earlier ones, and `status.yml` names the failed version.
  `record_release.yml` and `restore_release.yml` remove it.
- [x] **M1** (~+10 YAML). Host tag and release name become
  `<version>-<image id, 12 chars>`. Prefix matching with `--to <sha>` and
  existing releases keep working. A second prune removes untagged leftovers.
- [x] **M2** (~+20 Python). For a config dir inside the project, depp builds with
  its own `--ignorefile`: the project's ignore file plus the config dir's `.env`
  and `backups/`. Other files there stay usable in the build.
- [x] **M3** (~+12 YAML). Refuse an existing account whose comment is not
  `Deployment user for <fqdn>` (written since the first release). The error
  names the `usermod -c` command that adopts an account on purpose.
- [x] **M4** (~−15 YAML). Drop both pod checks; fail only on a missing volume.
- [x] **M5** (~+12 YAML). `find … contains` for the same
  `Define DEPP_LOOPBACK_PORT` in another vhost, then stop and name that file.
- [x] **M6, M8** (one line each).
- [x] **M7** (~+5 YAML). A deadline set before the loop ends the polling; 10 s per
  request.
- [ ] **M9** (README only). How to refresh both kinds of image today
  (`podman pull`, `depp exec --host -- podman pull …`, `depp restart`). A
  `deploy --pull` option goes to the backlog as an idea.
- [ ] Merge review, small findings into the backlog, plan file deleted. The
  maintainer runs the fast-forward merge.

## Decisions

| Decision | Why |
| --- | --- |
| Every string depp hands to Ansible is `!unsafe`, marked in one place in `runner.py` | Nothing depp passes is meant as a template. Marking single values, as before, missed most of them, and the next new key would be missed too |
| Extra vars go through `-e @file` | JSON on the command line cannot carry the tag; moved into the inventory they would lose against the play vars that hold their defaults |
| A marker file for a kept failed release, not a release entry | Recorded as a release, the next automatic rollback would put the broken one back |
| The image ID is part of the release name | A commit does not identify an image: base image, build args and cache differ. With the ID, every existing rule (tag, retention, rollback) works unchanged |

## By hand and in CI/CD

No new option, prompt or config key. New refusals (existing account, shared
port) stop `provision` with an error that names the fix, exit status 1.

## Verification

- `tox` on every supported Python; a failing test first for H1 to H3 and M1.
- M2: a real `podman build` with `COPY . .` holds neither `.env` nor `backups/`.
- On a disposable Debian 13 host: a broken release with `--no-rollback`, then
  `depp rollback`; `depp restore` with the app stopped. Goes to the backlog's
  real-host list.
