"""Where depp looks for a project's deployment files.

The config dir is the directory that holds ``depp.toml``. ``kube.yaml``, the
optional ``.env`` and ``vhost.conf``, and local backups live next to it,
wherever it is: inside the project (``depp/`` by convention), at its root,
or anywhere else on disk::

    myproject/
      Containerfile
      depp/
        depp.toml      # project_root = ".."
        kube.yaml
        .env           # optional secrets
        vhost.conf     # optional Apache directives

``[app] project_root``, the build context, defaults to the config dir
itself: no directory name is special.
"""

from pathlib import Path

# Where depp looks for the config dir without -c: ./depp/.
CONFIG_DIR_NAME = "depp"
# Older depp's directory for these files; named by the errors that ask to move.
DEPLOY_DIR_NAME = "deploy"
TOML_FILENAME = "depp.toml"
KUBE_MANIFEST_FILENAME = "kube.yaml"
ENV_FILENAME = ".env"
VHOST_SNIPPET_FILENAME = "vhost.conf"


def legacy_files_error(config_dir: Path, project_root: Path) -> str | None:
    """Why the files must move, when they are still where older depp kept them."""
    legacy = project_root / DEPLOY_DIR_NAME
    if (config_dir / KUBE_MANIFEST_FILENAME).is_file() or not (
        legacy / KUBE_MANIFEST_FILENAME
    ).is_file():
        return None
    return (
        f"{KUBE_MANIFEST_FILENAME} must sit next to {TOML_FILENAME}, in {config_dir}; "
        f"it is in {legacy}. Move {KUBE_MANIFEST_FILENAME}, {ENV_FILENAME} and "
        f"{VHOST_SNIPPET_FILENAME} there (see UPGRADING.md)."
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
        return f"for the {TOML_FILENAME} here, run with -c ."
    return f"create {CONFIG_DIR_NAME}/{TOML_FILENAME}, or name the config dir with -c"


def display_path(path: Path, project_root: Path) -> str:
    """``path`` relative to the project when inside it, absolute otherwise."""
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)
