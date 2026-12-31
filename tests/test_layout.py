"""Tests for the project layout rules in depp/layout.py."""

from pathlib import Path

import pytest

from depp import layout
from depp.ansible_common.inventory import DeppConfig


def base_mapping(**app):
    return {
        "app": {"name": "example", **app},
        "host": {"fqdn": "example.com", "loopback_port": 8100},
        "acme": {"contact_email": "ops@example.com"},
    }


def test_in_project_config_dir_builds_the_parent(tmp_path):
    project = tmp_path / "project"
    (project / "depp").mkdir(parents=True)
    config = DeppConfig.from_mapping(
        project / "depp" / "depp.toml", base_mapping(project_root="..")
    )

    assert config.app.project_root == project.resolve()
    assert config.config_dir == (project / "depp").resolve()
    assert config.kube_manifest == config.config_dir / "kube.yaml"
    assert config.env_file == config.config_dir / ".env"
    assert config.vhost_snippet == config.config_dir / "vhost.snippet.conf"


@pytest.mark.parametrize(
    ("app", "error"),
    [
        ({}, "project_root, the build context, is required"),
        ({"project_root": "."}, "the config dir must not be the build context"),
    ],
)
def test_project_root_must_name_another_directory(tmp_path, app, error):
    """A toml at the project root would ship its .env and backups in the image."""
    with pytest.raises(ValueError, match=error) as raised:
        DeppConfig.from_mapping(tmp_path / "depp.toml", base_mapping(**app))

    assert 'into depp/ and set project_root = ".."' in str(raised.value)


def test_external_config_dir_keeps_its_files(tmp_path):
    """A config dir outside the project has the files next to its toml."""
    src = tmp_path / "src" / "app"
    cfg = tmp_path / "cfg" / "app"
    src.mkdir(parents=True)
    cfg.mkdir(parents=True)
    config = DeppConfig.from_mapping(
        cfg / "depp.toml", base_mapping(project_root=str(src))
    )

    assert config.app.project_root == src.resolve()
    assert config.kube_manifest == cfg.resolve() / "kube.yaml"


def test_files_left_in_project_deploy_dir_name_the_move(tmp_path):
    """A separate config repo kept them in <project_root>/deploy/."""
    project = tmp_path / "project"
    (project / "deploy").mkdir(parents=True)
    (project / "deploy" / "kube.yaml").write_text("")
    (tmp_path / "cfg").mkdir()

    with pytest.raises(ValueError, match="Move kube.yaml, .env and vhost.conf "):
        DeppConfig.from_mapping(
            tmp_path / "cfg" / "depp.toml", base_mapping(project_root=str(project))
        )


@pytest.mark.parametrize("name", ["vhost.conf", "vhost.snippet.conf"])
def test_a_snippet_left_in_project_deploy_dir_names_the_move(tmp_path, name):
    """Moving only kube.yaml would make the next provision drop the snippet."""
    project = tmp_path / "project"
    (project / "deploy").mkdir(parents=True)
    (project / "deploy" / name).write_text("")
    (project / "depp").mkdir()
    (project / "depp" / "kube.yaml").write_text("")

    with pytest.raises(ValueError, match=f"^{name} must sit next to depp.toml"):
        DeppConfig.from_mapping(
            project / "depp" / "depp.toml", base_mapping(project_root="..")
        )


def test_a_vhost_conf_in_the_config_dir_names_the_new_name(tmp_path):
    """Ignored, it would take its lines, such as access rules, out of the vhost."""
    config_dir = tmp_path / "depp"
    config_dir.mkdir()
    # Also a link whose target got the new name already.
    (config_dir / "vhost.conf").symlink_to("../vhost.conf")

    with pytest.raises(ValueError, match="is now named vhost.snippet.conf: rename"):
        DeppConfig.from_mapping(
            config_dir / "depp.toml", base_mapping(project_root="..")
        )

    (config_dir / "vhost.conf").rename(config_dir / "vhost.snippet.conf")
    DeppConfig.from_mapping(config_dir / "depp.toml", base_mapping(project_root=".."))


def test_a_symlinked_toml_keeps_its_config_dir(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "depp.toml").write_text("")
    config_dir = tmp_path / "project" / "depp"
    config_dir.mkdir(parents=True)
    (config_dir / "depp.toml").symlink_to(shared / "depp.toml")

    config = DeppConfig.from_mapping(
        config_dir / "depp.toml", base_mapping(project_root="..")
    )

    assert config.config_dir == config_dir.resolve()


def test_display_path_inside_and_outside_root(tmp_path):
    root = tmp_path / "project"
    assert layout.display_path(root / "depp" / ".env", root) == "depp/.env"
    outside = Path("/elsewhere/depp/.env")
    assert layout.display_path(outside, root) == str(outside)


def make_config_dirs(root, *names):
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "depp.toml").touch()


def test_the_build_never_sees_secrets_and_backups(tmp_path):
    containerfile = tmp_path / "Containerfile"
    # Without its depp.toml, on another branch, an instance keeps its .env.
    convention = ["", "/depp/**/.env", "/depp/**/backups"]
    assert layout.build_ignore(tmp_path, containerfile).splitlines() == convention

    # Whichever is deployed: staging must not ship the secrets of production.
    make_config_dirs(tmp_path, "demo [1]", "production")

    assert layout.build_ignore(tmp_path, containerfile).splitlines() == [
        *convention,
        r"/demo \[1]/.env",
        r"/demo \[1]/backups",
        "/production/.env",
        "/production/backups",
    ]


def test_the_projects_ignore_file_applies_first(tmp_path):
    # --ignorefile replaces it, so its lines are taken over. depp's follow:
    # the last matching line wins, so the project cannot bring .env back.
    make_config_dirs(tmp_path, "depp")
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "prod").write_text("FROM scratch\n")
    containerfile = tmp_path / "Containerfile"
    containerfile.symlink_to("docker/prod")
    ignore_files = [
        ".dockerignore",
        ".containerignore",
        "Containerfile.containerignore",
        "Containerfile.dockerignore",
    ]
    for name in ignore_files:  # in rising precedence, as podman reads them
        (tmp_path / name).write_text(f"{name}\n!/depp/.env")

        lines = layout.build_ignore(tmp_path, containerfile)

        assert lines.split()[:3] == [name, "!/depp/.env", "/depp/**/.env"]
