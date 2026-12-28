"""PS-14: GHCR publishing, attestations, cosign and GitHub Release assets."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from app import __version__
from scripts.extract_release_notes import ReleaseNotesError, extract_release_notes

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def load_workflow(name: str) -> dict[str, Any]:
    """PyYAML 1.1 parses the YAML key `on` as boolean True."""
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return dict(data)


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    return dict(workflow.get("on", workflow.get(True)))


def steps_of(workflow: dict[str, Any], job: str) -> list[dict[str, Any]]:
    return list(workflow["jobs"][job]["steps"])


def step_using(workflow: dict[str, Any], job: str, action: str) -> dict[str, Any]:
    matches = [step for step in steps_of(workflow, job) if step.get("uses", "").startswith(action)]
    assert len(matches) == 1, f"Expected exactly one {action} step in {job}"
    return matches[0]


def test_publish_ghcr_triggers_and_least_privilege() -> None:
    workflow = load_workflow("publish-ghcr.yml")
    on = triggers(workflow)

    assert on["push"] == {"branches": ["main"], "tags": ["v*.*.*"]}
    assert "pull_request" in on
    assert "workflow_dispatch" in on
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["publish"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "attestations": "write",
        "id-token": "write",
    }
    assert workflow["jobs"]["pr-build"]["permissions"] == {"contents": "read"}


def test_publish_ghcr_tag_strategy_latest_only_on_release_tag() -> None:
    workflow = load_workflow("publish-ghcr.yml")
    meta = step_using(workflow, "publish", "docker/metadata-action@")

    assert workflow["env"]["REGISTRY"] == "ghcr.io"
    assert meta["with"]["images"] == "${{ env.REGISTRY }}/${{ env.IMAGE_NAME }}"
    assert meta["with"]["flavor"].strip() == "latest=false"
    normalize = next(
        step for step in steps_of(workflow, "publish") if "IMAGE_NAME=" in str(step.get("run", ""))
    )
    assert "${{ github.repository_owner }}" == normalize["env"]["OWNER"]
    assert "tr '[:upper:]' '[:lower:]'" in normalize["run"]

    tags = meta["with"]["tags"].splitlines()
    assert any("type=semver,pattern={{version}}" in line for line in tags)
    assert any("type=sha" in line for line in tags)
    assert any("type=raw,value=edge" in line and "refs/heads/main" in line for line in tags)
    latest_lines = [line for line in tags if "value=latest" in line]
    assert len(latest_lines) == 1
    assert "refs/tags/v" in latest_lines[0]
    assert "!" in latest_lines[0]  # excludes prerelease tags

    labels = meta["with"]["labels"]
    assert "org.opencontainers.image.licenses=Apache-2.0" in labels
    assert "org.opencontainers.image.source=https://github.com/${{ github.repository }}" in labels


def test_publish_ghcr_build_attestations_cosign_and_token_auth() -> None:
    workflow = load_workflow("publish-ghcr.yml")
    publish = workflow["jobs"]["publish"]

    assert any(
        "check_release_version.py" in str(step.get("run", ""))
        for step in steps_of(workflow, "publish")
    )
    assert step_using(workflow, "publish", "docker/setup-qemu-action@")
    assert step_using(workflow, "publish", "docker/setup-buildx-action@")

    login = step_using(workflow, "publish", "docker/login-action@")
    assert login["with"]["registry"] == "${{ env.REGISTRY }}"
    assert login["with"]["password"] == "${{ secrets.GITHUB_TOKEN }}"

    build = step_using(workflow, "publish", "docker/build-push-action@")
    assert build["with"]["push"] is True
    assert build["with"]["platforms"] == "linux/amd64,linux/arm64"
    assert build["with"]["provenance"] == "mode=max"
    assert build["with"]["sbom"] is True
    assert "type=gha" in build["with"]["cache-from"]
    assert "type=gha,mode=max" in build["with"]["cache-to"]
    assert "ORIAHS_VERSION" in build["with"]["build-args"]

    assert step_using(workflow, "publish", "sigstore/cosign-installer@")
    sign_steps = [
        step
        for step in steps_of(workflow, "publish")
        if "cosign sign --yes" in str(step.get("run", ""))
    ]
    assert len(sign_steps) == 1
    assert "steps.build.outputs.digest" in sign_steps[0]["run"]
    assert set(re.findall(r"\$\{\{\s*secrets\.([A-Za-z0-9_]+)", str(publish))) == {"GITHUB_TOKEN"}


def test_publish_ghcr_pr_build_has_no_push_or_login() -> None:
    workflow = load_workflow("publish-ghcr.yml")
    pr_steps = steps_of(workflow, "pr-build")

    assert workflow["jobs"]["pr-build"]["if"] == "github.event_name == 'pull_request'"
    assert not any("docker/login-action" in str(step.get("uses", "")) for step in pr_steps)
    build = step_using(workflow, "pr-build", "docker/build-push-action@")
    assert build["with"]["push"] is False
    assert "docker/build-push-action" not in str(workflow["jobs"]["publish"]["if"])


def test_release_workflow_attaches_wheel_sdist_checksums_and_sbom() -> None:
    workflow = load_workflow("release.yml")
    assert triggers(workflow) == {"push": {"tags": ["v*.*.*"]}}

    dist_steps = steps_of(workflow, "dist")
    assert any("uv build" in str(step.get("run", "")) for step in dist_steps)
    assert (
        step_using(workflow, "dist", "anchore/sbom-action@")["with"]["format"] == "cyclonedx-json"
    )
    assert any("sha256sum * > SHA256SUMS" in str(step.get("run", "")) for step in dist_steps)

    release = workflow["jobs"]["release"]
    assert release["needs"] == "dist"
    assert release["permissions"] == {"contents": "write"}
    release_step = step_using(workflow, "release", "softprops/action-gh-release@")
    assert release_step["with"]["fail_on_unmatched_files"] is True
    assert release_step["with"]["body_path"] == "release_notes.md"
    for asset in ("dist/*.whl", "dist/*.tar.gz", "dist/SHA256SUMS", "dist/sbom.cdx.json"):
        assert asset in release_step["with"]["files"]
    assert any(
        "extract_release_notes.py" in str(step.get("run", ""))
        for step in steps_of(workflow, "release")
    )


def test_pypi_and_ghcr_publishing_remain_independent() -> None:
    ghcr_text = (WORKFLOWS / "publish-ghcr.yml").read_text(encoding="utf-8")
    pypi_text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
    assert "ghcr.io" not in pypi_text
    assert "pypa/gh-action-pypi-publish" not in ghcr_text
    assert "publish-ghcr" not in pypi_text


def test_compose_and_env_allow_ghcr_override_without_breaking_local_build() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    base = compose["x-app-base"]
    assert base["image"] == "${APP_IMAGE:-oriahs:dev}"
    assert base["pull_policy"] == "${APP_PULL_POLICY:-build}"

    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "APP_IMAGE=oriahs:dev" in env
    assert "APP_PULL_POLICY=build" in env
    assert "ghcr.io/reider85/oriahs:" in env

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "ghcr.io/reider85/oriahs" in readme
    assert "docker login ghcr.io" in readme
    assert "gh attestation verify" in readme
    assert "cosign verify" in readme
    assert "sha256sum -c SHA256SUMS" in readme


def test_dockerfile_declares_oci_labels() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG ORIAHS_VERSION=dev" in dockerfile
    assert 'org.opencontainers.image.title="OriaHS"' in dockerfile
    assert 'org.opencontainers.image.licenses="Apache-2.0"' in dockerfile
    assert 'org.opencontainers.image.version="${ORIAHS_VERSION}"' in dockerfile


def test_extract_release_notes_from_current_changelog() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = extract_release_notes(changelog, f"v{__version__}")
    assert "Added" in notes
    assert "Changelog" not in notes.splitlines()[0]
    assert "## [" not in notes
    assert "[Unreleased]:" not in notes


def test_extract_release_notes_rejects_missing_version(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n## [0.1.0] - 2026-12-27\n\n### Added\n- Item\n", encoding="utf-8"
    )
    with pytest.raises(ReleaseNotesError):
        extract_release_notes(changelog.read_text(encoding="utf-8"), "9.9.9")

    script = ROOT / "scripts" / "extract_release_notes.py"
    bad = subprocess.run(
        [sys.executable, str(script), "--version", "v9.9.9", "--changelog", str(changelog)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "RELEASE NOTES EXTRACTION FAILED" in bad.stderr

    output = tmp_path / "notes.md"
    ok = subprocess.run(
        [
            sys.executable,
            str(script),
            "--version",
            "v0.1.0",
            "--changelog",
            str(changelog),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    assert "### Added" in output.read_text(encoding="utf-8")
