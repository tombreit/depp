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


def find_default_toml(cwd: Path) -> Path | None:
    """``./deploy/depp.toml``, then ``./depp.toml``; None when neither exists."""
    for candidate in (cwd / DEPLOY_DIR_NAME / TOML_FILENAME, cwd / TOML_FILENAME):
        if candidate.is_file():
            return candidate
    return None


def display_path(path: Path, project_root: Path) -> str:
    """``path`` relative to the project when inside it, absolute otherwise."""
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)
