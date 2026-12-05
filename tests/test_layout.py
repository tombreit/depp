"""Tests for the project layout rules in depp/layout.py."""

from pathlib import Path

import pytest

from depp import layout
from depp.ansible_common.inventory import DeppConfig
from depp.cli import resolve_containerfile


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
    assert config.vhost_snippet == config.config_dir / "vhost.conf"


def test_project_root_defaults_to_the_config_dir(tmp_path):
    """No directory name is special: depp/ without project_root builds itself."""
    config_dir = tmp_path / "project" / "depp"
    config_dir.mkdir(parents=True)
    config = DeppConfig.from_mapping(config_dir / "depp.toml", base_mapping())

    assert config.app.project_root == config_dir.resolve()
    assert config.config_dir == config_dir.resolve()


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


@pytest.mark.parametrize("toml_dir", ["project", "cfg"])
def test_files_left_in_project_deploy_dir_name_the_move(tmp_path, toml_dir):
    """The 0.0.1 root toml and a separate config repo kept them in deploy/."""
    project = tmp_path / "project"
    (project / "deploy").mkdir(parents=True)
    (project / "deploy" / "kube.yaml").write_text("")
    (tmp_path / toml_dir).mkdir(exist_ok=True)

    with pytest.raises(ValueError, match="Move kube.yaml, .env and vhost.conf there"):
        DeppConfig.from_mapping(
            tmp_path / toml_dir / "depp.toml", base_mapping(project_root=str(project))
        )


def test_missing_containerfile_in_the_config_dir_names_project_root(tmp_path):
    config_dir = tmp_path / "project" / "deploy"
    config_dir.mkdir(parents=True)
    (config_dir.parent / "Containerfile").write_text("FROM scratch\n")
    config = DeppConfig.from_mapping(config_dir / "depp.toml", base_mapping())

    with pytest.raises(ValueError, match=r'set project_root = "\.\." in \[app\]'):
        resolve_containerfile(config.app.project_root, config)


def test_missing_containerfile_at_the_project_root_has_no_hint(tmp_path):
    """A root-level depp.toml: one level up is not the project."""
    project = tmp_path / "project"
    project.mkdir()
    config = DeppConfig.from_mapping(project / "depp.toml", base_mapping())

    with pytest.raises(ValueError, match=r"Containerfile not found: [^;]*$"):
        resolve_containerfile(config.app.project_root, config)


def test_vhost_conf_left_in_project_deploy_dir_names_the_move(tmp_path):
    """Moving only kube.yaml would make the next provision drop the snippet."""
    project = tmp_path / "project"
    (project / "deploy").mkdir(parents=True)
    (project / "deploy" / "vhost.conf").write_text("")
    (project / "depp").mkdir()
    (project / "depp" / "kube.yaml").write_text("")

    with pytest.raises(ValueError, match="^vhost.conf must sit next to depp.toml"):
        DeppConfig.from_mapping(
            project / "depp" / "depp.toml", base_mapping(project_root="..")
        )


def test_a_symlinked_toml_keeps_its_config_dir(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "depp.toml").write_text("")
    config_dir = tmp_path / "project" / "depp"
    config_dir.mkdir(parents=True)
    (config_dir / "depp.toml").symlink_to(shared / "depp.toml")

    config = DeppConfig.from_mapping(config_dir / "depp.toml", base_mapping())

    assert config.config_dir == config_dir.resolve()


def test_missing_containerfile_elsewhere_has_no_hint(tmp_path):
    project = tmp_path / "project"
    (project / "depp").mkdir(parents=True)
    config = DeppConfig.from_mapping(
        project / "depp" / "depp.toml", base_mapping(project_root="..")
    )

    with pytest.raises(ValueError, match=r"Containerfile not found: [^;]*$"):
        resolve_containerfile(config.app.project_root, config)


def test_display_path_inside_and_outside_root(tmp_path):
    root = tmp_path / "project"
    assert layout.display_path(root / "depp" / ".env", root) == "depp/.env"
    outside = Path("/elsewhere/depp/.env")
    assert layout.display_path(outside, root) == str(outside)
