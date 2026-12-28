"""Tests for strict kube.yaml validation."""

from pathlib import Path

import pytest

from depp.manifest import (
    ManifestError,
    auto_updated_containers,
    inspect_kube_manifest,
    parse_kube_manifest,
    validate_deploy_manifest,
)

PROJECT_ROOT = Path(__file__).parents[1]

VALID_MANIFEST = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: caddy-config
---
apiVersion: v1
kind: Pod
metadata:
  name: example
spec:
  initContainers:
    - name: prepare
      image: localhost/example:latest
      volumeMounts:
        - name: data
          mountPath: /data
  containers:
    - name: app
      image: localhost/example:latest
      envFrom:
        - configMapRef:
            name: example-config
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: example-data
"""


def write_manifest(tmp_path: Path, contents: str = VALID_MANIFEST) -> Path:
    manifest = tmp_path / "kube.yaml"
    manifest.write_text(contents, encoding="utf-8")
    return manifest


def test_valid_manifest_exposes_running_containers_and_pvcs(tmp_path):
    info = validate_deploy_manifest(
        write_manifest(tmp_path), image_name="example", has_env_file=True
    )

    assert info.pod_name == "example"
    assert info.container_names == ["app"]
    assert info.pvc_claim_names == ["example-data"]
    assert info.images.count("localhost/example:latest") == 2


def test_wagtail_example_satisfies_deployment_contract():
    info = validate_deploy_manifest(
        PROJECT_ROOT / "examples/wagtail-postgres/depp/kube.yaml",
        image_name="wagtail-demo",
        has_env_file=True,
    )

    assert info.container_names == ["caddy", "app", "db"]
    assert info.pvc_claim_names == ["wagtail-demo-media", "wagtail-demo-pgdata"]


def test_manifest_requires_exactly_one_pod(tmp_path):
    manifest = write_manifest(tmp_path, VALID_MANIFEST + "---\n" + VALID_MANIFEST)

    with pytest.raises(ManifestError, match="exactly one Pod"):
        inspect_kube_manifest(manifest)


def test_manifest_requires_v1_pod_api(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "apiVersion: v1\nkind: Pod", "apiVersion: v2\nkind: Pod"
        ),
    )

    with pytest.raises(ManifestError, match="apiVersion must be 'v1'"):
        inspect_kube_manifest(manifest)


def test_manifest_requires_valid_pod_name(tmp_path):
    manifest = write_manifest(
        tmp_path, VALID_MANIFEST.replace("name: example\n", "name: Invalid_Name\n", 1)
    )

    with pytest.raises(ManifestError, match="metadata.name"):
        inspect_kube_manifest(manifest)


def test_manifest_rejects_invalid_dns_subdomain_segment(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace("name: example\n", "name: invalid-.name\n", 1),
    )

    with pytest.raises(ManifestError, match="DNS subdomain"):
        inspect_kube_manifest(manifest)


def test_manifest_rejects_overlong_container_name(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace("name: app", f"name: {'a' * 64}"),
    )

    with pytest.raises(ManifestError, match="DNS label"):
        inspect_kube_manifest(manifest)


def test_manifest_rejects_duplicate_container_names(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace("name: prepare", "name: app"),
    )

    with pytest.raises(ManifestError, match="duplicate container name"):
        inspect_kube_manifest(manifest)


def test_manifest_rejects_undefined_volume_mount(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "name: data\n          mountPath", "name: missing\n          mountPath", 1
        ),
    )

    with pytest.raises(ManifestError, match="undefined volume 'missing'"):
        inspect_kube_manifest(manifest)


def test_deploy_manifest_requires_local_image(tmp_path):
    manifest = write_manifest(
        tmp_path, VALID_MANIFEST.replace("localhost/example:latest", "example:dev")
    )

    with pytest.raises(ManifestError, match="locally built image"):
        validate_deploy_manifest(manifest, image_name="example", has_env_file=True)


def test_deploy_manifest_requires_generated_configmap_reference(tmp_path):
    manifest = write_manifest(
        tmp_path, VALID_MANIFEST.replace("name: example-config", "name: other-config")
    )

    with pytest.raises(ManifestError, match="no container references"):
        validate_deploy_manifest(manifest, image_name="example", has_env_file=True)


def test_deploy_manifest_rejects_generated_configmap_without_env_file(tmp_path):
    manifest = write_manifest(tmp_path)

    with pytest.raises(ManifestError, match=r"but \.env does not exist"):
        validate_deploy_manifest(manifest, image_name="example", has_env_file=False)


def test_manifest_rejects_host_port(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "    - name: app\n",
            "    - name: app\n      ports:\n"
            "        - containerPort: 8000\n          hostPort: 8000\n",
        ),
    )

    with pytest.raises(ManifestError, match="hostPort is not supported"):
        inspect_kube_manifest(manifest)


def test_manifest_accepts_container_port_without_host_port(tmp_path):
    manifest = write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "    - name: app\n",
            "    - name: app\n      ports:\n        - containerPort: 8000\n",
        ),
    )

    assert inspect_kube_manifest(manifest).pod_name == "example"


def write_auto_update(tmp_path, annotations: str) -> Path:
    """The valid manifest plus a Caddy sidecar and these Pod annotations."""
    return write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "  name: example\nspec:\n",
            f"  name: example\n  annotations: {annotations}\nspec:\n",
        ).replace(
            "  containers:\n",
            "  containers:\n"
            "    - name: caddy\n"
            "      image: docker.io/library/caddy:2-alpine\n",
        ),
    )


@pytest.mark.parametrize(
    ("annotations", "updated"),
    [
        ("{}", []),
        ("", []),
        ("{other: registry}", []),
        ("{io.containers.autoupdate/caddy: registry}", ["caddy"]),
        # Podman lets the container's own annotation win.
        (
            "{io.containers.autoupdate: local, io.containers.autoupdate/app: disabled}",
            ["caddy"],
        ),
        ("{io.containers.autoupdate: local}", ["caddy", "app"]),
    ],
)
def test_manifest_lists_the_containers_podman_updates(tmp_path, annotations, updated):
    info = inspect_kube_manifest(write_auto_update(tmp_path, annotations))

    assert auto_updated_containers(info) == updated


def test_manifest_rejects_an_auto_update_of_an_unknown_container(tmp_path):
    # Podman ignores it without a word, and the image is never updated.
    manifest = write_auto_update(tmp_path, "{io.containers.autoupdate/cady: registry}")

    with pytest.raises(ManifestError, match="autoupdate/cady.*Containers: caddy, app"):
        auto_updated_containers(inspect_kube_manifest(manifest))


@pytest.mark.parametrize("image", ["caddy:2-alpine", "library/caddy:2-alpine"])
def test_manifest_rejects_a_registry_update_of_a_short_name(tmp_path, image):
    # Podman refuses to start the pod: it cannot tell which registry to ask.
    manifest = write_auto_update(tmp_path, "{io.containers.autoupdate/caddy: registry}")
    contents = manifest.read_text()
    manifest.write_text(contents.replace("docker.io/library/caddy:2-alpine", image))

    with pytest.raises(ManifestError, match=f"'{image}' in a registry"):
        auto_updated_containers(inspect_kube_manifest(manifest))


def test_manifest_accepts_a_registry_update_from_a_local_registry(tmp_path):
    manifest = write_auto_update(tmp_path, "{io.containers.autoupdate/caddy: registry}")
    contents = manifest.read_text()
    manifest.write_text(contents.replace("docker.io/library", "localhost:5000"))

    assert auto_updated_containers(inspect_kube_manifest(manifest)) == ["caddy"]


@pytest.mark.parametrize(
    "annotations",
    [
        "{io.containers.autoupdate: registry}",
        "{io.containers.autoupdate: image}",  # Podman's old name for registry
        # Still covers the init container, which has the same image.
        "{io.containers.autoupdate: registry, io.containers.autoupdate/app: disabled}",
    ],
)
def test_manifest_rejects_a_registry_update_of_the_apps_own_image(
    tmp_path, annotations
):
    # It is in no registry, so podman auto-update would fail every night.
    manifest = write_auto_update(tmp_path, annotations)

    with pytest.raises(ManifestError, match="'localhost/example:latest' in"):
        auto_updated_containers(inspect_kube_manifest(manifest))


@pytest.mark.parametrize("policy", ["registy", "Registry", "true"])
def test_manifest_rejects_an_unknown_auto_update_policy(tmp_path, policy):
    # Podman starts the pod and fails on the policy every night.
    manifest = write_auto_update(
        tmp_path, f"{{io.containers.autoupdate/caddy: {policy}}}"
    )

    with pytest.raises(ManifestError, match="one of: registry, local, disabled"):
        auto_updated_containers(inspect_kube_manifest(manifest))


def test_an_auto_update_mistake_stops_a_deploy_only(tmp_path):
    # The pod may run with it already: backup, logs and exec must still work.
    manifest = write_auto_update(tmp_path, "{io.containers.autoupdate: registry}")

    assert parse_kube_manifest(manifest)[0] == "example"
    with pytest.raises(ManifestError, match="in a registry"):
        validate_deploy_manifest(manifest, image_name="example", has_env_file=True)
