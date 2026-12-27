"""Fail-closed guard that a release tag matches the single source of version (PS-12).

Called by the tag-based release workflow before any release is created:

    uv run python scripts/check_release_version.py --tag "${GITHUB_REF_NAME}"

Checks (without importing heavy runtime dependencies):
1. ``--tag`` is a strict SemVer tag ``vX.Y.Z`` (optionally with pre-release/build).
2. ``app/__init__.py`` defines ``__version__ = "X.Y.Z"`` and ``tag == v{__version__}``.
3. ``pyproject.toml`` declares ``dynamic = ["version"]`` and points
   ``[tool.hatch.version]`` at ``app/__init__.py`` (no second static version).
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

# SemVer 2.0.0 specification, anchored to a leading "v" tag.
SEMVER_TAG_RE = re.compile(
    r"^v(?P<version>(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-(?:(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?)$"
)
VERSION_ASSIGNMENT_RE = re.compile(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", re.MULTILINE)


class ReleaseVersionError(ValueError):
    """Tag or project version configuration is invalid / out of sync."""


def read_source_version(root: Path) -> str:
    """Extract ``__version__`` from ``app/__init__.py``."""
    version_file = root / "app" / "__init__.py"
    if not version_file.is_file():
        raise ReleaseVersionError(f"Missing version source: {version_file}")
    match = VERSION_ASSIGNMENT_RE.search(version_file.read_text(encoding="utf-8"))
    if match is None:
        raise ReleaseVersionError(f"No __version__ assignment found in {version_file}")
    return match.group(1)


def validate_pyproject(root: Path, expected_path: str = "app/__init__.py") -> None:
    """Ensure hatchling reads the version from the same single source."""
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        raise ReleaseVersionError(f"Missing {pyproject}")
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    if "version" in project:
        raise ReleaseVersionError("pyproject.toml must not define a static [project].version")
    if "version" not in project.get("dynamic", []):
        raise ReleaseVersionError("pyproject.toml must declare dynamic = ['version']")
    hatch_version = data.get("tool", {}).get("hatch", {}).get("version", {})
    if hatch_version.get("path") != expected_path:
        raise ReleaseVersionError(
            f"[tool.hatch.version].path must equal {expected_path!r}, "
            f"got {hatch_version.get('path')!r}"
        )


def check_release_version(tag: str, root: Path | None = None) -> str:
    """Validate ``tag`` against the source version; return the version on success."""
    match = SEMVER_TAG_RE.fullmatch(tag.strip())
    if match is None:
        raise ReleaseVersionError(f"Invalid release tag {tag!r}: expected vX.Y.Z (SemVer)")
    tag_version = match.group("version")
    root = root or Path(__file__).resolve().parent.parent
    validate_pyproject(root)
    source_version = read_source_version(root)
    if tag_version != source_version:
        raise ReleaseVersionError(
            f"Tag {tag!r} (version {tag_version!r}) != app.__version__ {source_version!r}; "
            "update __version__ and CHANGELOG.md before tagging"
        )
    return source_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="Release tag, e.g. v0.1.0")
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository root (defaults to the parent of scripts/)",
    )
    args = parser.parse_args(argv)
    try:
        version = check_release_version(args.tag, args.root)
    except ReleaseVersionError as exc:
        print(f"RELEASE VERSION CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"RELEASE VERSION CHECK OK: tag={args.tag} version={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
