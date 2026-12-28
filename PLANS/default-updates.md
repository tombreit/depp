# Update suitable containers every night by default

Status: **in progress** · started 2026-12-29 · branch `default-updates`

## Context

Podman updates a container's image at night only when `kube.yaml` opts it in with
`io.containers.autoupdate/<container>: registry`. Existing projects do not have the
annotation, and nobody notices: their Caddy stays at the version first pulled. The
update becomes the default for images that are suitable for it, and the annotation
the way out.

Not every image is suitable. Meilisearch refuses to start when its version differs
from the database's, even by a patch release (read in its current source), and
Podman does not undo such an update, because the pod itself starts. So depp gets a
short list of images known to be safe.

## Decisions

| Decision | Why |
| --- | --- |
| A built-in list: Caddy, nginx, Node, Python and Debian from Docker Hub's official images, when the tag starts with a version (`caddy:2-alpine`, `node:24-trixie-slim`, `debian:13-slim`) | An image nobody has checked can't take a site down at night. `latest`, `alpine` or no tag can jump to a new major version. |
| PostgreSQL too, when the tag names version and system: `postgres:18-alpine`, `postgres:18-trixie`, not `postgres:18` | Minor releases leave the data directory unchanged, and the project recommends them. Plain `18` can move to a new Debian release, whose changed sorting can break text indexes. |
| Not in the list: Meilisearch (see above); Redis, Valkey, MariaDB (no clear official statement found). They opt in by annotation | The list can grow once an image is checked. |
| depp sets the policy in the systemd unit it generates: `podman kube play --annotation io.containers.autoupdate/<container>=registry` | `kube.yaml` stays unchanged. Podman 5.4.2 merges the option into the Pod's annotations before it reads the policy (read in its source). |
| `kube.yaml` wins: with a policy there, for the container or the whole Pod, depp adds nothing. `io.containers.autoupdate/<container>: disabled` opts out | Podman's own switch, no new config key. depp must check this itself, because in Podman the option would beat `kube.yaml`. |
| The deployment summary also names the public images that are **not** updated | Otherwise nobody notices that Meilisearch, `postgres:18` or `caddy:latest` stay old. It is a line, not a warning: this can be on purpose. |
| Not with `--connection local` | As today: the timer there is yours. |
| Base images in a `Containerfile` stay as they are | Every `depp deploy` already rebuilds on the current one. |

When one of these images is new, the whole pod restarts at night, including a
database in it. depp's health check does not run then (known limit, documented).

## Steps

Each step is one commit, with its tests and docs.

- [ ] **Plan**: `PLANS/default-updates.md`, first commit.
- [ ] **Example** (1 line): mount the PostgreSQL 18 volume at `/var/lib/postgresql`.
  At `/var/lib/postgresql/data`, as now, the image's start script stops with an
  error, also with an empty volume (read, not run yet). First reproduce it with a
  throwaway pod. If it does start that way, the step is dropped.
- [ ] **Default updates** (~+35 Python, +4 template, +2 YAML)
  - `depp/manifest.py`: the list as one pattern for the full image name; a function
    next to `auto_updated_containers` that returns the matching regular containers
    without a policy of their own; one for the public images left out.
  - `depp/cli.py`, `run_deployment`: add them to the existing `auto_update` list, so
    that the summary line and the timer work as now; pass them to the playbook as an
    extra var; add the line for those left out:

    ```
    Updates:    caddy, db (nightly, by Podman)
    No updates: search (README, "Updating base and sidecar images")
    ```
  - `depp/ansible_deploy/templates/kube-pod.service.j2`: one `--annotation` line per
    container. Container names are validated DNS labels, so they are safe there. A
    project without such an image gets the same unit as before
    (`tests/expected/kube-pod.legacy.service` stays unchanged).
  - UPGRADING, under "Breaking": from the next deploy on, these containers are updated
    at night and the pod restarts for it; how to opt out. The unreleased entries
    about annotations are adjusted.
  - README, "Updating base and sidecar images": the list, how to opt out and in, why
    `latest` and plain `postgres:18` are left out, and why Meilisearch should not
    simply be opted in. The annotation goes from the README's and the example's
    `kube.yaml`, as it is no longer needed.
- [ ] **Merge review**: `/code-review`, `tox`. In the backlog: the decision "the
  annotation is the opt-in" is replaced, the reasons for the list are kept, the host
  check is extended. Plan file deleted.

**By hand and in CI:** no new option, no prompt, same exit status.

## Verification

- **Tests:** each image of the list with a version tag; `latest`, no tag, digest,
  short name (`caddy:2`), other registry, `postgres:18` and Meilisearch are left out;
  `disabled` and an own policy, for the container and for the whole Pod; init
  containers; `--connection local`. The rendered unit with and without defaults.
- **On this machine** (Podman 5.8, throwaway pods and unit, removed afterwards): the
  containers get the label `io.containers.autoupdate=registry` from the generated
  unit, one with `disabled` does not, and `podman auto-update --dry-run` lists them.
  Only the dry run, so none of your containers change.
- **The example's database** starts, keeps its data over a restart of the pod, and
  stops cleanly.
- **On a real Debian 13 host** (to the backlog's list): deploy a project without annotations, then
  `depp exec --host -- podman auto-update --dry-run` lists its Caddy.
