# Fix the small findings of the 2026-12-28 review

Status: **in progress** · started 2026-12-29 · branch `small-findings`

## Context

The review of 2026-12-28 left eight small findings in the backlog. Six are fixed
here. Two stay there, as they need a real host: *Start after the network* (the
reboot test decides) and *Metadata service* (a wrong block can cut an app off from
DNS). For the second, README says what a pod can reach.

## Findings, measured

- **Cancelled deploy.** SIGTERM to depp leaves `/tmp/depp-vars-*` with all `.env`
  values, and the playbook carries on in the background: the job is cancelled, the
  deploy is not. Killing Ansible as well leaves its temporary files. Interrupting it
  (SIGINT) and waiting leaves nothing and takes 0.2 s.
- GitHub sends SIGINT to the step's shell only, SIGTERM after 7.5 s, and kills the
  process tree 2.5 s later. With `exec depp deploy`, depp is that process.

- **Renamed pod.** Worse than the review said: the deploy may succeed. systemd ends
  only the old pod's network process, which frees the port, and after 90 s Podman's
  monitor process. The old containers run on, on the same volumes.

## Decisions

| Decision | Why |
| --- | --- |
| SIGTERM stops depp like Ctrl-C: interrupt Ansible, wait 5 s at most, clean up, exit 143 | Finishing the deploy first would take longer than a CI waits, and the secrets would stay after all. As with Ctrl-C, the host may be left between two steps; the next deploy puts that right |
| Every deploy and rollback stops the pod right before it writes `kube.yaml`, the last file before the start | The unit stops what `kube.yaml` names at that moment. Costs under a second of downtime, and needs no comparison of old and new names. After the image is tagged, so that a missing one leaves the running release running |
| CI actions by tag (v7), not by commit, no Dependabot; `permissions: contents: read` | A pinned commit gets old unnoticed; with read-only rights a hijacked action can do little |
| "Removing an app" is a README section, not a command | Rare, done once per app, and it deletes data: worth reading each step |

## Steps

- [x] **Cancelled deploy** (~+25 Python): `runner.py`, `cli.main`; README "CI/CD",
  with `exec` in the example.
- [x] **Renamed pod** (~+20 YAML): `deploy.yml`, `restore_release.yml`.
- [ ] **Health gate** (1 line): 204, 303, 307 and 308 show a serving app as well.
- [ ] **CI workflow**: read-only permissions, checkout and setup-python v7.
- [ ] **README**: a superuser password through stdin instead of the command line; a
  key of its own for an app's CI job; which `X-Forwarded-For` entry to trust; the
  metadata service; removing an app, its limits included.
- [ ] Merge review, backlog, plan file deleted.

## Verification

- `tox`. A test that terminates a real `depp` process with a playbook running.
- Rename: a throwaway pod and unit with the real unit template: fails before the
  change, works after it; the same for putting a release back.
- "Removing an app" and the password through stdin: tried in a Debian 13 container
  and a throwaway container.
