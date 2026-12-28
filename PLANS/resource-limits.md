# Limit what one app can take from its host

Status: **in progress** · started 2026-12-28 · branch `resource-limits`

## Context

Several apps share a host, each with a Linux user of its own. Nothing limits what
one of them uses: an app that leaks memory, or a site that is hammered with
requests, can take the memory or all of Apache's threads, and every other site
goes down with it. A limit per app, on by default, keeps the damage in one place.

```toml
[limits]            # optional; applied by `depp provision`
memory = "50%"      # default; or "2G", "512M"; "100%" switches it off in effect
cpus = 1.5          # default: no cap
```


## Decisions

| Decision | Why |
| --- | --- |
| Limit the user's slice: `/etc/systemd/system/user-<uid>.slice.d/50-depp.conf` | One app is one user, so this covers the pod, podman and SSH sessions. It is root-owned: a compromised app cannot lift it (one that also breaks out of its container can get around it with a cron job, which Debian runs in cron's own unit; checked). Limits on depp's own unit would not work, as podman puts the containers outside it. |
| `MemoryMax`, no `MemoryHigh` | An app over the limit is killed and restarted by `restartPolicy`; throttled, it would hang. |
| Swap capped at half of the host's, a constant | Otherwise a leak fills the host's swap next. Written in megabytes: systemd takes a percentage in `MemorySwapMax` of the memory, not of the swap (measured with 257). |
| No default CPU cap | The kernel already shares CPU equally between users (weight 100 each); a cap only wastes idle CPU. |
| No process limit from depp | Debian already caps a user at 33 % of the host's tasks. |
| Names `memory` and `cpus` | The same as Compose and Kamal. |
| Apache `max=15 acquire=100` on depp's ProxyPass | About 90 of Debian's 150 threads per app; beyond that a 503. Measured: a wait of 10 ms refuses 9 of the 60 requests of one page over HTTP/2, one of 300 ms lets a flood of site A take site B down again. A project restates ProxyPass in `vhost.conf` to change it. |


## Steps

- [x] **Config** (~+45 Python): `LimitsConfig` and `parse_limits_config` in
  `inventory.py`, following `DeployConfig`/`parse_deploy_config`; passed on by
  `build_provisioning_inventory`; one line in the provisioning summary.
- [x] **Provision** (~+25 YAML, +10 template): new `user-slice.conf.j2`, installed
  after the user is created; then every run reloads systemd and starts a unit in
  the slice, as the reload alone leaves a running slice at its old limits. Pinned in
  `tests/expected/`. Must work in `--check`, where a new user has no uid yet.
- [x] **Status** (~+20 YAML): memory now, peak and limit, plus the number of OOM
  kills. Otherwise a killed app only shows up as an unexplained restart.
- [x] **Apache** (~+4): the cap in `apache-vhost.conf.j2` and the expected file.
  Reword `maintenance.html.j2` neutrally ("Back in a moment"), as overload now
  shows that page too.
- [x] **Docs**: README section on limits, including per-container
  `resources.limits` in `kube.yaml` (already works; use it so the app is killed
  before its database), and what is **not** covered: disk space (put `/home` on
  its own filesystem) and bandwidth. UPGRADING: an app using more than half the
  RAM must set `[limits]` before its next provision. AGENTS.md: depp now
  generates a third file. Example `kube.yaml` gets a limit on `app`.
- [ ] Merge review (with `/security-review`), backlog, plan file deleted.


**By hand and in CI:** nothing changes for `deploy`. Limits need root, so only
`provision` applies them. An older depp rejects a `depp.toml` with `[limits]`.

## Verification

- `tox`; the drop-in and the vhost are pinned in `tests/expected/`.
- In a Debian 13 container with systemd: the provisioning playbook on a new and an
  existing user, and with `--check`; `memory.max` of the user's slice changes
  without a reboot; an app over its limit is killed and `depp status` counts it.
- In the same container: Apache's defaults (150 workers, 25 threads per child);
  with a backend that sleeps and 300 parallel requests to site A, site B hangs
  before the change and answers after it; `vhost.conf` overrides the cap.
- On a real host (to the backlog's list): the limit after a reboot, and a second
  site that keeps answering while one app goes over its limit.
