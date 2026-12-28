"""PS-12: single version source, license consistency and tag-based release guards."""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI

from app import __version__
from app.main import create_app
from scripts.check_release_version import ReleaseVersionError, check_release_version

ROOT = Path(__file__).resolve().parents[2]


def test_version_single_source() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    application: FastAPI = create_app()
    assert application.version == __version__


def test_pyproject_metadata_and_license() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]

    assert project["name"] == "oriahs"
    assert "version" not in project
    assert "version" in project["dynamic"]
    assert data["tool"]["hatch"]["version"]["path"] == "app/__init__.py"
    assert "MVP backend" not in project["description"].lower()

    assert project["license"] == "Apache-2.0"
    assert "LICENSE" in project["license-files"]

    assert project["authors"]
    assert project["maintainers"]
    assert project["keywords"]
    assert "Programming Language :: Python :: 3.11" in project["classifiers"]
    assert "Programming Language :: Python :: 3.12" in project["classifiers"]
    assert "Topic :: Internet :: WWW/HTTP :: Indexing/Search" in project["classifiers"]

    urls = project["urls"]
    assert {"Homepage", "Repository", "Issues", "Changelog"} <= set(urls)
    assert all(url.startswith("https://") for url in urls.values())


def test_license_consistent_across_files() -> None:
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Apache License 2.0" in readme
    assert "License-Apache%202.0" in readme
    assert re.search(r"\bMIT\b", readme) is None


def test_changelog_and_semver_docs() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.startswith("# Changelog")
    assert "Keep a Changelog" in changelog
    assert "Semantic Versioning" in changelog
    assert f"## [{__version__}]" in changelog
    assert "## [Unreleased]" in changelog

    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "Semantic Versioning" in contributing
    assert "CHANGELOG.md" in contributing


def test_check_release_version_accepts_matching_tag() -> None:
    assert check_release_version(f"v{__version__}", ROOT) == __version__


@pytest.mark.parametrize("tag", ["v9.9.9", "v0.1.0+sha.deadbeef", "0.1.0", "release-0.1.0"])
def test_check_release_version_rejects_invalid_or_stale_tag(tag: str) -> None:
    with pytest.raises(ReleaseVersionError):
        check_release_version(tag, ROOT)


def test_check_release_version_cli_exit_codes() -> None:
    script = ROOT / "scripts" / "check_release_version.py"
    ok = subprocess.run(
        [sys.executable, str(script), "--tag", f"v{__version__}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    assert "RELEASE VERSION CHECK OK" in ok.stdout

    bad = subprocess.run(
        [sys.executable, str(script), "--tag", "v99.0.0"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "RELEASE VERSION CHECK FAILED" in bad.stderr


def test_release_workflow_is_tag_only() -> None:
    assert not (ROOT / ".github" / "workflows" / "release-on-push.yml").exists()
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    )
    # PyYAML 1.1 treats the YAML key `on` as boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert triggers == {"push": {"tags": ["v*.*.*"]}}

    steps = workflow["jobs"]["release"]["steps"]
    assert any("check_release_version.py" in str(step.get("run", "")) for step in steps)
    # PS-14: least privilege by default; only the release job gets write.
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["release"]["permissions"] == {"contents": "write"}

    drafter = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release-drafter.yml").read_text(encoding="utf-8")
    )
    assert drafter["jobs"]["update-draft"]["steps"][0]["with"]["publish"] is False
