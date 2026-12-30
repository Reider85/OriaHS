#!/usr/bin/env python3
"""Check relative links (and heading anchors) in project Markdown docs (PS-19).

Stdlib-only so it can run in any CI job without installing extras::

    python scripts/check_markdown_links.py [file.md ...]

With no arguments it scans the canonical documentation set:
``README.md``, ``AGENTS.md``, ``CONTRIBUTING.md``, ``SECURITY.md``,
``CHANGELOG.md``, ``analitics/*.md`` and ``docs/*.md``.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILES = (
    "README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CHANGELOG.md",
)
DEFAULT_GLOBS = ("analitics/*.md", "docs/*.md")

# Markdown inline links and images: [text](target) / ![alt](target).
LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(?:<([^>]+)>|([^)\s]+))(?:\s+\"[^\"]*\")?\s*\)")
HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:")


@dataclass(frozen=True)
class BrokenLink:
    source: Path
    target: str
    reason: str

    def __str__(self) -> str:
        try:
            rel = self.source.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel = self.source.as_posix()
        return f"{rel}: {self.target} ({self.reason})"


def heading_slug(text: str) -> str:
    """GitHub-compatible heading slug (keeps Unicode letters, drops emoji/punctuation)."""
    cleaned = re.sub(r"[`*_\[\]()]", "", text)
    cleaned = "".join(ch.lower() if ch.isalnum() or ch in "-_ " else "" for ch in cleaned)
    return cleaned.replace(" ", "-")


def markdown_anchors(text: str) -> set[str]:
    """Collect heading slugs and explicit HTML anchors in a Markdown document."""
    anchors: set[str] = set()
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = HEADING_RE.match(line)
        if heading:
            anchors.add(heading_slug(heading.group(1)))
        for match in re.finditer(r"<a\s+(?:id|name)=\"([^\"]+)\"", line, re.IGNORECASE):
            anchors.add(match.group(1).lower())
    return anchors


def strip_code_fences(text: str) -> str:
    """Blank lines inside fenced code blocks so inline examples are not validated."""
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else line)
    return "\n".join(out)


def default_documents() -> list[Path]:
    files = [REPO_ROOT / name for name in DEFAULT_FILES]
    for pattern in DEFAULT_GLOBS:
        files.extend(sorted(REPO_ROOT.glob(pattern)))
    return sorted(set(files))


def check_file(path: Path, root: Path = REPO_ROOT) -> list[BrokenLink]:
    text = strip_code_fences(path.read_text(encoding="utf-8"))
    anchors_by_file: dict[Path, set[str]] = {}
    broken: list[BrokenLink] = []
    for match in LINK_RE.finditer(text):
        target = match.group(1) or match.group(2) or ""
        target = unquote(target.strip())
        if not target or target.lower().startswith(EXTERNAL_SCHEMES):
            continue
        file_part, sep, fragment = target.partition("#")
        resolved = (path.parent / file_part).resolve() if file_part else path.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            broken.append(BrokenLink(path, target, "link escapes repository root"))
            continue
        if file_part and not resolved.exists():
            broken.append(BrokenLink(path, target, "file not found"))
            continue
        if sep and fragment and resolved.suffix.lower() == ".md":
            if resolved not in anchors_by_file:
                anchors_by_file[resolved] = markdown_anchors(resolved.read_text(encoding="utf-8"))
            slug = unquote(fragment).lower()
            if slug not in anchors_by_file[resolved]:
                broken.append(BrokenLink(path, target, "heading anchor not found"))
    return broken


def check_files(files: list[Path], root: Path = REPO_ROOT) -> list[BrokenLink]:
    broken: list[BrokenLink] = []
    for path in files:
        broken.extend(check_file(path, root=root))
    return broken


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="Markdown files to check")
    args = parser.parse_args(argv)
    files = [f.resolve() for f in args.files] if args.files else default_documents()
    broken = check_files(files)
    if broken:
        print(f"Broken links ({len(broken)}):", file=sys.stderr)
        for item in broken:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"OK: {len(files)} Markdown files checked, no broken relative links")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
