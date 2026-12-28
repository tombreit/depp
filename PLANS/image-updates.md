# Keep base and sidecar images up to date (issue #9)

Status: **in progress** · started 2026-12-28 · branch `image-updates`

## Context

A deploy never renews public images: Podman pulls a tag like `caddy:2-alpine` or
`python:3.13-slim` only when it is missing. Hosts and builds stay on the version
first pulled and miss security fixes. Podman's own fix, `podman auto-update`,
fails on every pod depp deploys, because the unit does not tell Podman its name.

After this branch, both kinds of image stay current:

| Image | Renewed by |
| --- | --- |
| Public image in `kube.yaml` (Caddy, PostgreSQL, Node) | Podman's nightly timer, for containers that opt in with an annotation |
| Base image in the `Containerfile` | every `depp deploy` |

## Decisions

| Decision | Why |
| --- | --- |
| `depp deploy` enables `podman-auto-update.timer` when `kube.yaml` has the annotation (the maintainer's choice) | The annotation is the opt-in, so no step is left to forget. It is a user unit: no root, same in CI. Not with `--connection local`, where the timer is the operator's. depp never disables it: without annotated containers it updates nothing. |
| Every build uses `--pull=newer` (the maintainer's choice) | Docker, Compose and Kamal need a flag for this, but an empty CI runner already builds this way, so by hand and in CI now match. If the registry can't be reached, Podman uses the local image. The health check and rollback catch a bad base image. |
| depp rejects two annotations that Podman gets wrong without a clear error | Read in Podman 5.4.2's source: a misspelled container name is ignored silently, and a pod-wide `registry` also covers the app's own `localhost/` image, whose check then fails every night. |
| No new config key and no new command | The annotation is Podman's own and also works outside depp. |
| **Limit, documented only:** depp's health check does not run after a nightly update | Podman goes back to the old image only if the unit fails to start, and depp's unit counts as started once `podman kube play` returns. `io.containers.sdnotify/<container>: healthy` with a `livenessProbe` makes a broken app fail the start (tried with Podman 5.8), but a failed start stops the pod for good, also at boot, when an app is only slow; Podman's page does not list the value, and its own test of it is partly disabled for a race. Backlog. |
| depp keeps its own unit instead of a Quadlet `.kube` file | Podman recommends Quadlet, whose generator writes the same `PODMAN_SYSTEMD_UNIT=%n`. For updates it changes nothing: a crash-looping app counts as started there too (tried). It would move the unit and every release snapshot. Backlog. |

## Steps

Each step is one commit, with its tests, README and UPGRADING text.

- [x] **Plan**: `PLANS/image-updates.md`, first commit. The `--pull` idea moves
  from the backlog into it.
- [x] **Unit** (~+4 lines): `Environment=PODMAN_SYSTEMD_UNIT=%n` in
  `depp/ansible_deploy/templates/kube-pod.service.j2` and in
  `tests/expected/kube-pod.legacy.service`. UPGRADING: the next deploy writes the
  line. The drop-in workaround from the issue can go. Rolling back to an older
  release drops the line until the next deploy.
- [x] **Annotation check** (~+30 Python): `inspect_kube_manifest` in
  `depp/manifest.py` reads `io.containers.autoupdate` and
  `io.containers.autoupdate/<container>` from the Pod's annotations. A new
  `ManifestInfo.auto_update` lists the containers covered. A `ManifestError`
  names the fix for the two traps above. `depp doctor` reports them too, as it
  already runs the same validation.
- [x] **Timer** (~+12 YAML, +5 Python): `run_deployment` in `depp/cli.py` passes
  `auto_update` as an extra var and adds a line to the deployment summary
  ("Auto-update: caddy (nightly)"). After the health check and the release
  record, `deploy.yml` enables and starts the user timer with
  `ansible.builtin.systemd_service`.
- [x] **Base image** (~+3 YAML): `--pull=newer` in the build's `extra_args` in
  `deploy.yml`. UPGRADING: the first deploy may rebuild everything and transfer
  more; to hold a version, name an exact tag or digest in `FROM`.
- [x] **README**: rewrite "Updating base and sidecar images":
  - the annotation, when updates run (around midnight, each one restarts the
    pod), how to run one now, and the health check limit
  - the manual way, for those who don't want unattended updates
  - the pattern from the comment on the issue: run the official runtime image
    and let an init container copy the code out of the app's image

  The README example and `examples/wagtail-postgres` get the annotation for
  Caddy only. A database restart should stay a decision: whether
  `podman kube down` stops PostgreSQL cleanly is still open in the backlog.
- [ ] **Merge review**: `/code-review`, `tox`, leftovers to the backlog, plan file
  deleted. Then the maintainer merges and closes the issue.

**By hand and in CI:** no prompt and no new option. A CI runner with cached image
storage now gets current base images too.

## Verification

**Tests**
- Manifest: a named container, pod-wide, a misspelled name, a pod-wide `registry`
  with the app's own image, and no annotation at all.
- Deploy: the timer task runs only with the annotation and never with
  `--connection local`; the build arguments contain `--pull=newer`.
- The existing test that checks the example's `kube.yaml` still passes.

**On this machine**
- Builds with `--pull=newer` and a base image that is there locally (done, Podman
  5.8): with the connection refused or no DNS they succeed in under a second, with
  a registry that never answers after 30 s.
- `systemd-analyze --user verify` on the generated unit.
- A throwaway pod and user unit, removed afterwards: `podman auto-update
  --dry-run` must list it. Only the dry run, so no other container changes.

**On a Debian 13 host** (goes to the backlog's host list)
- Deploy with the annotation: the timer is enabled, and
  `podman auto-update --dry-run` lists the container.
- Put an older image in place and start `podman-auto-update.service`: the pod
  comes back on the new image, and the app's own image is still there. The issue
  tested the update itself with the drop-in, but not the init container pattern.
