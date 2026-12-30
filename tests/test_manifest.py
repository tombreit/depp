"""Tests for strict kube.yaml validation."""

from pathlib import Path

import pytest

from depp.manifest import (
    ManifestError,
    auto_updated_containers,
    default_auto_updates,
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
      ports:
        - name: http
          containerPort: 8000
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
    assert (info.http_port, info.http_container) == (8000, "app")


def test_wagtail_example_satisfies_deployment_contract():
    info = validate_deploy_manifest(
        PROJECT_ROOT / "examples/wagtail-postgres/depp/kube.yaml",
        image_name="wagtail-demo",
        has_env_file=True,
    )

    assert info.container_names == ["caddy", "app", "db"]
    assert (info.http_port, info.http_container) == (80, "caddy")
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
            "containerPort: 8000\n",
            "containerPort: 8000\n          hostPort: 8000\n",
        ),
    )

    with pytest.raises(ManifestError, match="hostPort is not supported"):
        inspect_kube_manifest(manifest)


PORTS = "      ports:\n        - name: http\n          containerPort: 8000\n"
WITHOUT_PORTS = VALID_MANIFEST.replace(PORTS, "")
SIDECAR = "    - name: caddy\n      image: docker.io/library/caddy:2-alpine\n"


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        pytest.param(WITHOUT_PORTS, "found: none", id="none"),
        # With a Caddy in the pod, it could be the port of the app behind it.
        pytest.param(
            VALID_MANIFEST.replace("- name: http\n          ", "- "),
            "found: none",
            id="unnamed",
        ),
        pytest.param(
            WITHOUT_PORTS.replace("- name: prepare\n", "- name: prepare\n" + PORTS),
            "found: none",
            id="init container",
        ),
        pytest.param(
            VALID_MANIFEST.replace(
                "  containers:\n", "  containers:\n" + SIDECAR + PORTS
            ),
            "found: caddy, app",
            id="two",
        ),
        pytest.param(
            VALID_MANIFEST.replace("Port: 8000", 'Port: "8000"'),
            "between 1 and 65535",
            id="not a number",
        ),
        pytest.param(
            VALID_MANIFEST.replace("          containerPort: 8000\n", ""),
            "between 1 and 65535",
            id="no number",
        ),
    ],
)
def test_manifest_needs_exactly_one_http_port(tmp_path, contents, message):
    with pytest.raises(ManifestError, match=message):
        inspect_kube_manifest(write_manifest(tmp_path, contents))


def test_manifest_rejects_a_repeated_key(tmp_path):
    # Podman refuses the file, which would show only once the old pod is stopped.
    manifest = write_manifest(tmp_path, VALID_MANIFEST.replace(PORTS, PORTS * 2))

    with pytest.raises(ManifestError, match=r"line 23.*'ports' is there twice"):
        inspect_kube_manifest(manifest)


def write_auto_update(tmp_path, annotations: str) -> Path:
    """The valid manifest plus a Caddy sidecar and these Pod annotations."""
    return write_manifest(
        tmp_path,
        VALID_MANIFEST.replace(
            "  name: example\nspec:\n",
            f"  name: example\n  annotations: {annotations}\nspec:\n",
        ).replace("  containers:\n", "  containers:\n" + SIDECAR),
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


@pytest.mark.parametrize(
    "image",
    [
        "docker.io/library/caddy:2-alpine",
        "docker.io/caddy:2.10",
        "docker.io/library/debian:13-slim",
        "docker.io/library/debian:trixie-slim",
        "docker.io/library/debian:bookworm-20251229",
        "docker.io/library/nginx:1.29-alpine",
        "docker.io/library/node:24-trixie-slim",
        "docker.io/library/python:3.13-slim-trixie",
        "docker.io/library/postgres:18-alpine",
        "docker.io/library/postgres:18.1-trixie",
    ],
)
def test_suitable_images_are_updated_by_default(tmp_path, image):
    manifest = write_auto_update(tmp_path, "{}")
    contents = manifest.read_text()
    manifest.write_text(contents.replace("docker.io/library/caddy:2-alpine", image))

    # Not `app`, whose image depp builds.
    assert default_auto_updates(inspect_kube_manifest(manifest)) == (["caddy"], [])


@pytest.mark.parametrize(
    "image",
    [
        # May become another major version.
        "docker.io/library/caddy",
        "docker.io/library/caddy:latest",
        "docker.io/library/postgres:alpine",
        "docker.io/library/postgres:trixie",
        "docker.io/library/node:trixie-slim",
        # Moves to the next minor release, which breaks compiled packages.
        "docker.io/library/python:3-slim",
        "docker.io/library/python:3",
        # Moves to the next Debian release.
        "docker.io/library/debian",
        "docker.io/library/debian:latest",
        "docker.io/library/debian:stable-slim",
        "docker.io/library/debian:oldoldstable",
        "docker.io/library/debian:testing-slim",
        "docker.io/library/debian:sid",
        # Moves to the next Debian release, whose sorting breaks indexes.
        "docker.io/library/postgres:18",
        "docker.io/library/postgres:19beta1-alpine",
        # Refuses to start on the data of another patch release.
        "docker.io/getmeili/meilisearch:v1.52",
        # Somebody chose exactly this one.
        "docker.io/library/caddy:2-alpine@sha256:" + "0" * 64,
        # Podman does not start the pod: it cannot tell which registry to ask.
        "caddy:2-alpine",
        # Not checked.
        "ghcr.io/example/caddy:2-alpine",
        "docker.io/example/caddy:2-alpine",
    ],
)
def test_other_public_images_are_named_as_not_updated(tmp_path, image):
    manifest = write_auto_update(tmp_path, "{}")
    contents = manifest.read_text()
    manifest.write_text(contents.replace("docker.io/library/caddy:2-alpine", image))

    assert default_auto_updates(inspect_kube_manifest(manifest)) == ([], ["caddy"])


@pytest.mark.parametrize(
    "annotations",
    [
        "{io.containers.autoupdate/caddy: disabled}",
        "{io.containers.autoupdate/caddy: registry}",
        "{io.containers.autoupdate: disabled}",
        "{io.containers.autoupdate: local}",
    ],
)
def test_a_policy_in_kube_yaml_wins_over_the_default(tmp_path, annotations):
    # depp has to see to that: in Podman, the unit's option beats kube.yaml.
    info = inspect_kube_manifest(write_auto_update(tmp_path, annotations))

    assert default_auto_updates(info) == ([], [])


def test_init_containers_are_not_updated_by_default(tmp_path):
    # Podman only looks at running containers.
    manifest = write_auto_update(tmp_path, "{}")
    contents = manifest.read_text()
    manifest.write_text(
        contents.replace(
            "  containers:\n",
            """\
    - name: wait
      image: docker.io/library/debian:13-slim
  containers:
""",
            1,
        )
    )

    assert default_auto_updates(inspect_kube_manifest(manifest)) == (["caddy"], [])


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


@pytest.mark.parametrize("policy", ["registy", "Registry", "true", "no", "off", "''"])
def test_manifest_rejects_an_unknown_auto_update_policy(tmp_path, policy):
    # Podman starts the pod and fails on the policy every night. An opt-out that
    # YAML reads as false must not end up as the default, which is to update.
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
