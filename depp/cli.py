#!/usr/bin/env python3
"""
depp — DEployment and Provisioning Python wrapper

Usage:
    depp provision            # provision host
    depp provision --check    # dry-run (no changes)
    depp deploy               # deploy
    depp deploy --check       # dry-run (builds locally, host unchanged)
    depp rollback             # put back the previous release
    depp restart              # restart the pod behind the health gate
    depp status               # unit, pod, releases and history
    depp backup               # pull volume contents to local backups/
    depp restore PATH         # push a local backup back to the host
    depp reset                # delete volume contents (backup first)
    depp doctor               # validate project and target readiness
    depp exec -- CMD          # run command in container (TTY if any)
    depp exec                 # interactive shell in container
    depp exec --host          # interactive shell on host
    depp logs -f              # follow the app container's log
    depp docs                 # print the README of this version

Every command reads the config dir, the directory holding depp.toml:
./depp/, or the one given with -c CONFIG_DIR.
"""

import argparse
import datetime
import getpass
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from importlib.metadata import metadata as _pkg_metadata
from importlib.metadata import version as _pkg_version
from pathlib import Path

from depp import log
from depp.ansible_common.inventory import (
    CONNECTION_MODES,
    DEFAULT_ACME_CERTIFICATE_AUTHORITY,
    DeppConfig,
    build_backup_inventory,
    build_inventory,
    build_provisioning_inventory,
    build_restore_inventory,
)
from depp.ansible_common.runner import run_ansible_playbook
from depp.ansible_common.ssh import (
    HOST_KEY_POLICIES,
    depp_ssh_key,
    host_key_options,
    identity_options,
)
from depp.configmap import render_configmap
from depp.doctor import DoctorCheck, control_node_checks
from depp.layout import (
    BACKUPS_DIR_NAME,
    CONFIG_DIR_NAME,
    TOML_FILENAME,
    build_ignore,
    missing_default_hint,
)
from depp.manifest import (
    ManifestError,
    auto_updated_containers,
    default_auto_updates,
    parse_kube_manifest,
    validate_deploy_manifest,
)
from depp.vhost import (
    VhostSnippetError,
    unlimited_proxy_passes,
    validate_vhost_snippet,
)

EXIT_SUCCESS = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

# A cancelled CI job, a closed terminal. By default, they would end depp on the
# spot: Ansible would go on with the deploy, and the variables, secrets included,
# would stay in the temp dir.
TERMINATING_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


class CommandError(Exception):
    """A command cannot go on; main() prints the message and exits with code.

    Helpers raise it instead of calling sys.exit(), so the exit status and the
    "Error:" prefix are decided in one place.
    """

    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code


class ConfirmationUnavailableError(CommandError):
    """Raised when a command needs confirmation but stdin cannot provide it."""


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


def _read_version() -> str:
    try:
        return _pkg_version("depp")
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def load_toml_config(toml_path: Path) -> dict:
    """Load and parse the TOML configuration file.

    Raises:
        CommandError: If the file is missing or cannot be parsed.
    """
    if not toml_path.exists():
        raise CommandError(f"Configuration file not found: {toml_path}")

    try:
        with toml_path.open("rb") as fh:
            return tomllib.load(fh)
    except Exception as e:
        raise CommandError(f"Failed to parse TOML file: {e}") from e


def build_inventory_or_exit(builder, *args):
    """Call an inventory builder, turning config ValueErrors into clean exits.

    The builders in ``ansible_common.inventory`` raise ``ValueError`` for
    missing or invalid depp.toml fields; without this wrapper the user would
    see a raw traceback instead of an error message.
    """
    try:
        return builder(*args)
    except ValueError as e:
        raise CommandError(str(e)) from e


def resolve_toml_path(args: argparse.Namespace) -> Path:
    """The depp.toml of the config dir given with -c, else of ./depp/."""
    config_dir = getattr(args, "config", None)
    if config_dir is None:
        default = Path.cwd() / CONFIG_DIR_NAME / TOML_FILENAME
        if not default.is_file():
            raise CommandError(
                f"no {CONFIG_DIR_NAME}/{TOML_FILENAME} in {Path.cwd()}; "
                f"{missing_default_hint(Path.cwd())}"
            )
        return default.resolve()
    if config_dir.is_file() or config_dir.suffix == ".toml":
        if config_dir.name != TOML_FILENAME:
            # deploy/staging.toml: its parent may hold another instance's
            # depp.toml, so do not suggest it.
            raise CommandError(
                f"-c takes a config dir holding {TOML_FILENAME}, not {config_dir}: "
                "each instance has a directory of its own, e.g. "
                f"{config_dir.with_suffix('')}/{TOML_FILENAME}",
                EXIT_USAGE,
            )
        raise CommandError(
            f"-c takes the config dir, not a file: -c {config_dir.parent}", EXIT_USAGE
        )
    toml_path = config_dir.resolve() / TOML_FILENAME
    if not toml_path.is_file():
        raise CommandError(f"no {TOML_FILENAME} in {config_dir.resolve()}")
    return toml_path


def operator_config_path() -> Path:
    """``$XDG_CONFIG_HOME/depp.toml``, falling back to ``~/.config/depp.toml``."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "depp.toml"


def load_operator_acme(path: Path | None) -> dict:
    """Return the ``[acme]`` table of the operator config, or ``{}`` if absent.

    The operator config (default ``~/.config/depp.toml``) holds per-user ACME
    settings — e.g. the External Account Binding secret — that span projects
    and should not live in a project repo. Its keys are merged as-is over the
    project's ``[acme]`` section, the operator value winning.

    ``path=None`` uses the default location and returns ``{}`` when the file
    does not exist; an explicitly given path (``--secrets``) must exist.
    """
    explicit = path is not None
    cfg = (path or operator_config_path()).expanduser()
    if not cfg.is_file():
        if explicit:
            raise CommandError(f"operator config not found: {cfg}")
        return {}
    if cfg.stat().st_mode & 0o077:
        log.warn(
            f"{cfg} is accessible by group/others but holds secrets; "
            f"consider: chmod 600 {cfg}"
        )
    try:
        with cfg.open("rb") as fh:
            data = tomllib.load(fh)
    except Exception as e:
        raise CommandError(f"failed to parse operator config {cfg}: {e}") from e
    acme = data.get("acme", {})
    if not isinstance(acme, dict):
        raise CommandError(f"[acme] in operator config {cfg} must be a table")
    return acme


# Deprecation notices already printed in this process. ``restore`` and
# ``reset`` load the project twice (once for the pre-flight backup), and the
# operator should read each notice once, not once per playbook.
_PRINTED_DEPRECATIONS: set[str] = set()


def load_project(args: argparse.Namespace) -> tuple[Path, DeppConfig, str, str]:
    """Resolve and parse the project depp.toml every subcommand starts from.

    Returns ``(toml_path, config, fqdn, app_name)``; exits with a validation
    error when the unified configuration model cannot be constructed.
    """
    toml_path = resolve_toml_path(args)
    toml_data = load_toml_config(toml_path)
    try:
        config = DeppConfig.from_mapping(toml_path, toml_data)
    except ValueError as error:
        raise CommandError(str(error)) from error
    for notice in config.deprecations:
        if notice not in _PRINTED_DEPRECATIONS:
            _PRINTED_DEPRECATIONS.add(notice)
            log.warn(notice)
    # For the journal line main() writes once the command is done.
    args.journal = {
        "toml": str(toml_path),
        "app": config.app.name,
        "fqdn": config.host.fqdn,
    }
    return toml_path, config, config.host.fqdn, config.app.name


def release_actor() -> str:
    """Who deploys, for the host's release history: ``$DEPP_ACTOR`` or user@host.

    A CI job sets ``DEPP_ACTOR`` to something a reader can follow up, such as
    the pipeline user and run; the runner's own account says little. One line,
    whatever it is set to: the history has a line per release.
    """
    if actor := " ".join(os.environ.get("DEPP_ACTOR", "").split()):
        return actor
    try:
        user = getpass.getuser()
    except Exception:  # no USER/LOGNAME and no passwd entry (some containers)
        user = "unknown"
    return f"{user}@{socket.gethostname()}"


def ssh_connection_string(
    fqdn: str,
    host_key_policy: str = "strict",
    connection: str = "ssh",
    user: str | None = None,
) -> str:
    """The ssh invocation Ansible derives from the inventory.

    With ``user`` (deploy, backup, restore, exec): the depp key and that
    account. Without (provisioning): the deploy user does not exist yet, so the
    inventory names no user and no key, and ssh runs as the operator's own
    account through their ssh config — matching ``_apply_connection`` in
    ``ansible_common.inventory``.
    """
    if connection == "local":
        return "local (current user)"
    if user is None:
        argv = ["ssh", *host_key_options(host_key_policy), fqdn]
        return f"{shlex.join(argv)} (your own account, via your ssh config)"
    key = depp_ssh_key()
    return shlex.join(
        [
            "ssh",
            "-i",
            key,
            *identity_options(key),
            *host_key_options(host_key_policy),
            f"{user}@{fqdn}",
        ]
    )


# When --yes is right. An AI agent has no terminal either: told only to rerun with
# --yes, it would, and `depp reset` deletes the app's data.
YES_IS_FOR = "in CI, or as an AI agent once your user has agreed"


def confirm(prompt: str) -> bool:
    """Ask a y/N question on stdin; True only on an explicit 'y'."""
    require_confirmation_input(skip=False)
    print()
    print(f"{prompt} [y/N] ", end="", flush=True)
    answer = sys.stdin.readline()
    if answer == "":
        print()
        raise ConfirmationUnavailableError(
            f"confirmation input closed; rerun with --yes {YES_IS_FOR}"
        )
    return answer.strip().lower() == "y"


def require_confirmation_input(*, skip: bool) -> None:
    """Fail before side effects when a command will need an interactive answer."""
    if not skip and not sys.stdin.isatty():
        raise ConfirmationUnavailableError(
            "confirmation requires an interactive terminal; "
            f"rerun with --yes {YES_IS_FOR}"
        )


# ---------------------------------------------------------------------------
# Provisioning helpers
# ---------------------------------------------------------------------------


def check_vhost_snippet(snippet: Path) -> None:
    """Raise VhostSnippetError on an unusable vhost.conf; warn of missing limits."""
    validate_vhost_snippet(snippet)
    for line in unlimited_proxy_passes(snippet):
        log.warn(
            f"{snippet.name}: '{line}' can take all of Apache's threads from the "
            "other sites on the host. Add a limit to that line, such as "
            "max=5 acquire=100 (UPGRADING.md)."
        )


def apache_snippet_path(fqdn: str) -> str:
    """Where provision.yml installs the project's vhost.conf; mirrors its play vars."""
    return f"/etc/apache2/depp/{fqdn}.vhost.conf"


def run_provisioning(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.check or args.yes)
    toml_path, config, hostname, _app_name = load_project(args)

    acme = load_operator_acme(args.secrets)
    if acme:
        try:
            config = config.with_acme_overrides(acme)
        except ValueError as error:
            log.error(str(error))
            return EXIT_ERROR

    inventory = build_inventory_or_exit(
        build_provisioning_inventory, config, args.connection
    )
    host_vars = inventory["all"]["hosts"][hostname]

    extra_vars: dict[str, str] = {}
    snippet = config.vhost_snippet
    if snippet.exists():
        try:
            check_vhost_snippet(snippet)
        except VhostSnippetError as error:
            log.error(str(error))
            return EXIT_ERROR
        extra_vars["vhost_extra_src"] = str(snippet)

    deploy_user = config.host.user
    limits = config.limits
    # Provisioning runs as the operator with sudo; the deploy user is what it
    # creates, not what it connects as.
    connection = ssh_connection_string(hostname, args.host_key_policy, args.connection)
    lines = [
        f"Configuration file: {toml_path}",
        f"Connection: {connection}",
        f"Deployment user: {deploy_user} (created on the host; used by deploy/exec)",
        "",
        "What will be done:",
        f"  ✓ Create deployment user {deploy_user}",
        f"  ✓ Authorize {depp_ssh_key()} (generated locally if missing) "
        f"for user {deploy_user}",
        f"  ✓ Limit {deploy_user} to {limits.memory} of memory"
        + (f" and {limits.cpu_quota} of a CPU" if limits.cpu_quota else ""),
        "  ✓ Install podman for rootless containers, and rsync",
        "  ✓ Configure Apache reverse proxy → "
        f"127.0.0.1:{host_vars['host_loopback_port']}",
    ]
    if snippet.exists():
        lines.append(
            f"  ✓ Install Apache vhost snippet {config.display(snippet)} → "
            f"{apache_snippet_path(hostname)} (root-parsed Apache config)"
        )
    if host_vars.get("acme_external_account_binding"):
        lines.append("  ✓ Configure ACME External Account Binding")
    if (
        host_vars.get("acme_certificate_authority")
        != DEFAULT_ACME_CERTIFICATE_AUTHORITY
    ):
        lines.append(
            f"  ✓ Use ACME certificate authority "
            f"{host_vars['acme_certificate_authority']}"
        )
    else:
        lines += [
            "",
            "⚠ ACME certificate authority: Let's Encrypt STAGING (the default).",
            "  Certificates will NOT be trusted by browsers. For production, set:",
            "    [acme]",
            '    certificate_authority = "https://acme-v02.api.letsencrypt.org/directory"',
        ]
    lines.append("")
    log.summary(f"Host Provisioning Summary for {hostname}", lines)

    if not args.check and not args.yes:
        hint = (
            ""
            if args.ask_become_pass
            else " (add -K, --ask-become-pass if sudo needs a password there)"
        )
        if not confirm(
            f"Do you want to provision {hostname}? "
            f"This requires elevated privileges{hint}."
        ):
            log.info("Provisioning cancelled.")
            return EXIT_SUCCESS

    playbook = (
        Path(__file__).resolve().parent / "ansible_provisioning" / "provision.yml"
    )

    log.info(f"Provisioning {hostname} with elevated privileges...")

    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars=extra_vars,
        check_mode=args.check,
        verbose=args.verbose,
        ask_become_pass=args.ask_become_pass,
        host_key_policy=args.host_key_policy,
    )


# ---------------------------------------------------------------------------
# Deployment helpers
# ---------------------------------------------------------------------------


def get_git_info(project_root: Path) -> tuple[str, str]:
    """Get the full git SHA and commit message from the project repository."""
    try:
        commit_hash = subprocess.check_output(
            ["git", "-C", str(project_root), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()

        commit_message = subprocess.check_output(
            ["git", "-C", str(project_root), "log", "-1", "--pretty=%s", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()

        return commit_hash, commit_message
    except FileNotFoundError:
        raise CommandError("git executable not found.") from None
    except subprocess.CalledProcessError:
        raise CommandError(
            "Could not determine git HEAD in project directory."
        ) from None


def check_git_dirty(project_root: Path) -> bool:
    """Return True if the git working tree has uncommitted changes.

    If git status cannot be determined at all, warn and err on the side of
    "dirty" so deployment is rejected unless the user explicitly allows an
    uncommitted source tree.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(project_root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        log.warn("git not found; treating working tree as dirty.")
        return True
    if result.returncode != 0:
        log.warn(
            "could not determine git status "
            f"({result.stderr.strip() or 'unknown error'}); "
            "treating working tree as dirty."
        )
        return True
    return bool(result.stdout.strip())


def deployment_version(commit_hash: str, git_dirty: bool) -> str:
    """Return an immutable image tag component for the current source tree."""
    if not git_dirty:
        return commit_hash
    return f"{commit_hash}-dirty-{uuid.uuid4().hex[:12]}"


def resolve_containerfile(project_root: Path, config: DeppConfig) -> Path:
    """Resolve and validate the build file inside ``project_root``."""
    configured = config.app.containerfile

    relative_path = Path(configured)
    if relative_path.is_absolute():
        raise ValueError("'containerfile' in [app] must be relative to project_root")

    containerfile = (project_root / relative_path).resolve()
    if not containerfile.is_relative_to(project_root):
        raise ValueError("'containerfile' in [app] must stay inside project_root")
    if not containerfile.is_file():
        raise ValueError(f"Containerfile not found: {containerfile}")
    return containerfile


def validate_project_inputs(config: DeppConfig):
    """Validate deployment files once for deploy and doctor."""
    project_root = config.app.project_root
    kube_file = config.kube_manifest
    env_path = config.env_file
    containerfile = resolve_containerfile(project_root, config)
    manifest = validate_deploy_manifest(
        kube_file,
        image_name=config.app.image_name,
        has_env_file=env_path.exists(),
        env_label=config.display(env_path),
    )
    configmap_yaml = None
    if env_path.exists():
        configmap_yaml = render_configmap(f"{config.app.image_name}-config", env_path)
    return containerfile, kube_file, env_path, manifest, configmap_yaml


def run_deployment(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.check or args.yes)
    toml_path, config, fqdn, app_name = load_project(args)
    image_name = config.app.image_name

    project_root = config.app.project_root
    commit_hash, app_message = get_git_info(project_root)
    git_dirty = check_git_dirty(project_root)

    if git_dirty and not args.check and not args.allow_dirty:
        log.error(
            "The project has uncommitted changes. Commit or stash them, "
            "or pass --allow-dirty to deploy this source tree explicitly."
        )
        return 1

    app_version = deployment_version(commit_hash, git_dirty)
    args.journal_version = app_version

    inventory = build_inventory_or_exit(build_inventory, config, args.connection)
    try:
        (
            containerfile,
            kube_file,
            env_path,
            manifest,
            configmap_yaml,
        ) = validate_project_inputs(config)
        ignore = build_ignore(project_root, project_root / config.app.containerfile)
    except (OSError, ValueError) as error:
        log.error(str(error))
        return EXIT_ERROR

    if env_path.exists() and env_path.stat().st_mode & 0o077:
        log.warn(
            f"{env_path} contains deployment secrets but is "
            "accessible by group/others; consider: chmod 600 "
            f"{env_path}"
        )
    pod_name = manifest.pod_name
    containers = manifest.container_names
    pvc_volumes = manifest.pvc_claim_names
    # With --connection local, the timer that updates them is the operator's.
    auto_update, auto_update_defaults, not_updated = [], [], []
    if args.connection != "local":
        auto_update_defaults, not_updated = default_auto_updates(manifest)
        auto_update = auto_updated_containers(manifest) + auto_update_defaults

    max_message_length = 60
    display_message = (
        app_message[:max_message_length] + "..."
        if len(app_message) > max_message_length
        else app_message
    )
    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    lines = [f"App:        {app_name}"]
    if image_name and image_name != app_name:
        lines.append(f"Image:      {image_name}")
    lines += [
        f"Git:        {app_version} ({'dirty' if git_dirty else 'clean'}) "
        f"{display_message}",
        f"Project:    {project_root}",
        f"Build file: {containerfile.relative_to(project_root)}",
    ]
    # Baked into the image, so a wrong value is worth catching before the build.
    # Not secret (README), one per line because values may contain commas.
    for index, (name, value) in enumerate(config.build.args):
        lines.append(f"{'Build args:' if index == 0 else '':<12}{name}={value}")
    lines += [
        f"Target:     {fqdn}",
        f"Connection: {connection}",
        f"Env file:   {config.display(env_path) if env_path.exists() else 'none'}",
        f"Kube:       {config.display(kube_file)} (systemd unit generated by depp)",
    ]
    if auto_update:
        lines.append(f"Updates:    {', '.join(auto_update)} (nightly, by Podman)")
    if not_updated:
        lines.append(
            f"No updates: {', '.join(not_updated)} "
            '(README, "Updating base and sidecar images")'
        )
    log.summary(f"Deployment Summary for {fqdn}", lines)

    if not args.check and not args.yes:
        if not confirm(f"Do you want to deploy to {fqdn}?"):
            log.info("Deployment cancelled.")
            return EXIT_SUCCESS

    playbook = Path(__file__).resolve().parent / "ansible_deploy" / "deploy.yml"

    private_vars = {}
    if configmap_yaml is not None:
        private_vars["configmap_yaml"] = configmap_yaml

    # Private per-run directory for the image archive (and the build's ignore
    # file): not a predictable, shared /tmp path. Removed after the
    # playbook run (deploy.yml also deletes the tar itself in its always:
    # section).
    local_archive_dir = tempfile.mkdtemp(prefix="depp-image-")

    extra_vars = {
        "app_version": app_version,
        "app_commit": commit_hash,
        "local_repo_path": str(project_root),
        "local_kube_file": str(kube_file),
        "local_archive_dir": local_archive_dir,
        "build_ignorefile": str(Path(local_archive_dir) / "containerignore"),
        "release_actor": release_actor(),
        "depp_version": _read_version(),
        "auto_rollback": not args.no_rollback,
        "auto_update": bool(auto_update),
        "auto_update_defaults": auto_update_defaults,
    }

    # Pre-create the named volumes the pod declares (framework-neutral; no
    # hardcoded -private/-media assumption). podman kube play would auto-create
    # missing PVCs anyway, but pre-creating surfaces problems earlier.
    if pvc_volumes:
        extra_vars["pvc_volumes"] = pvc_volumes

    log.info(f"Deploying {app_name}@{app_version} to {fqdn}...")

    try:
        Path(extra_vars["build_ignorefile"]).write_text(ignore)
        rc = run_ansible_playbook(
            playbook_path=playbook,
            inventory=inventory,
            extra_vars=extra_vars,
            check_mode=args.check,
            verbose=args.verbose,
            private_vars=private_vars,
            host_key_policy=args.host_key_policy,
        )
    finally:
        shutil.rmtree(local_archive_dir, ignore_errors=True)

    if rc == 0 and not args.check:
        health_path = inventory["all"]["hosts"][fqdn]["health_path"]
        pod_line = f"Pod:         {pod_name or app_name}"
        if containers:
            pod_line += f" — containers: {', '.join(containers)}"
        health_line = "Health:      OK"
        if health_path != "/":
            health_line += f" ({health_path})"
        log.summary(
            "Deployment successful",
            [
                f"App:         {app_name} @ {app_version}",
                f"Service:     {app_name}.service (systemd user unit)",
                pod_line,
                health_line,
                f"URL:         https://{fqdn}",
            ],
            ok=True,
        )

    return rc


def run_rollback(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.yes)
    toml_path, config, fqdn, app_name = load_project(args)
    inventory = build_inventory_or_exit(build_inventory, config, args.connection)

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    log.summary(
        f"Rollback Summary for {fqdn}",
        [
            f"Configuration file: {toml_path}",
            f"App:                {app_name}",
            f"Connection:         {connection}",
            f"Roll back to:       {args.to or 'the release before the current one'}",
            "",
            "Puts back that release's image, kube.yaml, ConfigMap (.env) and",
            "systemd unit, restarts the pod and waits until the app serves.",
            "Volumes are NOT rolled back: data and applied migrations stay.",
        ],
    )

    if not args.yes and not confirm(f"Roll back {app_name} on {fqdn}?"):
        log.info("Rollback cancelled.")
        return EXIT_SUCCESS

    playbook = Path(__file__).resolve().parent / "ansible_deploy" / "rollback.yml"
    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={
            "rollback_to": args.to or "",
            "release_actor": release_actor(),
            "depp_version": _read_version(),
        },
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


def run_restart(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.yes)
    toml_path, config, fqdn, app_name = load_project(args)
    inventory = build_inventory_or_exit(build_inventory, config, args.connection)

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    log.summary(
        f"Restart Summary for {fqdn}",
        [
            f"Configuration file: {toml_path}",
            f"App:                {app_name}",
            f"Connection:         {connection}",
            "",
            "Restarts the pod and waits until the app serves; until then the",
            "site shows the maintenance page.",
        ],
    )

    if not args.yes and not confirm(f"Restart {app_name} on {fqdn}?"):
        log.info("Restart cancelled.")
        return EXIT_SUCCESS

    playbook = Path(__file__).resolve().parent / "ansible_deploy" / "restart.yml"
    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


def run_status(args: argparse.Namespace) -> int:
    toml_path, config, fqdn, app_name = load_project(args)
    pod_name, _volumes = backup_volumes(toml_path, config)
    inventory = build_inventory_or_exit(build_inventory, config, args.connection)

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    log.summary(
        f"Status of {app_name} on {fqdn}",
        [f"Configuration file: {toml_path}", f"Connection:         {connection}"],
    )

    playbook = Path(__file__).resolve().parent / "ansible_deploy" / "status.yml"
    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={"pod_name": pod_name or app_name},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


# ---------------------------------------------------------------------------
# Backup helpers
# ---------------------------------------------------------------------------


def backup_volumes(toml_path: Path, config: DeppConfig) -> tuple[str, list[str]]:
    """Resolve the pod name and the named volumes to back up / restore / reset.

    kube.yaml is the single source of truth: the pod is named after the
    manifest's metadata.name (that is what podman kube play uses, which may
    differ from [app].name), and depp backs up every persistentVolumeClaim
    the pod declares. Ephemeral volumes (emptyDir, configMap) are not PVCs
    and are therefore naturally excluded. Reuses ``parse_kube_manifest``.
    """
    try:
        pod_name, _containers, pvcs = parse_kube_manifest(config.kube_manifest)
    except ManifestError as error:
        raise CommandError(str(error)) from error
    return pod_name, pvcs


def pvc_volumes_or_exit(
    toml_path: Path, config: DeppConfig, verb: str
) -> tuple[str, list[str]]:
    """Resolve the pod name and PVC volumes, exiting when the pod declares none."""
    pod_name, volumes = backup_volumes(toml_path, config)
    if not volumes:
        raise CommandError(
            "No persistentVolumeClaims declared in "
            f"{config.display(config.kube_manifest)} — nothing to {verb}."
        )
    return pod_name, volumes


def run_backup(args: argparse.Namespace) -> int:
    import datetime

    toml_path, config, fqdn, app_name = load_project(args)

    pod_name, backup_dirs = backup_volumes(toml_path, config)
    if not backup_dirs:
        log.warn(
            "No persistentVolumeClaims declared in "
            f"{config.display(config.kube_manifest)} — nothing to back up."
        )
        return 0

    # UTC with an explicit Z suffix, so backup directories sort consistently
    # regardless of the workstation's timezone or DST changes.
    timestamp = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H%M%SZ")
    # Anchored to depp.toml rather than the process working directory, so a
    # backup always lands next to the project it came from instead of wherever
    # the operator happened to be. Backups hold whole volumes — databases and
    # uploaded media — so the tree is owner-only.
    backup_local_dest = toml_path.parent / BACKUPS_DIR_NAME / fqdn / timestamp
    # mkdir(mode=...) only applies to the leaf, so create each level we own
    # explicitly — otherwise "backups/" and the per-host directory below it
    # stay world-listable and leak which hosts have been backed up.
    for directory in (
        backup_local_dest.parent.parent,
        backup_local_dest.parent,
        backup_local_dest,
    ):
        directory.mkdir(exist_ok=True, mode=0o700)

    inventory = build_inventory_or_exit(
        build_backup_inventory,
        config,
        str(backup_local_dest.resolve()),
        backup_dirs,
        pod_name,
        args.connection,
    )

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    log.summary(
        f"Backup Summary for {fqdn}",
        [
            f"Configuration file: {toml_path}",
            f"App:                {app_name}",
            f"Connection:         {connection}",
            f"Destination:        {backup_local_dest}",
            "Volumes to back up:",
            *[f"  - {d}" for d in backup_dirs],
        ],
    )

    playbook = Path(__file__).resolve().parent / "ansible_backup" / "backup.yml"

    log.info(f"Backing up {app_name} from {fqdn} into {backup_local_dest} ...")

    rc = run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )
    if rc != 0:
        # Don't leave an empty timestamped dir behind after a failed run.
        # rmdir only removes empty directories, so partial data survives.
        try:
            backup_local_dest.rmdir()
        except OSError:
            pass
    return rc


# ---------------------------------------------------------------------------
# Restore helpers
# ---------------------------------------------------------------------------


def run_restore(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.yes)
    toml_path, config, fqdn, app_name = load_project(args)

    pod_name, backup_dirs = pvc_volumes_or_exit(toml_path, config, "restore")

    restore_path = args.restore_path.resolve()
    if not restore_path.is_dir():
        log.error(f"Restore path not found: {restore_path}")
        return 1

    restore_dirs = [entry for entry in backup_dirs if (restore_path / entry).is_dir()]
    skipped_dirs = [entry for entry in backup_dirs if entry not in restore_dirs]

    if not restore_dirs:
        log.error(
            "Restore path contains none of the expected volume directories "
            f"({', '.join(backup_dirs)})."
        )
        return 1

    if skipped_dirs:
        log.warn(
            f"Skipping volumes not found in restore path: {', '.join(skipped_dirs)}"
        )

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    lines = [
        f"Configuration file: {toml_path}",
        f"App:                {app_name}",
        f"Connection:         {connection}",
        f"Restore from:       {restore_path}",
        "Volumes to restore:",
        *[f"  - {d}" for d in restore_dirs],
    ]
    if skipped_dirs:
        lines.append("Volumes skipped (not found in restore path):")
        lines += [f"  - {d}" for d in skipped_dirs]
    lines += [
        "",
        "A backup will be taken before restoring.",
        "The pod will be stopped during the restore and restarted after.",
    ]
    log.summary(f"Restore Summary for {fqdn}", lines)

    if not args.yes and not confirm(
        f"Restore will OVERWRITE volume contents on {fqdn}. Continue?"
    ):
        log.info("Restore cancelled.")
        return EXIT_SUCCESS

    log.info("Running pre-restore backup...")
    rc = run_backup(args)
    if rc != 0:
        log.error("Pre-restore backup failed. Aborting restore.")
        return 1

    inventory = build_inventory_or_exit(
        build_restore_inventory,
        config,
        str(restore_path),
        restore_dirs,
        pod_name,
        args.connection,
    )
    playbook = Path(__file__).resolve().parent / "ansible_backup" / "restore.yml"

    log.info(f"Restoring {app_name} on {fqdn} from {restore_path} ...")

    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


# ---------------------------------------------------------------------------
# Reset helpers
# ---------------------------------------------------------------------------


def run_reset(args: argparse.Namespace) -> int:
    require_confirmation_input(skip=args.yes)
    toml_path, config, fqdn, app_name = load_project(args)

    pod_name, backup_dirs = pvc_volumes_or_exit(toml_path, config, "reset")

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    log.summary(
        f"Reset Summary for {fqdn}",
        [
            f"Configuration file: {toml_path}",
            f"App:                {app_name}",
            f"Connection:         {connection}",
            "Volumes to reset:",
            *[f"  - {d}" for d in backup_dirs],
            "",
            "A backup will be taken before resetting.",
            "All contents of the above volumes will be DELETED.",
        ],
    )

    log.info("Running pre-reset backup...")
    rc = run_backup(args)
    if rc != 0:
        log.error("Pre-reset backup failed. Aborting reset.")
        return 1

    inventory = build_inventory_or_exit(
        build_backup_inventory,
        config,
        "",
        backup_dirs,
        pod_name,
        args.connection,
    )
    playbook = Path(__file__).resolve().parent / "ansible_backup" / "reset.yml"

    log.info(f"Listing volume contents on {fqdn} ...")

    rc = run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={"do_delete": False},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )
    if rc != 0:
        return rc

    if not args.yes and not confirm(
        f"WARNING: This will permanently delete all volume contents on {fqdn}. "
        f"Continue?"
    ):
        log.info("Reset cancelled.")
        return EXIT_SUCCESS

    log.info(f"Resetting volumes on {fqdn} ...")

    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={"do_delete": True},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


# ---------------------------------------------------------------------------
# Exec helpers
# ---------------------------------------------------------------------------


def resolve_exec_container(
    toml_path: Path, config: DeppConfig, requested: str | None
) -> str:
    """Resolve the full podman container name for ``depp exec``.

    ``podman kube play`` names containers ``{pod_name}-{container_name}``;
    both parts come from a validated kube.yaml. Invalid manifests fail instead
    of falling back to a guessed container name.
    """
    try:
        pod_name, containers, _pvcs = parse_kube_manifest(config.kube_manifest)
    except ManifestError as error:
        raise CommandError(str(error)) from error

    if requested:
        if requested not in containers:
            raise CommandError(
                f"container '{requested}' not found in "
                f"{config.display(config.kube_manifest)}. "
                f"Available containers: {', '.join(containers)}"
            )
        return f"{pod_name}-{requested}"

    if len(containers) == 1:
        return f"{pod_name}-{containers[0]}"
    if "app" in containers:
        return f"{pod_name}-app"

    raise CommandError(
        "the pod defines several containers and none is named 'app'; "
        f"pick one with --container. Available: {', '.join(containers)}"
    )


def run_exec_command(args: argparse.Namespace) -> int:
    from depp.console.exec import run_exec

    toml_path, config, fqdn, _app_name = load_project(args)

    command = list(args.exec_command)

    container_name = ""
    if not args.host:
        container_name = resolve_exec_container(toml_path, config, args.container)

    return run_exec(
        fqdn=fqdn,
        container_name=container_name,
        command=command,
        tty=args.tty,
        host_only=args.host,
        host_key_policy=args.host_key_policy,
        connection=args.connection,
        user=config.host.user,
    )


def run_logs(args: argparse.Namespace) -> int:
    from depp.console.exec import run_exec

    toml_path, config, fqdn, _app_name = load_project(args)
    container = resolve_exec_container(toml_path, config, args.container)

    command = ["podman", "logs", "--tail", str(args.tail)]
    if args.since:
        command += ["--since", args.since]
    if args.follow:
        command.append("--follow")
    return run_exec(
        fqdn=fqdn,
        container_name="",
        command=[*command, container],
        host_only=True,
        host_key_policy=args.host_key_policy,
        connection=args.connection,
        user=config.host.user,
    )


def run_doctor(args: argparse.Namespace) -> int:
    """Validate control node, project inputs, connection, and target runtime."""
    toml_path, config, fqdn, app_name = load_project(args)
    checks = control_node_checks(connection=args.connection)

    try:
        containerfile, kube_file, env_path, manifest, _configmap = (
            validate_project_inputs(config)
        )
        commit_hash, _message = get_git_info(config.app.project_root)
        git_dirty = check_git_dirty(config.app.project_root)
    except (OSError, ValueError) as error:
        log.error(str(error))
        return EXIT_ERROR

    snippet = config.vhost_snippet
    if snippet.exists():
        try:
            check_vhost_snippet(snippet)
        except VhostSnippetError as error:
            log.error(str(error))
            return EXIT_ERROR

    if env_path.exists():
        secure_env = not bool(env_path.stat().st_mode & 0o077)
        env_label = config.display(env_path)
        checks.append(
            DoctorCheck(
                name=f"{env_label} permissions",
                ok=secure_env,
                detail="owner-only" if secure_env else f"run chmod 600 {env_label}",
            )
        )

    connection = ssh_connection_string(
        fqdn, args.host_key_policy, args.connection, config.host.user
    )
    lines = [
        f"Configuration: {toml_path}",
        f"App:           {app_name}",
        f"Project:       {config.app.project_root}",
        f"Build file:    {containerfile.relative_to(config.app.project_root)}",
        f"Manifest:      {kube_file}",
        f"Pod:           {manifest.pod_name}",
        f"Env file:      {env_path if env_path.exists() else 'none'}",
        f"Vhost snippet: {snippet if snippet.exists() else 'none'}",
        f"Git:           {commit_hash} ({'dirty' if git_dirty else 'clean'})",
        f"Target:        {fqdn}",
        f"Deploy user:   {config.host.user}",
        f"Connection:    {connection}",
        "",
        "Control node:",
        *[
            f"  [{'OK' if check.ok else 'FAIL'}] {check.name}: {check.detail}"
            for check in checks
        ],
    ]
    # A pre-flight, not a verdict: the git and target checks still follow.
    log.summary("depp doctor", lines)

    for check in checks:
        if not check.ok and check.output:
            body = "\n".join(f"  {line}" for line in check.output.splitlines())
            log.error(f"{check.name}:\n{body}")

    if any(not check.ok for check in checks):
        log.error("Control-node requirements are not satisfied.")
        return EXIT_ERROR
    if git_dirty and not args.allow_dirty:
        log.error(
            "Git working tree is dirty; rerun doctor with --allow-dirty "
            "if this is intentional."
        )
        return EXIT_ERROR

    inventory = build_inventory_or_exit(build_inventory, config, args.connection)
    playbook = Path(__file__).resolve().parent / "ansible_common" / "doctor.yml"
    log.info("Checking target capabilities...")
    return run_ansible_playbook(
        playbook_path=playbook,
        inventory=inventory,
        extra_vars={},
        verbose=args.verbose,
        host_key_policy=args.host_key_policy,
    )


def run_docs(_args: argparse.Namespace) -> int:
    """Print the README that the package metadata of this version holds."""
    # End quietly, not with a traceback, when `depp docs | head` has enough.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    # The README has characters that a locale such as Latin-1 cannot encode.
    sys.stdout.reconfigure(encoding="utf-8")
    print(_pkg_metadata("depp")["Description"])
    return EXIT_SUCCESS


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


HELP_EPILOG = """\
start with:
  depp docs             print the README of this version: files, commands, CI/CD
  depp doctor           check ./depp/ and the host, without changing anything

exit status: 0 done, 1 failed, 2 wrong usage; `depp exec`: that of its command

AI agents: read `depp docs` before you write depp's files, and ask your user
before you run a command that has --yes.
"""


def _add_host_key_policy_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--host-key-policy",
        choices=HOST_KEY_POLICIES,
        default="strict",
        help="SSH host-key verification policy (default: strict)",
    )


def _add_connection_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--connection",
        choices=CONNECTION_MODES,
        default="ssh",
        help="Target connection mode (default: ssh)",
    )


def _add_config_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        metavar="CONFIG_DIR",
        help=(
            f"The config dir: the directory holding {TOML_FILENAME}, kube.yaml "
            f"and .env (default: ./{CONFIG_DIR_NAME})"
        ),
    )


def _add_common_args(
    parser: argparse.ArgumentParser, *, check: bool = False, yes: bool = False
) -> None:
    """Add the arguments shared by the subcommands."""
    _add_config_arg(parser)
    if check:
        parser.add_argument(
            "--check",
            action="store_true",
            help=(
                "Run ansible-playbook in check mode (dry-run, no changes on remote;"
                " deploy still builds the image locally)"
            ),
        )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Show Ansible's full task output; -vv adds its debug output (-vvv)",
    )
    _add_connection_arg(parser)
    _add_host_key_policy_arg(parser)
    if yes:
        parser.add_argument(
            "-y",
            "--yes",
            action="store_true",
            help=f"Skip the confirmation: {YES_IS_FOR}",
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    version = _read_version()

    parser = argparse.ArgumentParser(
        prog="depp",
        description=(
            "Deploy a locally built container image to a Debian host as a rootless "
            "Podman pod."
        ),
        epilog=HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # --- provision ---
    provision_parser = subparsers.add_parser(
        "provision",
        help="Prepare a remote host for rootless-podman deployments",
        description=(
            "Reads a depp.toml file and runs the Ansible provisioning playbook "
            "with elevated privileges (become: true).\n\n"
            "Note: SSH infrastructure (keys, authentication) is assumed to be "
            "configured externally and is out of scope for this tool."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(provision_parser, check=True, yes=True)
    provision_parser.set_defaults(handler=run_provisioning)
    provision_parser.add_argument(
        "--secrets",
        type=Path,
        default=None,
        metavar="SECRETS_TOML",
        help="Path to the operator config holding secrets like the ACME "
        "external_account_binding (default: ~/.config/depp.toml)",
    )
    provision_parser.add_argument(
        "--ask-become-pass",
        "-K",
        action="store_true",
        dest="ask_become_pass",
        help="Ask for privilege escalation password (passed to ansible-playbook -K)",
    )

    # --- backup ---
    backup_parser = subparsers.add_parser(
        "backup",
        help="Back up named podman volumes from a remote host",
        description=(
            "Reads a depp.toml file and fetches the contents of every volume the "
            "pod declares as a persistentVolumeClaim in kube.yaml into a "
            "backups/<fqdn>/<timestamp>/ directory next to the depp.toml."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(backup_parser)
    backup_parser.set_defaults(handler=run_backup)

    # --- restore ---
    restore_parser = subparsers.add_parser(
        "restore",
        help="Restore named podman volumes from a local backup directory",
        description=(
            "Reads a depp.toml file, takes a pre-restore backup, stops the pod, "
            "pushes the contents of each volume directory from RESTORE_PATH to the "
            "remote host, then restarts the pod."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(restore_parser, yes=True)
    restore_parser.set_defaults(handler=run_restore)
    restore_parser.add_argument(
        "restore_path",
        type=Path,
        help=(
            "Path to the backup directory to restore from "
            "(e.g. depp/backups/host/2026-03-14T103045Z/)"
        ),
        metavar="RESTORE_PATH",
    )

    # --- reset ---
    reset_parser = subparsers.add_parser(
        "reset",
        help="Delete all contents of named podman volumes on a remote host",
        description=(
            "Reads a depp.toml file, takes a backup, lists all files inside the "
            "configured volumes (shown as container-internal paths), then asks for "
            "confirmation before permanently deleting all volume contents.\n\n"
            "The volumes themselves are preserved; only their contents are removed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(reset_parser, yes=True)
    reset_parser.set_defaults(handler=run_reset)

    # --- deploy ---
    deploy_parser = subparsers.add_parser(
        "deploy",
        help="Deploy the application to a remote host via rootless podman",
        description=(
            "Reads a depp.toml file, copies the Pod manifest (kube.yaml) "
            "and config, and runs the bundled Ansible playbook."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(deploy_parser, check=True, yes=True)
    deploy_parser.set_defaults(handler=run_deployment)
    deploy_parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Deploy uncommitted source using a unique dirty release tag",
    )
    deploy_parser.add_argument(
        "--no-rollback",
        action="store_true",
        help="Keep a release that fails its health check in place for diagnosis "
        "instead of putting the previous release back",
    )

    # --- rollback ---
    rollback_parser = subparsers.add_parser(
        "rollback",
        help="Put back an earlier release recorded on the host",
        description=(
            "Puts back the image, kube.yaml, ConfigMap and systemd unit of an "
            "earlier release (default: the one before the current release), "
            "restarts the pod and waits until the app serves. Volumes are not "
            "rolled back. Run it again to return to where it started."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(rollback_parser, yes=True)
    rollback_parser.set_defaults(handler=run_rollback)
    rollback_parser.add_argument(
        "--to",
        metavar="VERSION",
        help="Release version, or its first characters (default: the previous one)",
    )

    # --- restart ---
    restart_parser = subparsers.add_parser(
        "restart",
        help="Restart the pod and wait until the app serves",
        description=(
            "Restarts the pod's systemd unit and waits until the app serves, "
            "with the same health gate as a deploy. Nothing is copied or built."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(restart_parser, yes=True)
    restart_parser.set_defaults(handler=run_restart)

    # --- status ---
    status_parser = subparsers.add_parser(
        "status",
        help="Show the unit, pod, releases and release history on the host",
        description=(
            "Shows the systemd unit with its latest log lines, the pod's "
            "containers, the recorded releases (rollback targets) and the end "
            "of the release history. Changes nothing."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(status_parser)
    status_parser.set_defaults(handler=run_status)

    # --- doctor ---
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Validate project, control node, connection, and target readiness",
        description=(
            "Runs non-mutating checks for local dependencies, deployment inputs, "
            "Git state, SSH connectivity, rootless Podman, rsync, and user systemd."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_common_args(doctor_parser)
    doctor_parser.set_defaults(handler=run_doctor)
    doctor_parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Treat an uncommitted project working tree as intentional",
    )

    # --- exec ---
    exec_parser = subparsers.add_parser(
        "exec",
        help="Run a command in a deployed container or on the remote host",
        description=(
            "Executes a command inside the running application container on the "
            "remote host via SSH. If no command is given, opens an interactive "
            "shell (/bin/sh in the container, or a login shell with --host). "
            "A TTY is allocated when this terminal has one, so prompting "
            "commands work; override with --tty / --no-tty."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_config_arg(exec_parser)
    exec_parser.add_argument(
        "--host",
        action="store_true",
        help="Run command on the remote host instead of inside the container",
    )
    exec_parser.add_argument(
        "--container",
        metavar="NAME",
        help="Container (as named in kube.yaml) to exec into. "
        "Default: the pod's only container, or the one named 'app'.",
    )
    _add_connection_arg(exec_parser)
    _add_host_key_policy_arg(exec_parser)
    tty_group = exec_parser.add_mutually_exclusive_group()
    tty_group.add_argument(
        "-t",
        "--tty",
        dest="tty",
        action="store_const",
        const=True,
        help="Force TTY allocation (default: auto — a TTY is allocated when "
        "both stdin and stdout are terminals).",
    )
    tty_group.add_argument(
        "-T",
        "--no-tty",
        dest="tty",
        action="store_const",
        const=False,
        help="Never allocate a TTY, even from an interactive terminal.",
    )
    exec_parser.set_defaults(handler=run_exec_command, tty=None)
    exec_parser.add_argument(
        "exec_command",
        nargs="*",
        help="Command to execute; put -- before it (e.g. -- ls -la). "
        "Default: /bin/sh for interactive shell.",
        metavar="COMMAND",
    )

    # --- logs ---
    logs_parser = subparsers.add_parser(
        "logs",
        help="Show the log of a deployed container",
        description=(
            "Prints the log of the app container (the pod's only container, or "
            "the one named 'app') through `podman logs` on the host."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    _add_config_arg(logs_parser)
    logs_parser.add_argument(
        "-f", "--follow", action="store_true", help="Keep printing new lines"
    )
    logs_parser.add_argument(
        "-n",
        "--tail",
        type=int,
        default=100,
        metavar="LINES",
        help="Print the last LINES lines (default: 100; -1 for all)",
    )
    logs_parser.add_argument(
        "--since",
        metavar="TIME",
        help="Only lines since TIME, a duration such as 10m or a timestamp",
    )
    logs_parser.add_argument(
        "--container",
        metavar="NAME",
        help="Container (as named in kube.yaml) whose log to show. "
        "Default: the pod's only container, or the one named 'app'.",
    )
    _add_connection_arg(logs_parser)
    _add_host_key_policy_arg(logs_parser)
    logs_parser.set_defaults(handler=run_logs)

    # --- docs ---
    docs_parser = subparsers.add_parser(
        "docs",
        help="Print the documentation of this version (its README)",
        description=(
            "Prints depp's README as Markdown, in the version that is installed. "
            "Needs no config dir and no network."
        ),
        allow_abbrev=False,
    )
    docs_parser.set_defaults(handler=run_docs)

    if argv is None:
        argv = sys.argv[1:]
    # Everything after `--` is the command, verbatim: options and a second
    # `--` included, whatever argparse would make of them.
    if argv[:1] == ["exec"] and "--" in argv:
        separator = argv.index("--")
        args, extra = parser.parse_known_args(argv[:separator])
        # Words before `--` belong to no option: an old positional config
        # path, which must not be dropped silently.
        extra += args.exec_command
        args.exec_command = argv[separator + 1 :]
    else:
        args, extra = parser.parse_known_args(argv)
    if extra:
        hint = ""
        if any(not word.startswith("-") for word in extra):
            hint = " (the config dir is named with -c CONFIG_DIR)"
        parser.error(f"unrecognized arguments: {' '.join(extra)}{hint}")
    return args


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def terminated(signum: int, _frame: object) -> None:
    """End depp like Ctrl-C does, with the shell's exit status for the signal."""
    for each in TERMINATING_SIGNALS:
        signal.signal(each, signal.SIG_IGN)  # already on it
    raise KeyboardInterrupt(128 + signum)


def main() -> None:
    for signum in TERMINATING_SIGNALS:
        if signal.getsignal(signum) != signal.SIG_IGN:  # nohup ignores SIGHUP
            signal.signal(signum, terminated)
    started = datetime.datetime.now(datetime.UTC)
    clock = time.monotonic()
    args = None
    exit_code = EXIT_ERROR  # what a crash records before its traceback
    try:
        args = parse_args()
        # exec and logs pass a remote stream through, docs prints the README:
        # they run no playbook, so there is nothing for a run log to keep.
        if getattr(args, "command", None) not in (None, "exec", "logs", "docs"):
            log.start(args.command, started)
        exit_code = args.handler(args)
    except CommandError as error:
        log.error(str(error))
        exit_code = error.code
    except KeyboardInterrupt as interrupt:
        if sys.stdout.isatty():
            # End the running-task line, or the prompt, that Ctrl-C cut short:
            # the interrupted task stays in view.
            print()
        log.error("Interrupted.")
        exit_code = interrupt.args[0] if interrupt.args else EXIT_INTERRUPTED
    except SystemExit as error:
        # argparse exits on usage errors and --help (no args yet): not
        # commands, so no journal line.
        if args is None:
            raise
        exit_code = error.code if isinstance(error.code, int) else EXIT_ERROR
    finally:
        # Also after a crash: the journal records it and names the run log.
        if getattr(args, "command", None):
            log.finish(
                {
                    "time": started.isoformat(timespec="seconds"),
                    "duration_s": round(time.monotonic() - clock, 1),
                    "command": args.command,
                    "argv": sys.argv[1:],
                    **getattr(args, "journal", {}),
                    "version": getattr(args, "journal_version", None),
                    "exit": exit_code,
                    "actor": release_actor(),
                    "depp": _read_version(),
                }
            )
    sys.exit(exit_code)
