---
name: depp
description: Deploys a containerized project to a Debian host as a rootless Podman pod, behind Apache with TLS, with the depp command-line tool. Use when a project contains depp/depp.toml, or when asked to set up, deploy, update, roll back, debug, back up or restore an app with depp.
license: EUPL-1.2
compatibility: Needs the depp CLI, git, Podman and rsync, and SSH access to a Debian 13 host.
---

# Using depp

depp builds the project's image locally, copies it to a host and runs it there. The
pod is a Kubernetes manifest that the project's developer writes.

## Read the documentation first

`depp docs` prints the README of the installed version. It is long, so list its
sections and read the lines you need:

```bash
depp docs | grep -n '^##'
depp docs | sed -n '100,180p'
```

If depp is not installed, or too old to know `docs`, read its README on GitHub
(`tombreit/depp`), at the tag of the installed version. Never run `pip install depp`:
that name on PyPI belongs to another project.

## Set up a project

1. Ask your user for what you cannot know, and do not invent it: the hostname (`fqdn`),
   the contact address for the certificate, and a loopback port that is free on the
   host.
2. Read "Quick Start", "Project Layout" and "Deployment preflight", then write
   `depp/depp.toml`, `depp/kube.yaml` and, for secrets, `depp/.env`. Keep `.env` and
   `depp/backups/` out of git, and `/depp` out of the image.
3. Run `depp doctor` and fix what it names. It wants a committed working tree. Before
   the first `depp provision`, its checks of the host fail, as the account it logs in
   with does not exist yet; the checks of the project come first and must pass.
4. Your user provisions the host once, then `depp doctor` passes and you can offer the
   first deploy.

## What you may run

Without asking, as they change nothing on the host: `depp docs`, `depp doctor`,
`depp status`, `depp logs`, `depp provision --check`, `depp deploy --check` and
`depp backup`, which copies the app's data into `backups/` next to `depp.toml`.

Only after your user has agreed to this run on this host, then with `--yes`:

- `depp provision`: needs root on the host. If sudo asks for a password, your user runs
  it in their own terminal, with `-K, --ask-become-pass`.
- `depp deploy`: replaces the running release. Show the summary of
  `depp deploy --check` when you ask.
- `depp rollback`: also brings back the old `.env`, but not the old data.
- `depp restart`: the app is down for a moment.
- `depp restore RESTORE_PATH`: overwrites data.
- `depp reset`: deletes all data of the app.

`depp exec -- CMD` asks nobody. Use it freely to look, and ask before a command that
changes something, such as a database migration. Without a command it opens a shell.

## Never on your own

- `--host-key-policy insecure`, `--host-key-policy accept-new` or `--allow-dirty`: they
  weaken a check that your user relies on. Name the problem instead.
- Print or commit `depp/.env`, or show its values from the host: the environment of a
  container and every `configmap.yaml` below `~/config/` hold them.
- Put a secret into `[build.args]` or on a command line. See "Build args" and
  "`depp exec`".
- Edit on the host what depp generates there. Change the project and deploy.

## When something fails

- The exit status is 0 only on success. The error names the fix where depp knows it.
- A last line `Run log: …` on stderr names the file with the full output of every step.
- `depp status` shows what runs, and whether a release failed its health check.
- `depp logs -n 200` shows the app's log. `-f` never ends.
- A failed deploy puts the previous release back and removes the failed one's containers
  with their log. To look at them, ask for `depp deploy --no-rollback`.