# host-readme — mark depp's files on the host as depp's

## Context

`depp deploy` writes `~/config/<app>/` (`kube.yaml`, `configmap.yaml`,
`history.log`, `releases/`) into the deploy user's home. The name `config`
says nothing about where the directory comes from, so someone who finds it on
a host has nothing to go on. Every other path depp writes already names depp
(`~/.cache/depp/`, `/etc/apache2/depp/`, `/var/www/depp/`). The generated vhost
starts with "Managed by depp" but gives no link, and the generated systemd
unit has no header at all.

The goal: anyone looking at these files learns that depp wrote them and finds
https://github.com/tombreit/depp.

## Decisions (agreed with the maintainer)

- **A sidecar file, no rename.** Each deploy writes
  `~/config/<app>/README.depp.txt`. This follows certbot, which leaves a plain
  `README` in `/etc/letsencrypt/live/`. Renaming `~/config/` to `~/depp/` would
  break things: the unit hard-codes `%h/config/<app>/`, and each of the five
  release snapshots holds a copy of that unit. A rollback to an older release
  would start nothing unless depp also moved existing hosts and rewrote the
  snapshots (~+50 YAML, plus errors from `status` and `rollback` on hosts that
  have not moved yet). The rename goes to the backlog.
- **The file name contains `depp`** (maintainer's choice), so `ls` and
  `find -name '*depp*'` show it, and it cannot be mistaken for an app's README.
- **Written by `deploy`, not `provision`.** `deploy` creates the directory and
  owns it, including in `--connection local` mode. It is not written into the
  home's root, where it could overwrite another file.
- **The README lists no files.** It says what depp is, which files the unit
  reads, and that the next deploy overwrites hand edits. For the full layout
  it links to the README's "Remote Directory Structure" section, so the text
  cannot drift from the docs.
- **Header comments.** The generated unit gets a header naming depp and its
  URL, and the vhost's existing header gets the URL too. These are comment
  changes only, deliberate per AGENTS.md: `tests/expected/` and UPGRADING.md
  are updated.

## Steps

Branch `host-readme`, cut from local `main`.

- [ ] **1. Plan commit.** Copy this plan to `PLANS/host-readme.md` and commit
  it as the branch's first commit. No backlog items move into it.
- [ ] **2. README.depp.txt** (~+15 YAML, ~+15 test, ~+5 docs)
  - `depp/ansible_deploy/deploy.yml`, in the remote block after "Copy
    kube.yaml": an `ansible.builtin.copy` with `content:` and
    `dest: "{{ remote_config_dir }}/README.depp.txt"`, `mode: "0644"`. The
    task name follows the existing pattern:
    `"Describe the directory in {{ remote_config_dir ~ '/README.depp.txt' }}"`.
    Draft text:
    ```
    This directory belongs to depp, which deploys the app "{{ app_name }}" to
    this account as a rootless Podman pod: https://github.com/tombreit/depp

    The systemd user unit ~/.config/systemd/user/{{ app_name }}.service starts
    the pod from kube.yaml and configmap.yaml here: keep them where they are.
    The next `depp deploy` overwrites them from the project's config dir, so a
    change made here by hand lasts only until then. history.log has a line for
    every deploy and rollback; releases/ holds what `depp rollback` puts back.

    Everything depp writes on a host:
    https://github.com/tombreit/depp#remote-directory-structure
    ```
  - Test in `tests/test_deployment.py`, in the style of
    `test_remote_image_archive_is_kept_as_rsync_basis`: find the task with
    `tests/playbook_tasks.py:all_tasks`, then assert its dest, that the
    content contains the URL and `{{ app_name }}`, and that it has no
    `no_log`.
  - README.md "Remote Directory Structure": add
    `README.depp.txt  # What this directory is; links to depp`.
  - UPGRADING.md, Unreleased → Worth knowing: the next deploy adds
    `~/config/<app>/README.depp.txt`; nothing to do.
  - Commit message, roughly: "Deploy: leave README.depp.txt in ~/config/<app>/,
    so whoever finds the directory on a host learns that depp wrote it".
- [ ] **3. Header comments** (~+3 template lines)
  - `depp/ansible_deploy/templates/kube-pod.service.j2`, before `[Unit]`:
    ```
    # Managed by depp (https://github.com/tombreit/depp): rewritten on every
    # `depp deploy`.
    ```
  - `depp/ansible_provisioning/templates/apache-vhost.conf.j2`: the first
    comment becomes "Managed by depp (https://github.com/tombreit/depp):
    rewritten on every `depp provision`. …", reflowed.
  - Regenerate `tests/expected/kube-pod.legacy.service` and
    `tests/expected/apache-vhost.legacy.conf`, then check the diff: comment
    lines only.
  - UPGRADING.md, Unreleased → Worth knowing: the unit and vhost headers name
    depp's URL. The next deploy and provision rewrite them; no directive
    changes. There is a precedent: the earlier "vhost comments no longer name
    deploy/vhost.conf" entry.
  - Commit message, roughly: "Unit and vhost: name depp's URL in the header,
    so a reader of a generated file can find where it comes from".
- [ ] **4. Merge review.** `/code-review` on `main...host-readme`, `tox`
  green, fix findings on the branch.
- [ ] **5. Drop the plan.** In `PLANS/backlog.md`:
  - Ideas: "Rename `~/config/<app>` to `~/depp/<app>`", with its cost (the
    snapshot units, migration, the status and rollback errors).
  - Decisions rows: the sidecar instead of a rename; the name contains depp;
    deploy writes the file, not provision; the file links to the layout
    instead of listing it.
  - Under "Test on a real host": one checkbox for the file and the headers.

  Then delete `PLANS/host-readme.md` in the same commit.

Budget: about +20 YAML and template lines, +15 test lines, +10 doc lines.

## Manual and CI/CD notes

Nothing new for CI: no prompt, no config key, no secret. The README holds no
secrets, so it is 0644 and needs no `no_log`.

## Verification

- `tox` (pytest including `test_expected_renders`, ruff, ansible-lint).
- `pytest tests/test_deployment.py tests/test_expected_renders.py -q` while
  working.
- On a host, by the maintainer or in the backlog's real-host run: deploy
  `examples/wagtail-postgres`, then check:
  - `cat ~/config/<app>/README.depp.txt` shows the text.
  - `systemctl --user cat <app>` starts with the header.
  - A second deploy reports the README task as `ok`.
  - `head -3 /etc/apache2/sites-available/<fqdn>.conf` shows the URL after
    `depp provision`.

## Git

When this is done, the maintainer runs
`git switch main && git merge --ff-only host-readme` and pushes. Agents
don't push.
