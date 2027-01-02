# Upgrading

What an existing deployment must know when moving to a newer depp. Anything
not listed here keeps working unchanged; the commit history has the rest.

## Unreleased

### Breaking

- **The config dir.** depp reads `kube.yaml`, `.env` and `vhost.snippet.conf` from
  the directory of `depp.toml`, wherever it is. `[app] project_root` is
  required and must name another directory than the config dir (it defaulted
  to `..` for a `depp.toml` in `deploy/`). Per layout:
  - `deploy/depp.toml` (the canonical layout so far): `git mv deploy depp`,
    and add `project_root = ".."` to `[app]`. In `.containerignore` and
    `.gitignore`, `deploy` becomes `depp`.
  - `depp.toml` at the project root with the files in `deploy/` (0.0.1):
    `git mv deploy depp && git mv depp.toml depp/`, and add
    `project_root = ".."`. `depp.toml` can no longer sit at the root: its
    `.env` and `backups/` would be in the build context.
  - A separate configuration repository with the files in
    `<project_root>/deploy/`: move those files next to `depp.toml`.
  - Several configs side by side (`deploy/staging.toml`,
    `deploy/production.toml`): the file is always named `depp.toml`, one
    config dir per instance, e.g. `depp/staging/depp.toml` with
    `project_root = "../.."`, each with its own `kube.yaml`, `.env` and
    `vhost.snippet.conf`.

  depp stops with an error that names the move while `project_root` is
  missing or the config dir, and while `kube.yaml` or `vhost.conf` is still
  in `<project_root>/deploy/`.

- **One way to name the config:** `-c`/`--config CONFIG_DIR`, which takes
  the config dir, not `depp.toml`. The positional `DEPLOY_TOML` is gone.
  Without `-c`, depp reads `./depp/depp.toml` only; `./deploy/depp.toml` and
  `./depp.toml` are no longer found by themselves, and the error says what to
  run instead. CI scripts change `-c deploy/depp.toml` (or
  `depp deploy deploy/depp.toml`) to `-c depp`.
- **The pod's port is named in `kube.yaml`.** `[app] listen_port` is gone, and so is
  its default of 80. For each app:
  1. Look for a port that is named `http` in `kube.yaml` already: depp now sends the
     requests there, **without an error**. When that is the app behind a Caddy, they
     go past Caddy and any access rules in its Caddyfile. Rename that port, also in a
     probe that uses the name (`port: http`), or Podman does not start the pod.
  2. Name the port in the container that gets the requests today, which is Caddy if
     the pod has one. The number is that of `listen_port`, or 80 if `depp.toml` never
     set it:

     ```yaml
         - name: caddy
           ports:
             - name: http
               containerPort: 80
     ```

  3. Delete `listen_port` from `depp.toml`.
  4. Run `depp doctor` and check its `Port:` line, which shows the port and the
     container.

  Commands stop until steps 2 and 3 are done, with an error that names the edit. The
  running pod is not affected.
- **`[host] loopback_port` is now `pod_host_port`, and no longer required.** Commands stop
  while the old name is there, also the older `caddy_host_port`. Choose one:
  - Rename it. The site keeps its port.
  - Delete it. depp then computes a number from the `fqdn`. Run `depp provision` and
    `depp deploy` right after each other, as visitors see the "Back in a moment" page
    in between. `depp rollback` cannot go back to a release with the old number.
- **`vhost.conf` is now `vhost.snippet.conf`**, as it holds lines for depp's vhost and
  not a whole one. Install the new depp first, then rename it:
  `git mv depp/vhost.conf depp/vhost.snippet.conf`. Until then every command stops
  with an error. An older depp does not know the new name: its `depp provision` would
  take the lines, such as access rules, out of the vhost.
- **One Apache file per site.** The next `depp provision` writes the project's
  `vhost.snippet.conf` into `/etc/apache2/sites-available/<fqdn>.conf` itself and removes
  the separate copy, `/etc/apache2/depp/<fqdn>.vhost.conf`. The directory goes with
  the last of these copies, once every site on the host is provisioned again.
- **The pod's network.** The pod gets an IPv4 address of its own,
  `10.0.2.15`, and no IPv6 (`podman kube play --network pasta:…` in the
  generated unit), instead of joining podman's default kube network.
  Rootless podman copied the host's addresses into the pod's network, so the
  pod could not reach another site served by the same host. The next
  `depp deploy` rewrites the unit. Pods no longer share a network: an app
  that called another app's pod by its name or `10.89.0.x` address calls its
  public URL instead, which now works from the same host. Inside the pod,
  Apache's requests come from `10.0.2.15` instead of a `10.89.0.x` address: a
  proxy that trusts private ranges keeps working, one that names the old
  address must change. Containers of a pod still meet on `127.0.0.1`, and
  `host.containers.internal` still names the host.
- **A memory limit.** The next `depp provision` limits each app to half of the
  host's memory and half of its swap. An app that needs more is killed and
  restarted: set `memory` in the new `[limits]` section of `depp.toml` before that
  provision (`"100%"` for no limit in effect). README, "Limits", has the rest.
- **A limit on requests at a time.** From the next `depp provision` on, Apache
  passes 15 requests at a time per process to an app, about 90 with Debian's
  settings; it answers more with the 503 page. An app with many long or slow
  requests raises it in `vhost.snippet.conf` (README, "Limits"). That page now says "Back in
  a moment" instead of "Deployment in progress".
- **Only depp writes `ProxyPass /`.** `depp provision` and `depp doctor` refuse one in
  your `vhost.snippet.conf`. Set its parameters instead:

  ```apache
  Define DEPP_PROXY_PARAMS "max=5 acquire=200 timeout=15"
  ```

  Change the file after you have installed the new depp: an older one ignores the
  variable. A `ProxyPass /` to another address, such as a `balancer://`, is refused
  too: depp sends `/` to the pod, and only other paths may go elsewhere.
- **The vhost logs less and keeps the app's ETags.** `LogLevel` is `warn` instead of
  `info`, and `DeflateAlterETag NoChange` lets browsers reuse a compressed file that
  has not changed. Your `vhost.snippet.conf` no longer needs these lines; for the old
  behaviour, set `LogLevel info ssl:warn` and `DeflateAlterETag AddSuffix` there.
- `${DEPP_BACKEND}` is now `${DEPP_POD_URL}`: rename it in `vhost.snippet.conf`.
  `${DEPP_FQDN}`, `${DEPP_APP}`, `${DEPP_USER}` and `${DEPP_LOOPBACK_PORT}` are gone: write
  the value itself. depp refuses one that is still there.
- **Every other `ProxyPass` in your `vhost.snippet.conf` needs a limit of its own.** Add `max`
  and `acquire` to each of them before the next `depp provision`:

  ```apache
  # at most 5 requests at a time per Apache process
  ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket max=5 acquire=100
  ```

  A line without them still works, but its path can take all of Apache's threads
  from the other sites on the host. `depp provision` and `depp doctor` warn about
  each such line. A line that ends in `!` stays as it is.
- **Nightly image updates.** From the next `depp deploy` on, Podman looks for newer
  images of these containers in `kube.yaml` every night, and restarts the pod when it
  finds one, a database in it included: `caddy`, `nginx` and `node` with a version in
  the tag, `python` with a minor version (`3.13`), `debian` with a version or codename, and `postgres` with
  version and system (`docker.io/library/postgres:18-alpine`). Before, they stayed at the version first
  pulled. To leave a container alone, set the Pod annotation
  `io.containers.autoupdate/<container>: disabled`. The deployment summary lists
  what is updated and which public images are not: update those by hand, or opt them
  in (README, "Updating base and sidecar images").
- **Python 3.13 to 3.15 on the control node.** depp now brings Ansible 15, which no
  longer runs on Python 3.12. There, an older `pip` only says `No matching distribution
  found for ansible==15.1.0`. An install with `pipx` stays on the Python it was made
  with. To change it: `pipx reinstall --python python3.13 depp`. A GitHub Actions job
  needs `runs-on: ubuntu-26.04`, as `ubuntu-24.04` has Python 3.12.
- depp now brings the exact versions of its Python packages, Ansible included.
  Before, the day of the install decided. In an environment shared with other
  packages, `pip` may report a conflict or change their versions: install depp with
  `pipx`, or into an environment of its own (README, "Install depp").

### Worth knowing

- Console output is unified now. On a terminal, task lines carry a
  `+`/`-`/`x` status marker in the margin; piped output and the run log keep
  the plain task lines byte for byte. The summary boxes lose their `====`
  frames everywhere — a title line and the indented details. depp's own
  lines (the banners, the summaries, the errors) are written to the run log
  under `$XDG_STATE_HOME/depp/runs/` as well, plain and in Ansible's line
  format, and every command that wrote one ends by printing its path on
  stderr. `FORCE_COLOR` now colours Ansible's lines as well as depp's, and
  every error line, `Interrupted.` included, starts with `Error:`. Update
  anything that parses depp's console output; exit statuses and the
  journal's fields are unchanged.

- `depp provision` puts the previous Apache vhost and site link back
  when `apachectl configtest` rejects the new ones. Before, they stayed on
  disk, and the next Apache restart failed for every site on the host. A host
  left that way by an earlier depp heals on the next successful provision.
  `apachectl configtest` now runs on every provision, so a broken file of
  another site on the host stops it, with Apache's error naming that file.

- `depp provision` names `-K, --ask-become-pass` when sudo on the host needs a
  password; before, it only said that a module failed. For this, sudo and what it
  starts now run with `LC_ALL=C`, so their messages are in English. An
  `ANSIBLE_BECOME_EXE` of your own still wins. Nothing to do.

- `depp provision` reloads Apache once mod_md has a new site's first
  certificate, waiting up to two minutes for it. Before, mod_md kept the
  certificate until Apache's next reload, and the site answered 503 with a
  self-signed certificate until the daily log rotation reloaded Apache. A
  host whose site still answers that way: run `depp provision` once. The
  generated vhost now pins `MDPrivateKeys RSA 2048` in its `<MDomainSet>`,
  mod_md's default, as provision finds the certificate by that key's file
  name. On a host without its own `MDPrivateKeys` nothing changes; on one
  whose host-wide `MDPrivateKeys` gave depp's sites another key type, their
  certificates become RSA ones.

- `depp deploy` leaves a `README.depp.txt` in `~/config/<app>/` on the host,
  which says that depp wrote the directory and links to depp. The generated
  systemd unit and Apache vhost name depp's URL in their header comment; the
  next deploy and provision rewrite them, no directive changes. Nothing to
  do.

- Task lines now name what a task works on (`Ensure the release directory
  exists: ~/config/myapp/releases`), list a loop's items below, and write the
  host's home as `~`. Many task names changed: update anything that matches
  depp's output or Ansible log by task name. `depp reset` now shows the
  volume listing on screen; before, it only reached the `-v` output and the
  run log.

- Every value depp hands to Ansible now arrives exactly as written: `.env`,
  `depp.toml`, `$DEPP_ACTOR`, `--to`. Before, Ansible rendered them as
  templates: `{{ … }}` was evaluated, on the machine running depp, and
  `{# … #}` dropped, so a generated secret containing `{#` arrived cut short.
  Redeploy if a value in `.env` contains `{{`, `{%` or `{#`.
- depp's temporary inventory has a private directory of its own. Before, it
  was a file in `/tmp`, and Ansible also loaded `/tmp/host_vars/` and
  `/tmp/group_vars/`: on a shared machine, another user could run code as the
  one running depp. Update depp there.

- New optional `[build.args]` table in `depp.toml`: per-deployment values that
  `depp deploy` passes to the image build as `--build-arg NAME=value` (not
  secret, they stay in the image's history). A project without it builds
  exactly as before. Older depp releases reject a `depp.toml` that uses it
  ("unknown key(s) in depp.toml: build").

- `depp deploy` now builds with `--build-arg VERSION=<image tag>` and
  `--build-arg COMMIT=<full SHA>`, so an image can report what it was built
  from even though `.git` is not in the build context. A Containerfile that
  declares neither is unaffected. One that already uses `ARG VERSION` or
  `ARG COMMIT` for something else, such as a base image tag, now gets depp's
  value: rename that `ARG`.
- The rsync transfers (the image on deploy, volumes on backup and restore)
  now verify the host key like every other depp connection. Before, Ansible's
  `synchronize` module ran them with host-key checking switched off, whatever
  `--host-key-policy` said. Nothing changes for a host already in
  `known_hosts`.
- `depp reset` stops the pod while it deletes the volume contents and starts
  it again afterwards; before, the pod kept running on the emptied volumes
  until the next deploy. `depp restore` now waits until the app serves after
  restarting it, like a deploy.
- Each deploy is recorded as a release under `~/config/<app>/releases/`, with
  a line in `~/config/<app>/history.log`. The images of the five newest
  releases stay on the host; before, every unused image was pruned. depp now
  builds with `--label depp.app=<app name>` to tell them apart; the label is
  constant, so it changes an app's image ID once, not per release.
- A deploy whose release fails the health check now puts the previous release
  back and still exits with status 1. Before, the failed release stayed
  running; `depp deploy --no-rollback` keeps that behaviour. A release is
  recorded on each successful deploy, so this works from the second deploy
  with this version on.
- A release on the host is named `<commit>-<image ID>` instead of `<commit>`:
  in `releases/`, `history.log`, `depp status` and the image's tag. Before, a
  rebuild of the same commit took the running release's tag, so a rollback put
  the failed image back. Releases recorded earlier keep their names;
  `depp rollback --to <commit>` finds both. Update a script that compares
  these names with a commit. On the machine that builds, the image is tagged
  `build-<commit>`. Images that lost their tag this way were never
  removed; the next deploy does it.
- `depp deploy` keeps the `.env` and `backups/` of every config dir in the
  project, and everything of that name below the project's `depp/`, out of the
  image build. Before, a `COPY . .` in a project without a `.containerignore`
  put them into the image. If yours did, rotate those secrets when others can
  read the image. A Containerfile that copies `depp/.env` on purpose fails: pass
  the value through `[build.args]`, or at runtime through `.env`.
- `podman auto-update` works for a pod deployed by depp: the generated systemd
  unit now tells Podman its name. The next `depp deploy` writes the line and enables
  `podman-auto-update.timer` for the deployment user when there is a container to
  update. A drop-in that sets `PODMAN_SYSTEMD_UNIT` can go. `depp rollback` to a
  release from before stops the updates until the next deploy.
- `depp deploy` and `depp doctor` refuse a `kube.yaml` with an
  `io.containers.autoupdate` annotation that would never work: for a container
  that does not exist, with a misspelled policy, or with `registry` for an image
  without a registry in its name, such as the one depp builds. The annotation for
  the whole Pod covers that one: name the containers with a public image one by
  one.
- `depp deploy` builds on the current base image: it looks for a newer one under
  the tag in `FROM`. Before, it stayed at the version first pulled on the machine
  that builds. The first deploy may therefore rebuild every layer and transfer
  more than usual. To stay on one version, name an exact tag or a digest.
- `[deploy] health_timeout` holds for an app that accepts connections but does
  not answer. Before, each of the tries could take 30 seconds, and a gate of 30
  seconds over 8 minutes. A request now has 10 seconds: a `health_path` that
  needs longer fails the deploy.
- `depp backup` and `depp restore` work while the pod is stopped or gone. Before,
  they refused, and an app that no longer started could not be restored.
- `depp provision` refuses a `pod_host_port` that another site on the host uses.
  Before, the new site showed the other one's app.
- `depp provision` refuses a `[host] user` that exists already and that depp
  did not create for this site. Before, it took the account over: locked its
  password, changed its home and authorized the depp key. A site whose fqdn changed
  is refused as well; the error names the `usermod` command that hands an account
  over on purpose.
- Two sites can no longer share one `[host] user`: `depp provision` accepts only the
  one that was provisioned last. The pod and the volumes of the other are in the
  shared user's home, so move them: `depp backup`, then
  `depp exec --host -- systemctl --user disable --now <app>`, name another
  `[host] user`, then `depp provision`, `depp deploy` and `depp restore`. Move a
  database as a dump (README, `depp backup`): `depp restore` only adds files, which
  would mix the old database with the new empty one.
- The health check also accepts 204, 303, 307 and 308. If your `health_path` answers
  with one of these, the deploy no longer fails.
- `depp deploy` and `depp rollback` now stop the running pod before they put the new
  `kube.yaml` in place. Before, after a new `metadata.name`, the old containers could
  run on beside the new pod, on the same volumes, which can destroy a database. If you ever renamed a
  pod, check that `depp exec --host -- podman pod ps` lists only one, and remove any
  other with `depp exec --host -- podman pod rm -f NAME`.
- A cancelled CI job (`SIGTERM`) or a closed terminal (`SIGHUP`) now ends depp like
  Ctrl-C, with exit status 143 or 129: Ansible stops and the temporary files are deleted. Before, the deploy
  went on in the background and the `.env` values stayed in `/tmp`. If your CI runner
  outlives its jobs, delete old `/tmp/depp-vars-*` and `/tmp/depp-image-*` there. In a
  CI script, start depp with `exec` (README, "CI/CD").
- A command that fails on the host exits with status 1, as README always said. Before,
  it passed on Ansible's status, usually 2 or 4: adjust a script that checks for those.
- `depp provision` installs rsync, without which the first deploy failed on a
  minimal Debian after the whole build.
- `depp deploy --connection local` no longer prunes unused images, which are
  the operator's own there.
- `depp rollback` after a failed `depp deploy --no-rollback` puts back the last
  release that passed its health check. Before, it skipped that one and put
  back the release before it, as if the last good release were the one running.
  The same goes for a `depp rollback` after one that failed its health check.
- `depp deploy` and `depp restore` no longer end with the `systemctl status`
  output; `depp status` shows it, with the pod, releases and history.
- Output is one line per task now. `-v` shows what depp printed before
  (Ansible's own output); the old `-v`, Ansible's `-vvv` debugging, is `-vv`.
- The host now keeps the last transferred image archive as
  `~/.cache/depp/<image_name>.tar` instead of deleting it, so the next deploy
  sends only what changed. That is one image-sized file per app on the host.

## 26.9.12

### Breaking

- `kube.yaml`: a container may no longer declare `hostPort`. It bound on all
  interfaces and bypassed Apache and TLS. Remove it; the pod is reachable
  through `127.0.0.1:<loopback_port>` only.

### Deprecated (still works, warns once per run)

- `[host] caddy_host_port` → `[host] loopback_port`, same meaning. Setting
  both is an error.

### Worth knowing

- `depp backup`, `depp restore` and `depp reset` now work for an image that
  runs as a non-root user: the remote rsync, listing and deletion run under
  `podman unshare`. Before, they failed with "Permission denied" on every
  file the container had written as a subuid. Restore no longer copies
  ownership from the backup (which carries the workstation's uid) but sets the
  volume's owner from `podman volume inspect`.
- Re-running `depp provision` rewrites the Apache vhost: `Define` lines at the
  top, the catch-all `ProxyPass` moved to the end of the block. No functional
  change unless the project ships `deploy/vhost.conf`. It also ensures Apache
  is enabled and running.
- `[host] user` is for hosts that are not provisioned yet. On a host that
  already runs the app under the fqdn-named user it is refused; see
  "Changing the deployment user" in the README. Do not run a 0.0.1 `depp`
  against a host provisioned with `[host] user`: it would create the
  fqdn-named user next to the real one.
