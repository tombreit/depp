# depp

An opinionated rootless Podman provisioning and deployment tool for
containerized projects.

## Overview

Deploy Git-backed, locally built container images in isolated rootless Podman
pods on remote hosts using Ansible. Images are pushed directly to the target
host, so no registry is required. The pod is defined as a Kubernetes Pod
manifest (`kube.yaml`) and run via `podman kube play`. depp generates the
systemd service unit from a bundled template.

### Highlights

- Rootless podman pods via `podman kube play` (systemd-native)
- Developer-authored `kube.yaml` — depp generates the service unit
- Direct image transfer, no container registry needed
- `.env` files for secrets, rendered into a Kubernetes ConfigMap at runtime
- Framework-agnostic application image built from the local project
- Project pod serves plain HTTP on the port named `http` in `kube.yaml`, directly
  or through a Caddy sidecar; host Apache terminates TLS
- Per-project Apache directives (IP allow-lists, HSTS, WebSockets) via an
  optional `depp/vhost.snippet.conf`
- Systemd integration via a generated service unit
- A memory limit per app, so that one app cannot take the host from the others
- Backup and restore of named podman volumes

## Quick Start

### 1. Install depp

Requires Python 3.13 to 3.15 and Podman.

depp is not on PyPI: `pip install depp` installs another project of that name.
Install it from GitHub with `pipx`:

```bash
pipx install "git+https://github.com/tombreit/depp.git"
```

or with `pip`, in a virtual environment of its own, as depp brings exact versions
of its Python packages:

```bash
pip install "git+https://github.com/tombreit/depp.git"
```

Both install the `main` branch. For a
[tagged release](https://github.com/tombreit/depp/tags), append `@<tag>` to the
address.

To work on depp itself, see [Development](#development).

depp depends on the batteries-included Ansible community package, which
supplies `ansible-core` and the collections used by the bundled playbooks.
Installation is larger than an `ansible-core`-only setup, but commands never
download Galaxy collections at runtime. depp uses only that Ansible and those
collections: another `ansible-playbook` on `PATH`, `~/.ansible/collections` and
`ANSIBLE_COLLECTIONS_PATH` have no effect on it. No `kubectl` is required; the env
ConfigMap is rendered in pure Python.

#### Version numbers

depp uses calendar versioning, derived from the git tag at build time. Check
what is installed with:

```bash
depp --version
```

A tagged release reports the tag alone, for example `depp 26.9.12`. Any other
build appends where it came from, so `depp 26.9.12.1.dev3+gabc1234.d20260915`
reads as:

| Part | Meaning |
| --- | --- |
| `26.9.12` | last tag, cut 2026-09-12 |
| `.1` | second release cut that day |
| `.dev3` | 3 commits after that tag |
| `+gabc1234` | built from commit `abc1234` |
| `.d20260915` | built from a tree with uncommitted changes |

### 2. Create deployment files

Everything depp needs lives in one directory, the config dir: by convention
`depp/` inside the project, so depp does not creep into the project it ships:

```txt
myproject/
  Containerfile
  .containerignore  # /depp: keeps .env out of the image
  depp/
    depp.toml           # deployment configuration (this is what depp reads)
    kube.yaml           # pod definition (dev + production)
    .env                # optional secrets (gitignored)
    vhost.snippet.conf  # optional Apache directives for this project
```

The directory may also live outside the project, in a configuration
repository for example; see [Project Layout](#project-layout).

### 3. Create `depp.toml`

```toml
[app]
# Required project slug; also the default image name.
name = "myapp"
# Required: the build context, relative to this file or absolute. A depp/
# inside the project sets "..".
project_root = ".."
# image_name = "myapp"
# containerfile = "Dockerfile"  # Defaults to Containerfile.

[host]
# Required hostname: the Apache vhost, the certificate, the SSH target.
fqdn = "myapp.example.com"
# Optional. The pod's port on the host's 127.0.0.1, where Apache reaches it.
# depp computes a number from the fqdn, from 20000 to 29999. After a change, run
# depp provision and depp deploy.
# pod_host_port = 8100
# Optional. The Linux account depp creates and deploys as; defaults to fqdn.
# user = "myapp"
# server_aliases = ["www.myapp.example.com"]

[acme]
contact_email = "admin@example.com"  # Required for Apache mod_md.
# Defaults to Let's Encrypt staging.
certificate_authority = "https://acme-staging-v02.api.letsencrypt.org/directory"
# Secret; prefer the operator config instead of committing it here.
# external_account_binding = "kid hmac"

# Optional. What the app may take from the host, see "Limits".
# [limits]
# memory = "50%"  # The default. Or an amount: "512M", "2G".
# cpus = 1.5      # Default: no cap.

# Optional. Values for the image build, see "Build args" below.
# [build.args]
# SITE_URL = "https://myapp.example.com"
```

There is no `[backup]` section: depp backs up every volume your `kube.yaml`
declares (see [Backups](#depp-backup)).

#### Build args

`[build.args]` hands per-deployment values to the image build: each entry
becomes `podman build --build-arg NAME=value`, and the `Containerfile` reads it
with `ARG NAME`. Use it for what has to be rendered at build time, such as
documentation or assets that show the site's URL, so that the same project can
be built for another deployment from that deployment's `depp.toml`. Names match
`[A-Za-z_][A-Za-z0-9_]*`, values are strings and arrive exactly as written,
`{{` and quotes included. `VERSION` and `COMMIT` are reserved: depp sets them
itself. Names starting with `DEPP_` are reserved for build args depp may set in
the future. The deployment summary lists the build args before the build starts.

Declare each `ARG` as late in the `Containerfile` as you can: a changed value
rebuilds only the steps after its `ARG`, not the ones before.

**Build args are not secret.** They stay readable in the image's history
(`podman history --no-trunc`), and the image is copied to the host. Secrets
belong in `depp/.env`, which reaches the pod only at runtime, as a ConfigMap.

depp loads this file into one immutable validated configuration model before a
command runs. Required tables, field types, paths, names, ports, health
settings, ACME email and URL values, and server aliases therefore fail with a
configuration error before Ansible starts. Defaults such as `image_name`,
`containerfile`, and health settings are resolved once and shared by summaries
and every inventory builder.

depp runs one app per Linux user. By default that user *is* the `fqdn`, which
keeps every name on the host (user, home, vhost, logs) derivable from one
value — but `useradd` caps names at 32 characters, so the fqdn inherits that
cap. Set `[host] user` to name the account yourself; the fqdn may then be any
lowercase DNS name up to 253 characters. Choose the user before the first
`depp provision`: depp records which account it provisioned for a host and
refuses to create a second one (see
[Changing the deployment user](#changing-the-deployment-user)). App and image
names must be lowercase DNS labels.

### Serving additional hostnames

`[host] fqdn` is the name depp provisions, gets a certificate for, and deploys as.
`StrictHostCheck On` means Apache answers **only** that name — any other `Host:`
gets a 403. If a friendlier public name should reach the app, list it under
`server_aliases`:

```toml
[host]
fqdn = "myapp.apps.example.com"
server_aliases = ["myapp.example.com"]
```

depp then emits `ServerAlias` in both vhosts. The plain-HTTP redirect preserves
the requested hostname instead of bouncing visitors onto `fqdn`.

Two things worth knowing:

- **Aliases are not added to the certificate.** The managed domain pins
  `MDMembers manual`, so mod_md requests a cert for `fqdn` only. This is
  deliberate: an alias normally points at an upstream TLS-terminating proxy, so
  its DNS does not resolve to this host. ACME validation would therefore fail.
- **The upstream must preserve the Host header.** If another proxy fronts the
  alias, it must use `ProxyPreserveHost On` instead of issuing a redirect.

### 4. Provision the host

This one-time operation needs sudo on the remote host:

```bash
depp provision            # reads ./depp/depp.toml; -c names another config dir
depp provision --check
depp provision -K         # --ask-become-pass: sudo on the host needs a password
```

Without `-K, --ask-become-pass`, provisioning a host whose sudo needs a password
stops at the first task and says so. To run unattended there, set
`ANSIBLE_BECOME_PASSWORD_FILE` to a file that holds the password, mode `600`.

Every command takes `-c CONFIG_DIR` for a config dir elsewhere
(`depp provision -c ~/configs/myapp`).

SSH host keys are verified strictly by default. Before the first depp
connection, connect with `ssh` and verify the host key through your normal
trusted channel, or use `--host-key-policy accept-new` for explicit
trust-on-first-use. The latter records the first key and rejects later changes.
`--host-key-policy insecure` disables verification and should be reserved for
disposable test systems.

Provisioning authorizes a dedicated key, `~/.ssh/id_ed25519.depp` (generated
if missing), for the deployment user; every other command logs in with it. Set
`DEPP_SSH_KEY` to use a different file, for example a key a CI job wrote from
a secret. When the key file exists, depp offers only that key
(`IdentitiesOnly=yes`), so a full ssh-agent cannot exhaust the server's
`MaxAuthTries`; when it does not, ssh falls back to the agent.

### 5. Deploy your application

```bash
depp doctor
depp deploy
depp deploy --check
depp deploy -v
```

Repeat step 5 for updates.

`depp deploy --check` changes nothing on the host, but it builds the image
locally: a failing step in the Containerfile, or an image built for another
CPU architecture than the host's, stops the check, not the real deploy. It also
reports when the host already has the built image, so the real deploy would
skip the transfer.

Deployments require a valid Git HEAD and a clean working tree. Clean releases
use the full commit SHA as their version. `--yes` skips confirmation
only; it does not bypass this provenance check. For deliberate local testing,
`--allow-dirty` permits uncommitted source and assigns a unique
`<commit>-dirty-<id>` tag that cannot be confused with the clean commit.

The initial public scope is locally built project images. Direct deployment of
stock third-party images without a local build project is not supported yet.

## Architecture

```txt
Internet → Apache (host, TLS) → 127.0.0.1:<pod_host_port> → pod: port `http` (App, or Caddy → App)
```

- **Apache**: Handles external traffic, TLS termination, and any per-project
  access rules (on host). Project directives come from `depp/vhost.snippet.conf`.
- **Pod**: Serves plain HTTP on its port `http`. An app that serves its own
  static files (a Go binary, Django with WhiteNoise) needs no sidecar; an app
  that wants a static-file server or several backends puts a Caddy container
  in front, as the bundled example does.
- Deployments use dedicated non-privileged users; provisioning uses `become: true`.

Multiple apps per host via distinct users/ports.

## Project Layout

depp reads one directory, the **config dir**: the one that holds `depp.toml`.
`kube.yaml`, the optional `.env` and `vhost.snippet.conf`, and local backups
(`backups/`) live next to it. `depp.toml` says **where** the app runs: the host and
its user, the certificate, the limits, and what to build. `kube.yaml` says **what** runs:
the containers, their volumes and the port named `http`.

The file names are fixed; where the directory lives is up to you:

| Config dir | `project_root` |
| --- | --- |
| `<project>/depp/` (the convention) | `".."` |
| elsewhere, e.g. a configuration repository | the project: absolute, or relative to the config dir |

`project_root`, the container build context, is required: no directory name
is special. It must not be the config dir itself, so `depp.toml` cannot sit
at the project root: its `.env` and `backups/` would go into the image, and
a `.env` there is often the development one.

One config dir is one deployed instance. A staging and a production
deployment of the same project are two config dirs (`depp/staging/`,
`depp/production/`, each with `project_root = "../.."`), named with `-c`.

depp never passes the `.env` and `backups/` next to a `depp.toml` to the image
build, whatever the project's ignore file says: a `COPY . .` would otherwise
bake them into a layer. That holds for every config dir in the project, not only
the one deployed, and for everything below the project's `depp/`. Keep the rest
of the config dir out as well with a `.containerignore`, which also covers a
`podman build` by hand, and its secrets and backups out of git:

```txt
# .containerignore
.git
/depp

# .gitignore
/depp/.env
/depp/backups/
```

### `kube.yaml` (dev + production)

A standard Kubernetes Pod manifest. The same file is used locally (with
`podman kube play --publish`) and in production (managed by the generated
service unit). Example:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: myapp
spec:
  restartPolicy: Always
  containers:
    - name: caddy
      image: docker.io/library/caddy:2-alpine
      ports:
        # Required. Without a Caddy, it belongs to the app container.
        - name: http
          containerPort: 80
      volumeMounts:
        - name: private
          mountPath: /app/data/private
        - name: media
          mountPath: /app/data/media
    - name: app
      image: localhost/myapp:latest
      envFrom:
        # Injects every key from your .env file. The ConfigMap is named
        # "<image_name>-config" (image_name defaults to the app name) and is
        # Generated from depp/.env; reference it to receive the values.
        - configMapRef:
            name: myapp-config
      volumeMounts:
        - name: private
          mountPath: /app/data/private
        - name: media
          mountPath: /app/data/media
  volumes:
    - name: private
      persistentVolumeClaim:
        claimName: myapp-private
    - name: media
      persistentVolumeClaim:
        claimName: myapp-media
```

**The port named `http` is the one depp publishes** for Apache, on
`127.0.0.1:<pod_host_port>`. There is no default: write the port that the container
listens on. An unprivileged one, such as 8000, lets a non-root container serve
without a sysctl or an added capability. Other ports may be declared under other
names; depp does not publish them.

WebSockets use that port too, with a line in `vhost.snippet.conf`. An app that speaks
something else than plain HTTP, such as FastCGI, needs a Caddy in front. depp cannot
deploy a pod without a web server, for example one with only a worker.

**Volume setup and naming are entirely up to you, the app author** — declare
whatever volumes your app needs in `kube.yaml`. `kube.yaml` is depp's single
source of truth for volumes: it pre-creates every `persistentVolumeClaim` you
declare (reading the `claimName`s from the manifest) on deploy, and backs up the
same set (see [Backups](#depp-backup)). There is no separate volume list to keep
in sync. The `.env` file is rendered into the `myapp-config` ConfigMap and
injected into the containers that reference it with `envFrom` (see above).

depp intentionally supports a small, predictable dotenv subset: one
`KEY=value` assignment per line, blank lines, `#` comment lines, and one
optional layer of matching single or double quotes around a value. Values may
contain additional `=` characters. Variable names must contain only letters,
digits, `.`, `_`, or `-`. Malformed lines, duplicate names, unmatched quotes,
empty files, and non-UTF-8 input abort deployment with the offending line
number instead of being silently ignored. Because this file normally contains
secrets, keep it out of version control and restrict it with `chmod 600`.

### Deployment preflight

Before invoking Ansible, depp validates the local deployment inputs:

- `containerfile` must be a relative path to an existing regular file inside
  `project_root`; it defaults to `Containerfile`.
- `kube.yaml` must be valid UTF-8 YAML containing exactly one Pod, and no
  mapping may have the same key twice.
- The Pod needs a valid name and at least one regular container. Container,
  volume, PVC, and ConfigMap names must use lowercase Kubernetes name syntax.
- Container and volume names must be unique, and every `volumeMount` must refer
  to a declared volume.
- No container may declare a `hostPort`: depp publishes the pod on
  `127.0.0.1:<pod_host_port>` so that Apache stays the only entry point, and a
  `hostPort` would bind on all interfaces and bypass it (and TLS).
- Exactly one regular container must have a port named `http`, with its number in
  `containerPort`.
- A regular or init container must reference
  `localhost/<image_name>:latest`, the image built by depp.
- An `io.containers.autoupdate/<container>` annotation must name a container of
  the Pod, and `registry` needs an image whose name starts with its registry, so
  not the one built by depp (see
  [Updating base and sidecar images](#updating-base-and-sidecar-images)).
- When `depp/.env` exists, a regular or init container must reference the
  generated `<image_name>-config` ConfigMap. Referencing that generated
  ConfigMap without an env file is also rejected.

depp cannot check beforehand that the container really listens on its port `http`,
on all addresses of the pod and not only on `127.0.0.1`. When it does not, nothing
answers after the start, and the deploy fails its health check.

### HTTP probe requirement

When `depp/kube.yaml` defines a Kubernetes `httpGet` readiness or liveness
probe, Podman translates that probe into a `curl` command executed inside the
probed container. The container image must therefore include `curl`; otherwise
every probe fails with `curl: not found`, and a liveness probe can repeatedly
restart an otherwise healthy container.

This does not apply to depp's post-deploy health gate described below. That
check runs on the host, through the same port as Apache, and does not require
`curl` in the application image.

## What depp does

### `depp deploy`

1. Reads the full Git commit SHA and rejects uncommitted source unless
  `--allow-dirty` is explicit
2. Builds the container image locally with `podman build`, using the configured
  `containerfile` or the default `Containerfile`, on the
  [current base image](#updating-base-and-sidecar-images). Passes the build args
  `VERSION` (the SHA, plus `-dirty-<id>` with `--allow-dirty`)
  and `COMMIT` (the SHA). `.git` is not in the build context, so a Containerfile
  that wants to know what it was built from declares `ARG VERSION` and
  `ARG COMMIT`. Do not use those two names for anything else: depp overrides
  them. Declare them as late as possible, just before the `LABEL` or `ENV`
  that uses them: their value changes with every commit, so every layer after
  the `ARG` is rebuilt (and transferred) on every deploy. Every entry of
  `[build.args]` follows as one more `--build-arg` (see
  [Build args](#build-args)). The deploy stops here if the image's CPU
  architecture differs from the host's (an arm64 laptop building for an amd64
  server).
3. Saves it as an OCI archive (`.tar`) — unless the host already has an
   image with the same ID, for example after a change to only `kube.yaml` or
   `.env`; then this step, the transfer and the load are skipped
4. Transfers it to the remote host (rsync). The host keeps the last archive
   as `~/.cache/depp/<image_name>.tar`, so the next transfer sends only what
   changed — typically the application layers, not the base image
5. Ensures the named volumes declared in `kube.yaml` exist (`podman volume`)
6. Copies `kube.yaml` → `~/config/{name}/kube.yaml`
7. Generates `{name}.service` from bundled template → `~/.config/systemd/user/`.
   The pod gets an IPv4 address of its own (`10.0.2.15`, via pasta) and no
   IPv6, instead of the host's addresses, so it reaches other sites served by
   the same host
8. Renders `.env`, when present, into
  `~/config/{name}/configmap.yaml` and injects it with `--configmap`
9. Loads the image, tags it with the release tag and `:latest`
10. Reloads systemd and restarts the pod
11. Polls the app over HTTP until it serves, then reports success (see
    [Deployment downtime](#deployment-downtime))
12. Records the release on the host and prunes unused images from the app's
    earlier deploys, except those of the five newest releases (see
    [Releases](#releases))
13. Enables Podman's nightly update when `kube.yaml` opts a container in (see
    [Updating base and sidecar images](#updating-base-and-sidecar-images))

### Deployment downtime

depp runs **one pod per app**, so a deploy is a stop-then-start: `podman kube
down` tears down the old pod, then `podman kube play` starts the new one. There
is a brief window — typically around a second — where the pod is not serving.
This is **not** zero-downtime in the Kamal sense (which keeps the old version
running alongside the new during cutover); a single pod that bundles a database
cannot safely run two copies at once. depp instead keeps that window as small as
possible and makes it graceful:

- **Image is preloaded.** The image is built, transferred, loaded, and tagged
  `:latest` *before* the pod is restarted, so no pull or transfer happens inside
  the window.
- **A clean "back in a moment" page** is served during the gap. Host Apache
  (which stays up across deploys) returns a branded page with `Retry-After: 5`
  via `ErrorDocument 503` instead of a raw proxy error, so browsers and uptime
  monitors see an intentional, retryable state. The page is provisioned to
  `/var/www/depp/maintenance.html`.
- **The deploy is health-gated.** After the restart, depp polls
  `http://127.0.0.1:<pod_host_port><health_path>` until the app actually
  answers (200, 204, a redirect, 401 or 403), and **fails the deploy** if it never comes up — so a crash-looping
  build is caught instead of being reported as a green deploy.

When the new release fails the health gate, depp puts the newest recorded
release back (see [Releases](#releases)), restarts it behind the same health
gate, notes the failure in the history, and exits with status 1: the deploy
failed, but the site serves the previous release again. Starting the previous
release removes the failed release's containers, and `depp logs` with them;
what they logged stays in the user journal only when podman logs to journald.
`depp deploy --no-rollback` keeps the failed release running instead, for
diagnosis;
[`depp rollback`](#depp-rollback) then puts the previous one back in seconds.
A file `~/config/<app>/failed-release` marks this state on the host until a
rollback or a deploy ends it, and `depp status` names the release. A rollback
to a release that fails its health check as well leaves the same mark, and the
next `depp rollback` puts back the newest other release.
The very first deploy with a depp that records releases has nothing to roll
back to and leaves a failed release in place.

Tune the health gate with an optional `[deploy]` section in `depp.toml` (both
fields are optional and shown here with their defaults):

```toml
[deploy]
health_path = "/"     # URL path polled on the pod's port on the host
health_timeout = 30   # seconds to keep polling before failing the deploy
```

A single request may take 10 seconds; one that is under way when the time is up
is still waited for.

**Keep the cutover short: do per-deploy work at build time, not pod start.** The
biggest avoidable cost is work that runs every time the pod starts. For example,
collect static assets into the image in your `Containerfile` so an initContainer
only has to copy the pre-built files into a shared volume, instead of running a
full `collectstatic` on every restart — see
[`examples/wagtail-postgres`](examples/wagtail-postgres). Likewise, run database
migrations as an explicit step (`depp exec … -- python manage.py migrate`) rather
than blocking pod startup on them.

### Releases

Every successful deploy is recorded on the host as a release: a snapshot of
the files the pod runs with (`kube.yaml`, the ConfigMap, the systemd unit) in
`~/config/<app>/releases/<UTC time>-<version>/`, and the image
`localhost/<image_name>:<version>`. On the host, a version is the commit SHA
followed by the first characters of the image's ID: a rebuild of the same
commit (a newer base image, other build args) is another image, and rolling
back must find the one that ran. depp keeps the five newest releases and
their images; it removes older release directories and every other tag of the
app's image, such as that of a deploy that never passed its health check. The
image is built with the label
`depp.app=<app name>`, which is how the image prune after a deploy tells
retained release images from images nothing uses. The prune covers only the
account of this app, but there it also takes an unused image that you pulled or
built by hand.

`~/config/<app>/history.log` gets one line per release, and one per deploy that
failed its health check, and is never pruned: when, what, by whom and with
which depp. `by` is `$DEPP_ACTOR` when set —
a CI job sets it to, say, the pipeline user and run — else `user@host` of the
machine running depp. On an ephemeral CI runner this is the record that
survives.

```txt
2026-11-03T10:15:03Z deploy 3f2a91c…-5d0e8a1c7b92 by alice@laptop (depp 26.11.3)
```

The snapshot holds the ConfigMap, so release directories are owner-only
(`0700`, files `0600`).

### Updating base and sidecar images

Podman pulls a tag like `caddy:2-alpine` only when it is missing, so it stays at
the version first pulled, without later security fixes.

**Images named in `kube.yaml`** are updated every night when they are suitable.
These official images of Docker Hub are, with their full name, such as
`docker.io/library/caddy:2-alpine`:

| Image | Tag |
| --- | --- |
| `caddy`, `nginx`, `node` | starts with a version: `caddy:2-alpine` |
| `python` | starts with a minor version: `python:3.13-slim`, not `python:3` |
| `debian` | version or codename: `debian:13-slim`, `debian:trixie-slim`, not `stable` |
| `postgres` | names version and system: `postgres:18-alpine`, `postgres:18-trixie` |

The tag is the limit: `postgres:18-alpine` gets later 18 releases, never 19.
`latest` can become another major version, and plain `postgres:18` moves to the
next Debian release, whose sorting order can break text indexes, so depp leaves
both alone. The Alpine image sorts without such a library by default; if your
database uses ICU collations, name a Debian release instead. The deployment summary lists the containers that are updated, and those
with a public image that are not.

An annotation of the Pod changes that for one container:

```yaml
metadata:
  name: myapp
  annotations:
    io.containers.autoupdate/caddy: disabled # leave this one alone
    io.containers.autoupdate/cache: registry # update this one too
```

Before you opt an image in, make sure that a newer one runs on the data of the
older one. Meilisearch, for example, does not start on the database of another
version, not even of another patch release.

`depp deploy` enables Podman's own `podman-auto-update.timer` for the deployment
user. In the first quarter of an hour after midnight, host time, Podman looks for a
newer image under the same tag, pulls it and restarts the pod:

- An update of one container restarts the whole pod, a database included.
- depp's health check does not run. Podman puts the old image back when the pod
  cannot be started, not when the app fails after that, so monitor the site.

See what the next run would do, or run it now:

```bash
depp exec --host -- podman auto-update --dry-run
depp exec --host -- systemctl --user start podman-auto-update.service
```

Update the other images from time to time by hand; `depp restart` waits until the
app serves:

```bash
depp exec --host -- podman pull docker.io/library/redis:8-alpine
depp restart
```

`depp rollback` puts back the app's own image only: a sidecar stays at the
version pulled last. To choose its version yourself, name an exact tag. With
`--connection local` the timer is your own, and depp leaves it alone.

**The `Containerfile`'s base image**, such as `python:3.13-slim`, is renewed by
every `depp deploy`: the build looks for a newer image under the same tag, and
uses the local one when the registry cannot be reached. So deploy from time to
time, also without a change of your own: the same commit on a new base image is a
new release. To stay on one version, name an exact tag or a digest in `FROM`.

**A language runtime**, such as Node, is part of the app's own image, so only a
deploy renews it. For nightly updates, run the official image instead and let an
init container copy the code out of the app's image:

```yaml
metadata:
  name: myapp
spec:
  restartPolicy: Always
  initContainers:
    - name: code
      image: localhost/myapp:latest
      command: [cp, -r, /app/., /code]
      volumeMounts:
        - name: code
          mountPath: /code
  containers:
    - name: app
      image: docker.io/library/node:24-trixie-slim
      command: [node, server.js]
      workingDir: /app
      volumeMounts:
        - name: code
          mountPath: /app
          readOnly: true
  volumes:
    - name: code
      emptyDir: {}
```

Build the app's image `FROM` the same tag, so that compiled dependencies fit, and
keep everything the app needs below `/app`: nothing else is copied.

### `depp rollback`

Puts back an earlier release: its image becomes `:latest` again, its
`kube.yaml`, ConfigMap and unit replace the live ones, the pod restarts and
depp waits until the app serves, as after a deploy. Nothing is built or
transferred, so it takes seconds.

```bash
depp rollback                 # the release before the current one
depp rollback --to 3f2a91c    # a recorded release, by version or its start
```

The rollback is itself recorded as the newest release, so running
`depp rollback` again returns to where it started. Only after a release that
failed its health check does it go back further, to the release before. If the
release you roll back to fails as well, name an older one with `--to`: depp does
not remember which ones failed earlier. Two things a rollback does not do:

- **Volumes are not rolled back.** Data written since, and database
  migrations applied since, stay. Roll back the schema first, or restore a
  backup, when the older release cannot work with it.
- **It restores that release's `.env` as well** — exactly what ran then. A
  secret rotated since comes back in its old form until the next deploy.

### `depp provision`

1. Installs podman and rsync on the remote host
2. Creates the deployment user (`[host] user`, default: the fqdn). Its comment
   names the site (`Deployment user for <fqdn>`), and a later run naming a
   different user is refused. So is an account that exists already and is not
   this site's, such as an administrator's: depp would lock its password
3. Limits what that user may take from the host (see [Limits](#limits))
4. Enables systemd lingering
5. Installs Apache, ensures it is running, and writes the vhost for `fqdn`.
   A `pod_host_port` that another site on the host proxies to is refused.
   The project's `depp/vhost.snippet.conf`, when present, becomes a part of it
6. Waits up to two minutes for the site's first certificate and reloads
   Apache, so that it serves it

Apache is only reloaded after `apachectl configtest` passes. When it fails,
the run stops with Apache's own error and puts the previous vhost and site
link back on disk, so neither the running Apache nor its next restart sees
what depp wrote. (A broken file of another site on the host
fails the test too; Apache's error names it.)

mod_md requests the certificate in the background after that reload, and
Apache serves it only from its next reload on; until then the site answers
503 with a self-signed certificate. When the certificate does not arrive in
time (the fqdn does not resolve to the host yet, port 80 is blocked, the CA
refuses), provision says so and still succeeds: mod_md keeps trying, logging
to `/var/log/apache2/error.log`, and the next `depp provision` activates the
certificate it got. Renewals need no provision: Debian's daily log rotation
reloads Apache long before the old certificate expires. depp looks for the
certificate in mod_md's default store, `/etc/apache2/md`. On a host whose
`MDStoreDir` points elsewhere, every provision waits the two minutes and
shows the notice. The vhost pins mod_md's default key, `MDPrivateKeys RSA
2048`, so that a host-wide `MDPrivateKeys` does not change the file name
provision looks for.

#### Limits

Every app has a Linux user of its own, and `depp provision` limits what that
user and its site may take, so that an app that leaks memory or is flooded with
requests does not take the other sites on the host down with it:

| What | Limit | To change it |
| --- | --- | --- |
| Memory | half of the host's | `[limits] memory`: a share (`"75%"`) or an amount (`"512M"`, `"2G"`) |
| Swap | half of what the host has when you provision | not configurable |
| CPU | none: apps that compete for it get equal shares | `[limits] cpus`, such as `1.5` |
| Requests at a time | 15 per Apache process: about 90 with Debian's settings, of 150 for all sites | `DEPP_PROXY_PARAMS` in `depp/vhost.snippet.conf` |

When an app reaches its memory limit, the kernel kills one of its processes, as
a rule the largest, and `restartPolicy: Always` starts that container again;
`depp status` counts the kills. A changed limit applies with the next
`depp provision`, also to a running app.

The largest process may be the database. To spare it, give the app's container a
lower limit of its own in `kube.yaml`; the kernel then kills only in there:

```yaml
    - name: app
      resources:
        limits:
          memory: 512Mi
```

Podman does not count swap in that limit: on a host with swap, the container
fills the app's share of it before it is killed.

A request over the limit waits 100 ms, then gets the 503 page. Requests that stay
open, such as downloads and server-sent events, count the whole time, and a page
that asks for dozens of slow answers at once can reach the limit too. For such an
app, put this into [`depp/vhost.snippet.conf`](#customizing-the-apache-vhost-deppvhostsnippetconf):

```apache
Define DEPP_PROXY_PARAMS "max=20 acquire=100"
```

These are the parameters of depp's `ProxyPass`, and
[any other](https://httpd.apache.org/docs/2.4/mod/mod_proxy.html#proxypass), such as
`timeout=15`, works too. Your line replaces depp's whole list, so always give it a
`max` and an `acquire`.

Leave some of the 25 threads of each process to the other sites, and keep the wait
short: the waiting requests hold threads as well. The limit holds against one
flooded site; two at the same time can still take all threads.

**Not limited:** disk space (a file system of its own for `/home` keeps full
volumes away from the rest of the host), network bandwidth, and cron jobs of the
app's user, which Debian runs outside its limits: use a systemd user timer. A pod
deployed with `--connection local` runs under your own account, which depp does
not limit.

**What a pod can reach:** whatever the host can, such as other servers in its
private network. On a cloud server that includes the provider's metadata service
(`169.254.169.254`), which may hand out credentials or the setup script. Keep
secrets out of it, or have the provider require a token for it or switch it off.

#### Customizing the Apache vhost (`depp/vhost.snippet.conf`)

depp's vhost is deliberately generic: TLS via mod_md, an HTTPS redirect, a
maintenance page during deploys, and a catch-all `ProxyPass` to the pod. What
a project needs beyond that goes into `depp/vhost.snippet.conf`, a plain Apache
snippet that `depp provision` writes unchanged into the `<VirtualHost *:443>`
block. The host has one file per site, `/etc/apache2/sites-available/<fqdn>.conf`,
with every setting in it:

```apache
# depp/vhost.snippet.conf — written into <VirtualHost *:443> by depp

# Only trusted networks may reach the admin area.
<LocationMatch "^/manage(/|$)">
    Require ip 192.0.2.0/24 2001:db8::/32
</LocationMatch>

# Pin HTTPS in browsers (depp's own MDRequireHttps is "temporary").
Header always set Strict-Transport-Security "max-age=31536000"

# WebSockets: upgrade one path (Apache ≥ 2.4.47), leave the rest as HTTP.
# At most 5 at a time per Apache process, see "Limits".
ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket max=5 acquire=100

# The limit for all other requests, see "Limits".
Define DEPP_PROXY_PARAMS "max=20 acquire=100"

# Change one of depp's defaults: the last such line wins.
LogLevel info
```

In the generated vhost, the snippet always comes second to last: after all of depp's
settings, and just before the `ProxyPass` that sends everything else to the app.

```apache
<VirtualHost *:443>
    # … depp's settings …

    # --- from the project's vhost.snippet.conf ---
    # … your lines …
    # --- end of the project's vhost.snippet.conf ---

    ProxyPass / ${DEPP_POD_URL}/ ${DEPP_PROXY_PARAMS}
    ProxyPassReverse / ${DEPP_POD_URL}/
</VirtualHost>
```

So you can change depp's defaults. What a second line does depends on the directive:

- **Yours replaces depp's**, as the last one wins: most directives, such as `LogLevel`,
  `ErrorLog`, `ErrorDocument`, `Header set` and `RequestHeader`.
- **The first match wins:** `ProxyPass` and `Alias`. Your `ProxyPass` for a path such as
  `/ws` comes before depp's for `/`. That one only depp writes: set its parameters in
  `DEPP_PROXY_PARAMS`.
- **Both apply:** `CustomLog` writes a second log, and `Protocols` only adds a protocol,
  so you cannot switch HTTP/2 off here.

depp defines two variables:

| Variable | Value |
| --- | --- |
| `${DEPP_POD_URL}` | `http://127.0.0.1:<pod_host_port>`, for you to use, not to change |
| `${DEPP_PROXY_PARAMS}` | `max=15 acquire=100`, for you to define anew |

Things to know:

- **It is root-parsed Apache configuration.** An `Include`, a `CustomLog "|…"`
  pipe or a `ScriptAlias` in it runs with Apache's privileges. Treat the file
  with the trust you give the `sudo` step that installs it. It is applied only
  by `depp provision` (elevated, confirmed), never by `depp deploy`, so a
  change to it cannot ride along the unprivileged deploy path.
- **Give every `ProxyPass` of yours a `max` and an `acquire`,** as in the example
  (see [Limits](#limits)). Without them it can take all of Apache's threads;
  `depp provision` and `depp doctor` warn about such a line. Send a path to an
  address of its own, as `/ws` to `${DEPP_POD_URL}/ws`: Apache keeps one set of
  parameters per address, and `${DEPP_POD_URL}/` is that of the whole site.
- **Only the `:443` vhost.** The `:80` vhost exists to redirect to HTTPS and to
  answer ACME challenges; there is no hook for it on purpose.
- **depp validates only what Apache would accept but cannot mean here:** the
  file must not open its own `<VirtualHost>` or `<MDomainSet>`. Everything
  else is checked by `apachectl configtest` on the host, before the reload;
  a rejected file is replaced by the previous one. `--check` cannot run that
  test.
- **`Require ip` sees the address Apache sees.** For a `server_alias` that an
  upstream proxy forwards here, that is the proxy's address, not the
  visitor's. depp does not configure `mod_remoteip`; add
  `RemoteIPHeader`/`RemoteIPTrustedProxy` to the snippet yourself if you
  need client addresses behind another proxy.
- **Only the last entry of `X-Forwarded-For` comes from Apache.** It is the address
  that `Require ip` sees, so the visitor's, unless another proxy is in front. Apache
  appends it to whatever the visitor sent in that header: an app that takes the first
  entry, for an allow list or a login limit, believes what the visitor wrote.
- **Change it in the project, not on the host.** In the vhost, two comments mark
  where the project's lines begin and end; the next `depp provision` writes the
  whole file anew.

#### Changing the deployment user

Everything the pod owns — the podman storage and named volumes, the systemd
units, `~/config/<app>` — lives in the deployment user's home. Changing
`[host] user` on a host that is already provisioned is therefore a migration,
not a setting, and `depp provision` refuses it. To migrate by hand, as root,
with the service and the nightly image updates stopped (`systemctl --user stop
podman-auto-update.timer podman-auto-update.service <app>` as the old user):
`usermod -l NEW -d /home/NEW -m OLD`, `loginctl disable-linger OLD`,
`loginctl enable-linger NEW`, then run `depp provision` and `depp deploy`.

#### Removing an app

depp has no command for this, as it deletes the app's volumes, releases and secrets
for good. Run `depp backup` first if you may need the data. Then, as root on the host:

```bash
FQDN=myapp.example.com
APP_USER=$(getent passwd | grep -F ":Deployment user for $FQDN:" | cut -d: -f1)
APP_UID=$(id -u "$APP_USER")
echo "$APP_USER $APP_UID"          # stop here if this is not the app's user

a2dissite "$FQDN"
rm -f "/etc/apache2/sites-available/$FQDN.conf"
apachectl configtest && systemctl reload apache2

loginctl disable-linger "$APP_USER"
systemctl stop "user-$APP_UID.slice"          # stops the pod and open SSH sessions
rm -f "/var/spool/cron/crontabs/$APP_USER"
userdel -r "$APP_USER" &&                     # deletes the volumes
  rm "/etc/systemd/system/user-$APP_UID.slice.d/50-depp.conf" &&
  systemctl daemon-reload
```

Don't skip the end: the limits belong to the user's number, and the next account
that gets this number would inherit them. The certificate and its key stay in
`/etc/apache2/md/domains/<fqdn>`; delete that directory too if the site is gone for
good.

### `depp doctor`

Runs non-mutating deployment-readiness checks:

- validates `depp.toml`, the Containerfile, `depp/kube.yaml`, and `.env`;
- checks Git HEAD and working-tree state;
- checks required control-node executables, Ansible in the version this depp
  needs (and the Python it runs on), and every collection module used by the
  bundled playbooks; when Ansible fails, doctor shows its error and the end of
  its output;
- connects through the configured connection and host-key policy;
- verifies target rsync, rootless Podman, and the user systemd manager.

Run doctor after provisioning and before the first deployment:

```bash
depp doctor
```

A dirty working tree makes doctor return status 1 because a normal deployment
would be rejected. Use `--allow-dirty` when the dirty source is intentional.
Doctor does not install dependencies, alter the project, or change target
state.

> **Note:** Earlier depp versions restricted SSH logins on the host to an
> `ssh_allowed_depp` group via an sshd `AllowGroups` drop-in. This is no
> longer done. To lift the restriction on a host provisioned back then, run
> (as root): `rm /etc/ssh/sshd_config.d/allow_groups_depp.conf && systemctl
> reload ssh` — remove the drop-in *first*; deleting the group while
> `AllowGroups` is active would deny all SSH logins. Afterwards the unused
> group can be removed with `groupdel ssh_allowed_depp`.

#### Operator configuration (`~/.config/depp.toml`)

Secrets like the ACME External Account Binding (EAB kid + hmac) belong to the
**operator**, not to the target project — they authenticate *you* to the CA
and are only used by `depp provision`. Keep them out of the project repo and
put them in a per-user operator config instead:

```toml
# ~/.config/depp.toml   (chmod 600 — it holds secrets)

[acme]
external_account_binding = "kid hmac"
certificate_authority = "https://acme-v02.api.letsencrypt.org/directory"
```

The `[acme]` keys are merged over the project `depp.toml`'s `[acme]` section
(the operator value wins) and validated like the project's own: unknown keys
are rejected. The file is loaded automatically when it exists
(`$XDG_CONFIG_HOME` respected); use `--secrets FILE` on `provision` to point
elsewhere.

### `depp status`

Shows what runs, without changing anything: `systemctl --user status` of the
unit with its latest log lines, the pod and the state of each container, the
app's memory (in use, at most, its limit, and how many processes the kernel
killed for want of it), the recorded releases (newest first, the first one runs; the others are
`depp rollback` targets) and the last lines of the release history.

```bash
depp status
```

### `depp restart`

Restarts the pod and waits until the app serves, with the same health gate
as a deploy; nothing is copied or built. For an app that hangs, or to start
over after changing something on the host by hand.

```bash
depp restart [-v] [--yes]
```

### `depp backup`

Fetches the contents of **every `persistentVolumeClaim` declared in your
`kube.yaml`** to a timestamped local directory — no configuration needed.
Ephemeral volumes (`emptyDir`, `configMap`) are not PVCs, so they are excluded
automatically. Volume data is accessed via the host-side mountpoint — no
temporary files or `podman cp` required, and the pod need not run.

```bash
depp backup [-v]
```

The remote side of the copy runs under `podman unshare`, inside the rootless
user namespace. That matters when the image runs as a non-root user
(`USER 65532` in the Containerfile, say): rootless podman stores what that
user writes under one of the deploy user's *subuids*, and the deploy user
cannot read a `0600` file or enter a `0700` directory owned by a subuid.
Inside the namespace it is root and reads everything. The local copy is
written by your own unprivileged user, so modes and timestamps survive but
ownership does not. With `--connection local` the copy is a plain local
`rsync` (no remote side), so there the volume has to be readable by the
current user.

Backups are saved in the config dir, next to `depp.toml` (so under `depp/`
in the in-project layout):

```txt
backups/
  myapp.example.com/
    2026-03-14T103045Z/     ← UTC timestamp
      myapp-private/        ← one subdir per PVC in kube.yaml
      myapp-media/
```

> **Database caveat:** backup copies the live volume mountpoint with `rsync`.
> For a *running* database, the on-disk data directory is not guaranteed to be
> crash-consistent. For databases prefer a logical dump into a backed-up volume,
> e.g. `depp exec -- pg_dump … > /app/data/media/dump.sql`, or stop the pod for
> the backup, together with a nightly image update that would start it again:
>
> ```bash
> for unit in <app> podman-auto-update.service <app>; do
>   depp exec --host -- systemctl --user stop "$unit"
> done
> depp backup
> depp restart
> ```

### `depp restore`

Pushes local files back into the named podman volumes on the remote host.
Always takes a safety backup first — the restore is aborted if the backup fails.
The pod is stopped during the transfer and restarted afterwards, and depp waits
until the app serves again, with the same health gate as a deploy.

```bash
depp restore RESTORE_PATH [-v] [--yes]
```

`RESTORE_PATH` is a local directory whose **subdirectory names must match the
PVC names** declared in `kube.yaml`. This is the same structure that
`depp backup` produces:

```txt
RESTORE_PATH/
  myapp-private/    ← subdirectory name == claimName from kube.yaml
    somefile.db
  myapp-media/      ← subdirectory name == claimName from kube.yaml
    logo.png
```

Restores are **additive by default** — existing files not present in the source
are left in place. Only the volumes whose subdirectory exists under `RESTORE_PATH`
are restored; missing volume directories produce a warning and are skipped, not
an error. This makes it straightforward to restore a single file or a single
volume:

```txt
my-partial-restore/
  myapp-private/          ← only this volume is restored; myapp-media is skipped
    path/to/single-file
```

File permissions and timestamps are preserved (`rsync --archive`). Ownership is
not taken from the backup, which carries your workstation's uid: the remote
rsync runs under `podman unshare` (see `depp backup`) and sets every restored
file to the volume's owner as `podman volume inspect` reports it — the uid the
container runs as for a volume seeded from an image directory, otherwise root
of the namespace, which is the deploy user.

### `depp reset`

Empties every PVC volume of the pod without deleting the volumes themselves.
It takes a safety backup first (aborting if that fails), lists what it is
about to delete with container-internal paths (the file count and the first
20 paths of each volume), and asks for confirmation. The
deletion runs under `podman unshare` like backup and restore, so files the
container wrote as a non-root uid are removed too. The pod is stopped for the
deletion, so no running process (a database above all) has its files removed
underneath it, and is started again afterwards behind the deploy health gate:
the application starts from the empty volumes.

```bash
depp reset [-v] [--yes]
```

### `depp exec`

Runs a command inside the running application container on the remote host
via SSH. If no command is given, opens an interactive shell (`/bin/sh` in
the container, or a login shell with `--host`). Uses `podman exec` under
the hood for container access.

The target container is resolved from `kube.yaml`: the pod's only container,
or the one named `app` when there are several. Pick a different one with
`--container NAME` (the name as written in `kube.yaml`). Put `--` before the
command: everything after it is passed on verbatim.

```bash
depp exec                                    # interactive shell in container
depp exec -- ls -la /app                     # run command in container
depp exec --container worker -- ps ax
depp exec --host                             # login shell on remote host
depp exec --host -- systemctl --user status  # run command on host
cat local-dump.sql | depp exec -- psql -U app appdb
depp exec -c path/to/config -- ls            # another config dir
```

A TTY is allocated whenever *both* stdin and stdout are terminals, on the SSH
hop and in `podman exec` alike. So prompting commands work as they do locally,
while pipes and redirects still get clean, un-mangled byte streams (no pty
echo, no CRLF translation). Creating a Django superuser in the running app
container is just:

```bash
depp exec -- python manage.py createsuperuser
```

Override the detection with `-t`/`--tty` (force allocation) or `-T`/`--no-tty`
(never allocate). In CI and other non-TTY contexts, use the command's own
non-interactive mode:

```bash
printf %s "$ADMIN_PASSWORD" | depp exec -- sh -c \
  'DJANGO_SUPERUSER_PASSWORD=$(cat) exec python manage.py createsuperuser \
   --noinput --username admin --email admin@example.com'
```

A secret goes through the pipe, as here, not into the command: every user of a
machine can see the command lines of its processes, and depp's
[journal](#journal) records them.

### `depp logs`

Prints the log of a container in the deployed pod through `podman logs` on
the host: by default the last 100 lines of the app container, picked like
`depp exec` picks it.

```bash
depp logs                       # last 100 lines of the app container
depp logs -f                    # ... and keep following
depp logs -n -1 --since 10m     # everything from the last ten minutes
depp logs --container caddy     # another container from kube.yaml
```

### `depp docs`

Prints the README of the installed version; it needs no network:

```bash
depp docs | less
depp docs | grep -n '^##'    # the sections
```

## CLI Reference

```bash
depp provision [options]
depp deploy [options]
depp rollback [--to VERSION] [options]
depp restart [options]
depp status [options]
depp backup [options]
depp restore RESTORE_PATH [options]
depp reset [options]
depp doctor [options]
depp exec [options] [-- COMMAND ...]
depp logs [-f] [-n LINES] [--since TIME] [options]
depp docs
```

Every command except `docs` reads the [config dir](#project-layout), the
directory that holds `depp.toml`: `./depp/`, or the one given with
`-c`/`--config CONFIG_DIR` (`depp deploy -c ~/configs/myapp -y`). There is no
other way to name it. `-c` takes the directory, not the file; without `-c` and
without `./depp/depp.toml`, depp exits with status 1 and says what to do. `-y`
is short for `--yes`. Run `depp COMMAND --help` for command-specific options.
`--host-key-policy` accepts `strict` (default), `accept-new`, or `insecure`.

Tab completes commands and options in bash, through
[argcomplete](https://kislyuk.github.io/argcomplete/). On Debian 13 this needs no
setup; elsewhere, add one line to `~/.bashrc`:

```bash
eval "$(register-python-argcomplete depp)"
```

### Connection modes

Commands use `--connection ssh` by default. For testing against the current
machine, every command also accepts `--connection local`:

```bash
depp deploy --connection local --yes
depp exec --connection local -- python manage.py check
```

Local mode keeps the configured FQDN as the Ansible inventory and application
identity, but executes as the current local user. It does not use SSH, the depp
SSH key, or host-key policy. Image transfer and loading are skipped because the
locally built image is already available to local Podman, and unused images are
not pruned: they are your own. `depp exec` invokes
Podman directly; `depp exec --host` invokes the requested command directly.

Use local provisioning carefully: `depp provision --connection local` runs the
provisioning playbook against the current machine and can make system-wide
changes through privilege escalation. Local mode is intended for disposable
or dedicated Debian 13 test hosts, not for pretending a workstation is a remote
production target.

### Output

depp prints one line per Ansible task: its status, how long it took and its
name, which names what the task works on. Messages (sizes, listings), the
items of a loop (marked "(changed)" when only some of them changed) and
failures (the error and the last lines of stderr) follow indented below; a
summary line ends each playbook. Paths in the host's home directory are
written with `~`:

```txt
+ changed     2.9s  Build local Podman Image: localhost/myapp:3f2a91c…
+ ok          0.3s  Look on the host for image 5d0e8a1c7b92
+ changed     6.8s  Synchronize the image archive to app.example.com:~/.cache/depp/myapp.tar
+ ok          0.9s  Ensure the podman volumes exist
                    myapp-media, myapp-db
x FAILED     30.4s  Wait for the app to serve on http://127.0.0.1:8100/
                    Status code was -1 and not [200, 204, 301, …]: …
  14 ok · 6 changed · 2 skipped · 1 failed · 52.3s
```

On a terminal the running task is shown on a line that is rewritten when it
ends, and finished lines carry a marker in the margin: `+` ok or changed, `-`
skipped or ignored, `x` failed or unreachable. In CI and other non-terminal
output only the finished lines appear, plain and without markers. `-v`
switches to Ansible's own task output, `-vv` adds its connection debugging
(Ansible's `-vvv`). Without `-v`, depp also hides the warning that DSA is
deprecated: it comes from a library Ansible uses, not from your project or host.
Colour follows the terminal; `NO_COLOR` turns it off and `FORCE_COLOR` turns it
on, for depp's lines and Ansible's alike.

### Journal

depp keeps a local record of what you did with it, owner-only, under
`$XDG_STATE_HOME/depp` (default `~/.local/state/depp`):

```txt
~/.local/state/depp/
  journal.jsonl                        # one JSON line per depp command
  runs/2026-11-03T101503Z-deploy.log   # that command's full log
```

A journal line names the command and its arguments, the app, host and
version, how long it took, its exit status, who ran it (`$DEPP_ACTOR` or
`user@host`) and the run log. The run log holds depp's own lines — the
banners, the summaries, the errors — and between them every task's complete
result, which the one-line output leaves out. Both are written plain, in
Ansible's line format and local time, so the file reads as one log;
`grep n=depp` finds each of depp's records (a summary's lines follow its
title). A command that wrote a run log ends by printing its path on stderr;
`depp exec`, `depp logs` and `depp docs` keep none, as they run no playbook. A
command started in the same second as another of its kind gets its own file
(`…-deploy-2.log`). The newest 100 run logs are kept.

```bash
tail -n 5 ~/.local/state/depp/journal.jsonl | jq -c '{time, command, app, version, exit}'
```

The arguments of `depp exec` are recorded like a shell history records them.
A journal that cannot be written only prints a warning. On a CI runner, whose
home disappears after the job, set `XDG_STATE_HOME` to a directory in the
workspace and keep `depp/runs/` as a job artifact; the release history on the
host (see [Releases](#releases)) records every deploy either way.

### Automation and exit status

`provision`, `deploy`, `rollback`, `restart`, `restore`, and `reset` ask for
confirmation when run interactively, except for check mode. Without an
interactive stdin, depp refuses before starting command work, unless you pass
`--yes`: in CI, or as an AI agent once your user has agreed. `--yes` only
answers the confirmation prompt. It does not disable SSH verification or permit
a dirty Git working tree. Use the separate explicit options for those choices.

depp uses these process exit statuses:

| Status | Meaning |
| --- | --- |
| `0` | Operation succeeded, check completed, or the user explicitly cancelled |
| `1` | Configuration, validation, connection, or operation failed |
| `2` | Command-line usage error reported by argparse |
| `130` | Interrupted with Ctrl-C |
| `129`, `143` | Ended by `SIGHUP` (a closed terminal) or `SIGTERM` (a cancelled CI job) |

`depp exec` ends with the status of the command it ran.

An interruption stops Ansible at the step it is at and deletes depp's temporary
files, secrets included. The host stays as that step left it:

- `depp deploy` or `depp rollback`: the pod may be stopped, or a release may run that
  has not passed its health check; `depp status` names it. The next `depp deploy`, or
  `depp rollback` to the last good release, puts it right.
- `depp restore` or `depp reset`: the pod may be stopped and its volumes half done. Run
  the same command again before anything starts the app.

### CI/CD

depp runs unattended the way it runs from a terminal:

- `-y` answers the confirmation; nothing else prompts. Output is plain lines,
  uncoloured unless `ANSIBLE_FORCE_COLOR=1` is set.
- The exit status is `0` only when the new release serves. A release that
  failed its health check and was rolled back exits `1`.
- `DEPP_SSH_KEY` points at the key the job wrote from a secret. Give each app's CI a
  key of its own: your `~/.ssh/id_ed25519.depp` logs in to every app you provisioned.
  `DEPP_SSH_KEY=~/.ssh/myapp-ci depp provision`, run once by you, creates the key and
  adds it to this app's user, beside yours. Put the host
  key into `~/.ssh/known_hosts` from a CI variable — not `ssh-keyscan` during
  the job, which trusts whoever answers, and not `--host-key-policy insecure`.
- Write `depp/.env` from a secret, mode `600`. It is gitignored, so the
  working tree stays clean.
- `DEPP_ACTOR` names the pipeline in the host's release history.
- `XDG_STATE_HOME` in the job's temp directory, uploaded as an artifact, keeps
  the run logs of the [journal](#journal).
- Start depp with `exec` when it is the last command of a script. A cancelled job
  signals the script's shell, and with `exec` depp takes its place. Otherwise the
  signal may not reach depp, and the job's `.env` values stay on the runner. A
  `trap … EXIT` of the script does not run after `exec`.
- depp takes no lock on the host: let the CI make sure only one job deploys an
  app at a time (`concurrency` in GitHub Actions, `resource_group` in GitLab).

A GitHub Actions job (secrets go through `env`, never into the script text):

```yaml
deploy:
  runs-on: ubuntu-26.04          # has podman, rsync, pipx and Python 3.14
  concurrency: deploy-myapp
  permissions:
    contents: read
  steps:
    - uses: actions/checkout@v7
    - run: pipx install "git+https://github.com/tombreit/depp.git@<release tag>"
    - name: Deploy
      env:
        DEPP_SSH_KEY: ${{ runner.temp }}/depp-key
        DEPP_ACTOR: ${{ github.actor }} (run ${{ github.run_id }})
        XDG_STATE_HOME: ${{ runner.temp }}/state
        SSH_KEY: ${{ secrets.DEPP_SSH_KEY }}
        KNOWN_HOSTS: ${{ vars.DEPP_KNOWN_HOSTS }}
        DOTENV: ${{ secrets.DEPP_DOTENV }}
      run: |
        install -m 600 /dev/null "$DEPP_SSH_KEY" && printf '%s\n' "$SSH_KEY" > "$DEPP_SSH_KEY"
        install -d -m 700 ~/.ssh && printf '%s\n' "$KNOWN_HOSTS" >> ~/.ssh/known_hosts
        install -m 600 /dev/null depp/.env && printf '%s\n' "$DOTENV" > depp/.env
        exec depp deploy -c depp -y
    - uses: actions/upload-artifact@v7
      if: always()
      with:
        name: depp-run-logs
        path: ${{ runner.temp }}/state/depp/runs
```

### AI agents

A coding agent learns depp from `depp docs`, which `depp --help` names. The skill
[`skills/depp`](skills/depp/SKILL.md) adds what an agent should know before its first
command: the order of the steps, what it may run by itself, what it asks you first and
what it never does on its own. It is in the open [Agent Skills](https://agentskills.io)
format, which many agents read. Install it at the tag of your depp, for example with the
GitHub CLI (or copy the directory to where your agent looks for skills):

```bash
gh skill install tombreit/depp depp --pin <release tag> --agent claude-code --scope user
```

For agents without the skill, put this into the `AGENTS.md` of your project:

```markdown
This project is deployed with depp; its files are in `depp/`. Read `depp docs` before
you change them. Ask me before you run a depp command that has `--yes`, and before a
`depp exec` that changes something.
```

This is advice, not a lock: with `--yes`, depp cannot tell an agent from a CI job. What
an agent must not do belongs in its own permission settings: allow, say, `depp doctor`,
`depp status` and `depp logs`, and have it ask for the rest.

## Upgrading

[UPGRADING.md](UPGRADING.md) lists what an app deployed with an earlier depp
needs, release by release. Where a change breaks an existing setup, depp
stops with an error that names the fix: moving the deployment files into the
config dir, for example.

## System Requirements

### Local (Control Node)

- Python 3.13 to 3.15
- Ansible (installed automatically as a Python dependency of depp)
- Podman
- Git
- rsync

### Target Host

- Debian 13 Trixie
- Rootless podman 5.4+, rsync and Apache 2 (`depp provision` installs them)
- Systemd (user scope)
- SSH access when using `--connection ssh`

## Remote Directory Structure

After deployment, files are placed as:

```txt
~/.config/systemd/user/          # Generated service unit
  myapp.service
~/.cache/depp/myapp.tar          # Last transferred image; rsync's delta basis
~/config/myapp/                  # App config
  README.depp.txt                # What this directory is; links to depp
  kube.yaml                      # Copied from depp/kube.yaml
  configmap.yaml                 # Rendered from depp/.env, injected via --configmap
  history.log                    # One line per deploy, never pruned
  failed-release                 # Only while a release runs that did not pass its check
  releases/<time>-<version>/     # The five newest releases (see Releases)
podman volume (myapp-private)/   # A named volume declared in kube.yaml
podman volume (myapp-media)/     # Another named volume declared in kube.yaml
```

Provisioning (as root) additionally writes:

```txt
/etc/systemd/system/user-<uid>.slice.d/50-depp.conf  # The app's limits
/etc/apache2/sites-available/<fqdn>.conf   # Generated vhost (enabled via sites-enabled)
/var/www/depp/maintenance.html             # Page served while the pod restarts or is busy
```

## Design Principles

- **`kube.yaml` authored by developer**: Pod definition lives in the config
  dir, next to `depp.toml`
- **Service unit generated by depp**: Single source of truth for the
  `podman kube play` invocation
- **No registry**: Direct image transfer via rsync, delta against the last one
- **Rootless**: Everything runs under a non-privileged user
- **Standard formats**: Kubernetes Pod manifest, ConfigMap, and `.env`
- **Ansible-backed**: Uses standard modules from the Ansible community package,
  not custom deployment scripts
- **Health-gated**: A deploy succeeds only when the app serves; a release that
  does not is rolled back
- **Data included**: Volume backup, restore and reset are built in
- **Small**: No proxy container next to Apache, and a codebase you can read in
  an hour

## Development

```bash
git clone https://github.com/tombreit/depp.git
cd depp
python3 -m venv .venv
source .venv/bin/activate        # in every new shell; the git hooks need it too
pip install -e ".[dev]"
pre-commit install               # git hooks: lint on commit, pytest on push
pytest                           # test suite; no network, no host required
ruff check .                     # lint
ansible-lint                     # playbooks, production profile
tox                              # everything above, on each supported Python
```

Run `pre-commit install` again after a change to the hook types in
`.pre-commit-config.yaml`. Run `pip install -e ".[dev]"` again after pulling: the
version and the README that `depp docs` prints stay those of the last install.

`tox` builds the package and tests the result, so it also notices a file missing
from the package data. It uses the Python versions already installed and skips
the others. With a umask of `0002`, it refuses to start because it finds its own
`.tox` directory group-writable. Create that directory once with
`(umask 022; tox)`, after removing any `.tox` left behind; later runs
work under the normal umask.

`tests/expected/` holds the rendered systemd unit, Apache vhost and limits for a
project that uses no newer option. A template change that alters what an
existing host gets shows up there as a reviewable diff; update the expected
file only when that change is intended.

`pytest` also runs the real `ansible-playbook --syntax-check` on every bundled
playbook (`tests/test_playbooks.py`), so a broken playbook, or an Ansible that
cannot start, fails without a target host.

CI (`.github/workflows/ci.yml`) runs `tox` on each supported Python on every
push and pull request. The versions are listed explicitly because a new Python
can break Ansible on release day. Adding one means raising `requires-python`,
`env_list` and the CI matrix together, once the `ansible` dependency supports it.

### Upgrade the dependencies

`pyproject.toml` names the exact version of every package that depp runs with. To
upgrade them before a release:

1. Let `pip` choose the newest versions that fit together, in an empty environment:

   ```bash
   python3 -m venv --clear /tmp/depp-versions
   /tmp/depp-versions/bin/pip install "ansible>=15,<16" argcomplete
   /tmp/depp-versions/bin/pip freeze
   ```

2. Copy the versions it prints to `dependencies` in `pyproject.toml`.
3. Install them in your own environment and run all checks:

   ```bash
   pip install -e ".[dev]"
   tox
   ```

`tests/test_dependencies.py` fails if a package is missing in `pyproject.toml`, or if
your environment has other versions.

## Security

depp builds every subprocess invocation as an argument list — there is no
`shell=True`, `os.system`, or `eval` anywhere — and passes `.env`-derived
secrets to Ansible through files in an owner-only temporary directory rather
than on the command line, so they never appear in `ps` output or shell history.
Every value is marked as data, so a template in `depp.toml` or an environment
variable is never evaluated. SSH host key checking is strict by default, and
`become` is used only during provisioning.

If you find a security issue, please report it privately to <mail@thms.de>
rather than opening a public issue.

## Licence

Copyright (c) 2026 Thomas Breitner

Licensed under the EUPL-1.2-or-later. See [LICENSE](LICENSE) for the full text.
