# Config dir: one directory per app instance, named one way

Status: **2a–2c done; merge review open** · started 2026-12-05 · branch `config-dir`

## Context

depp finds a project's files by the *name* of a directory, `deploy/`
(`depp/layout.py`, `is_deploy_dir_layout`). `depp.toml` inside `deploy/`
means the files sit next to it and the build root is `..`. A `depp.toml`
anywhere else means the build root is its own directory and the files sit in
`<project_root>/deploy/`. The config is named three ways: a positional
`DEPLOY_TOML`, `-c FILE`, or auto-discovery (`./deploy/depp.toml`, then
`./depp.toml`).

The maintainer wants `depp/` as the convention, no hard-coded path, config
dirs that may live outside the project (e.g. `~/configs/myapp/`), and one
way to name a config.

## Decisions

| Decision | Why |
| --- | --- |
| The config dir is the directory holding `depp.toml`. `kube.yaml`, `.env`, `vhost.conf` and local `backups/` always live there. | One rule instead of a name-keyed one. It works the same in the project, at its root, or anywhere on disk. |
| `project_root` is required and must not be the config dir; an in-project `depp/` sets `project_root = ".."`. | No directory name is special, and the build root is visible in the toml. Merge review: a config dir that is the build context ships its `.env` and `backups/` in the image, so a toml at the project root is refused. |
| `-c/--config CONFIG_DIR` is the only way to name a config, and it takes a directory. The positional `DEPLOY_TOML` is removed. | Kamal (`-c`), flyctl (`-c`) and Compose (`-f`) each use one flag and no positional. The positional clashed with `restore RESTORE_PATH` and `exec -- CMD`. |
| Without `-c`, depp uses `./depp/` only: no parent-directory search, no `./depp.toml` fallback. | One default spot, like `fly.toml` in the current directory. |
| Old layouts stop with an error that names the fix; there is no fallback. | Few users. One lookup path in the code from day one. UPGRADING.md documents every move. |
| One instance per config dir. | Staging and production sharing `kube.yaml` is a separate feature (backlog). |

## Steps

Budget: about +60/−70 lines of non-test code. Tests and docs move a lot of
`deploy/` to `depp/`, mechanically.

### 2a. Lookup rule

Files: `depp/layout.py`, `depp/ansible_common/inventory.py`, `depp/cli.py`.

- [x] Remove `DEPLOY_DIR_NAME`, `is_deploy_dir_layout`,
  `default_project_root` and `resolve_deploy_dir` from `layout.py`.
- [x] Rename `DeppConfig.deploy_dir` to `config_dir` (`source_path.parent`).
  `project_root` defaults to `config_dir`; an explicit value is relative to
  the config dir, as today.
- [x] Migration error in `DeppConfig.from_mapping`. When `kube.yaml` is not
  in the config dir but `<project_root>/deploy/kube.yaml` exists, depp stops
  and names the move: put `kube.yaml`, `.env` and `vhost.conf` next to
  `depp.toml`. This catches the 0.0.1 root-toml layout and a separate
  config repo.
- [x] Build hint in `resolve_containerfile` (`cli.py`). When `project_root`
  is the config dir and the Containerfile is missing, the error adds: set
  `project_root = ".."` in [app] when the config dir sits inside the
  project. This catches today's `deploy/` layout once it is run with
  `-c deploy`.
- [x] The example's `depp.toml`, README "Project Layout" and UPGRADING.md
  (Breaking) follow; the test fixtures move their files next to the toml.
- [x] Rewrite `tests/test_layout.py` for: in-project `depp/` with `..`; a
  toml at the project root; an external dir with an absolute
  `project_root`; the migration error; the hint.

### 2b. One way to name the config

Files: `depp/cli.py`, `depp/layout.py`.

- [x] `_add_toml_arg`: drop the positional `toml_file` and keep
  `-c/--config CONFIG_DIR`. `restore RESTORE_PATH` no longer competes with
  an optional positional. `exec` keeps passing everything after `--`
  verbatim; only its comment changed.
- [x] `resolve_toml_path`: `-c DIR` means `DIR/depp.toml`, which must exist.
  A file given to `-c` is an error that names its directory.
- [x] Without `-c`, depp uses `./depp/depp.toml`. When that is missing, the
  error names the fix:
  - `./deploy/depp.toml` exists: `git mv deploy depp`, and add
    `project_root = ".."` to [app].
  - `./depp.toml` exists: run with `-c .`.
  - Neither: create `depp/depp.toml`, or name the config dir with `-c`.
- [x] `find_default_toml` becomes `missing_default_hint` in `layout.py`.
- [x] Update the module docstring and help texts: usage lines, `exec`'s
  "put -- before it", `restore`'s example path `depp/backups/…`.
- [x] The journal keeps its `"toml"` field unchanged.
- [x] Tests in `tests/test_cli_parsers.py` and `tests/test_cli_behavior.py`:
  `-c DIR`, `-c FILE` refused, the default, and the three default-lookup
  errors.
- [x] README usage lines, CLI Reference, `exec` and CI/CD; UPGRADING.md
  (Breaking).

### 2c. Renames and docs

- [x] Change `deploy/` to `depp/` in messages and docstrings:
  - `cli.py`;
  - `manifest.py` (`env_label`);
  - `vhost.py`;
  - the comment in `deploy.yml`;
  - the comments in `apache-vhost.conf.j2`, which become "the project's
    vhost.conf". This changes a comment in the generated vhost, so update
    `tests/expected/apache-vhost*.conf` and note it in UPGRADING.md.
- [x] `git mv examples/wagtail-postgres/deploy examples/wagtail-postgres/depp`
  and add `project_root = ".."` to its toml. Its README and
  `tests/test_manifest.py` follow.
- [x] Move test fixtures from `deploy/depp.toml` to `depp/` with
  `project_root = ".."`.
- [x] README:
  - Quick Start step 2: the `depp/` directory, and `project_root = ".."` in
    the toml.
  - "Project Layout" becomes one short section: the one rule, the explicit
    build root, a config dir elsewhere via `-c`, `.containerignore` with
    `/depp`, and gitignoring `depp/.env` and `depp/backups/`.
  - CI/CD: `depp deploy -c depp -y` and `depp/.env`.
  - The CLI Reference, every `[DEPLOY_TOML]` usage line, and every
    `deploy/…` mention.
  - Design Principles: `kube.yaml` lives in the config dir.
- [x] UPGRADING.md, under **Breaking**, with the exact commands:
  - `git mv deploy depp`, and add `project_root = ".."`;
  - root-toml and config-repo layouts: move `kube.yaml`, `.env` and
    `vhost.conf` next to `depp.toml`;
  - `-c` takes the directory, and the positional argument is gone (CI
    scripts change `-c deploy/depp.toml` to `-c depp`);
  - the vhost comment change on the next provision.
- [x] AGENTS.md: rewrite the "kube.yaml in the project's deploy directory"
  constraint.
- [x] Found on the way: the example's `COPY . .` had no `.containerignore`,
  so its `.env` went into the image. It now ships one (`.git`, `/depp`), and
  its `.gitignore` covers `/depp/backups/`.

## By hand and in CI/CD

- CI scripts change once: `-c deploy/depp.toml` becomes `-c depp`, and
  `deploy/.env` becomes `depp/.env`. The error message tells a job that was
  not updated what to change; the exit status is non-zero with the message
  on stderr.
- An external config dir in CI: check out the config repo too, and pass
  `-c` with an absolute `project_root` or one relative to the config dir.

## Verification

- `tox`.
- By hand, with `examples/wagtail-postgres` and `--connection local`:
  - [x] `depp doctor` from the project root (the default `./depp/`).
    `deploy --check` was not run: it builds the whole Wagtail image, and
    doctor goes through the same config loading, Containerfile and manifest
    checks;
  - [x] the same with `-c /tmp/elsewhere/myapp`, an external config dir with
    an absolute `project_root`;
  - [x] `-c depp/depp.toml`: error, naming `-c depp`;
  - [x] an old `deploy/` tree: error, naming `git mv deploy depp`;
  - [x] an old root-toml layout: the migration error;
  - [x] no TTY (`</dev/null | cat`) with `-y`: same results, plain output.

## Leftovers for the backlog (when this plan is dropped)

- Several instances of one project (staging and production) sharing
  `kube.yaml`, like Kamal's destinations.
- A `DEPP_CONFIG` env var as a second way to name the config: considered and
  not chosen (one way).
