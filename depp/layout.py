"""Where depp looks for a project's deployment files.

The config dir is the directory that holds ``depp.toml``. ``kube.yaml``, the
optional ``.env`` and ``vhost.snippet.conf``, and local backups live next to it,
wherever it is: inside the project (``depp/`` by convention) or anywhere else
on disk::

    myproject/
      Containerfile
      depp/
        depp.toml           # project_root = ".."
        kube.yaml
        .env                # optional secrets
        vhost.snippet.conf  # optional Apache directives

``[app] project_root``, the build context, is required: no directory name is
special. It must not be the config dir itself, and depp keeps the ``.env`` and
backups of every config dir inside it out of the build (``build_ignore``): they
would otherwise go into the image.
"""

import os
import re
from pathlib import Path

# Where depp looks for the config dir without -c: ./depp/.
CONFIG_DIR_NAME = "depp"
# Older depp's directory for these files; named by the errors that ask to move.
DEPLOY_DIR_NAME = "deploy"
TOML_FILENAME = "depp.toml"
KUBE_MANIFEST_FILENAME = "kube.yaml"
ENV_FILENAME = ".env"
VHOST_SNIPPET_FILENAME = "vhost.snippet.conf"
# Older depp's name for it; named by the errors that ask to rename.
OLD_VHOST_FILENAME = "vhost.conf"
BACKUPS_DIR_NAME = "backups"


def project_root_error(config_dir: Path, project_root: Path | None) -> str | None:
    """Why ``project_root`` will not do: missing, or the config dir itself."""
    move = (
        f"for a config dir inside the project, put {TOML_FILENAME}, "
        f"{KUBE_MANIFEST_FILENAME} and {ENV_FILENAME} into {CONFIG_DIR_NAME}/ "
        'and set project_root = ".." (see UPGRADING.md)'
    )
    if project_root is None:
        return f"[app] project_root, the build context, is required; {move}"
    if project_root == config_dir:
        return (
            "the config dir must not be the build context: its .env and backups "
            f"would go into the image; {move}"
        )
    return None


def legacy_files_error(config_dir: Path, project_root: Path) -> str | None:
    """Why the files must move, when they are still as older depp had them.

    An overlooked vhost.conf would silently take its lines out of the vhost on
    the next provision. A .env left behind needs no check here: a kube.yaml
    that references the generated ConfigMap fails without it.
    """
    # lexists: a link whose target was renamed counts too.
    if os.path.lexists(config_dir / OLD_VHOST_FILENAME):
        return (
            f"{config_dir / OLD_VHOST_FILENAME} is now named "
            f"{VHOST_SNIPPET_FILENAME}: rename it (see UPGRADING.md)"
        )
    legacy = project_root / DEPLOY_DIR_NAME
    left = [
        old
        for old, new in (
            (KUBE_MANIFEST_FILENAME, KUBE_MANIFEST_FILENAME),
            (OLD_VHOST_FILENAME, VHOST_SNIPPET_FILENAME),
            (VHOST_SNIPPET_FILENAME, VHOST_SNIPPET_FILENAME),
        )
        if (legacy / old).is_file() and not (config_dir / new).is_file()
    ]
    if not left:
        return None
    return (
        f"{' and '.join(left)} must sit next to {TOML_FILENAME}, in {config_dir}; "
        f"found in {legacy}. Move {KUBE_MANIFEST_FILENAME}, {ENV_FILENAME} and "
        f"{OLD_VHOST_FILENAME} (as {VHOST_SNIPPET_FILENAME}) there (see UPGRADING.md)."
    )


def missing_default_hint(cwd: Path) -> str:
    """What to do when ``./depp/depp.toml`` does not exist."""
    if (cwd / DEPLOY_DIR_NAME / TOML_FILENAME).is_file():
        return (
            f"{DEPLOY_DIR_NAME}/ is now {CONFIG_DIR_NAME}/: run `git mv "
            f'{DEPLOY_DIR_NAME} {CONFIG_DIR_NAME}` and add project_root = ".." '
            "to [app] (see UPGRADING.md)"
        )
    if (cwd / TOML_FILENAME).is_file():
        return (
            f"move {TOML_FILENAME}, {KUBE_MANIFEST_FILENAME}, {ENV_FILENAME} and "
            f"{OLD_VHOST_FILENAME} (as {VHOST_SNIPPET_FILENAME}) into "
            f"{CONFIG_DIR_NAME}/ and set "
            'project_root = ".." (see UPGRADING.md)'
        )
    return (
        f"create {CONFIG_DIR_NAME}/{TOML_FILENAME} (`depp docs` shows how), "
        "or name the config dir with -c"
    )


def build_ignore(project_root: Path, containerfile: Path) -> str:
    """The ignore file for the image build: the project's, plus depp's lines.

    ``COPY . .`` in a project whose ignore file misses a config dir would
    otherwise bake its secrets and database backups into the image. All config
    dirs count, not only the one deployed: staging must not ship the secrets of
    production. So does all of ``depp/``, their place by convention: a branch
    without an instance's depp.toml still has its git-ignored .env on disk. The
    last matching line wins, so depp's hold whatever the project's file says.
    """
    names = (ENV_FILENAME, BACKUPS_DIR_NAME)
    secrets = [
        (toml.parent / name).relative_to(project_root).as_posix()
        for toml in sorted(project_root.rglob(TOML_FILENAME))
        for name in names
    ]
    # Podman's own order, next to the Containerfile as it is configured, link
    # or not; --ignorefile replaces them all.
    candidates = [
        Path(f"{containerfile}.dockerignore"),
        Path(f"{containerfile}.containerignore"),
        project_root / ".containerignore",
        project_root / ".dockerignore",
    ]
    own = next((path.read_text() for path in candidates if path.is_file()), "")
    convention = [f"/{CONFIG_DIR_NAME}/**/{name}" for name in names]
    escaped = [re.sub(r"([*?[\\])", r"\\\1", path) for path in secrets]
    return "\n".join([own, *convention, *(f"/{path}" for path in escaped), ""])


def display_path(path: Path, project_root: Path) -> str:
    """``path`` relative to the project when inside it, absolute otherwise."""
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)
