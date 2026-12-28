"""Extract release notes for one version from CHANGELOG.md (PS-14).

Used by the tag-based release workflow to populate GitHub Release notes
deterministically from the version section of CHANGELOG.md:

    python3 scripts/extract_release_notes.py --version v0.1.0 --output release_notes.md

Stdlib-only so it runs on GitHub runners without dependency installation.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HEADING_RE = re.compile(r"^## \[(?P<version>[^\]]+)\](?:\s*-\s*\d{4}-\d{2}-\d{2})?\s*$")
LINK_DEF_RE = re.compile(r"^\[[^\]]+\]:\s+\S+")


class ReleaseNotesError(ValueError):
    """Changelog section for the requested version is missing or empty."""


def extract_release_notes(changelog: str, version: str) -> str:
    """Return the CHANGELOG body for ``<version>`` up to the next section or link defs."""
    target = version.removeprefix("v")
    lines = changelog.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line.strip())
        if match and match.group("version") == target:
            start = index + 1
            break
    if start is None:
        raise ReleaseNotesError(f"No changelog section found for version {target!r}")

    end = len(lines)
    for index in range(start, len(lines)):
        if lines[index].startswith("## ") or LINK_DEF_RE.match(lines[index]):
            end = index
            break

    body = "\n".join(lines[start:end]).strip()
    if not body:
        raise ReleaseNotesError(f"Changelog section for {target!r} is empty")
    return body + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="Version or git tag, e.g. 0.1.0 or v0.1.0")
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument(
        "--output", type=Path, default=None, help="Write notes to file (default: stdout)"
    )
    args = parser.parse_args(argv)
    try:
        notes = extract_release_notes(args.changelog.read_text(encoding="utf-8"), args.version)
    except (OSError, ReleaseNotesError) as exc:
        print(f"RELEASE NOTES EXTRACTION FAILED: {exc}", file=sys.stderr)
        return 1
    if args.output is None:
        sys.stdout.write(notes)
    else:
        args.output.write_text(notes, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
