"""PS-19: relative markdown links and heading anchors must be valid."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CHECKER_PY = ROOT / "scripts" / "check_markdown_links.py"


def load_checker() -> Any:
    spec = importlib.util.spec_from_file_location("oriahs_check_markdown_links", CHECKER_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_canonical_documentation_has_no_broken_links() -> None:
    checker = load_checker()
    docs = checker.default_documents()
    assert len(docs) >= 15
    assert (ROOT / "README.md") in docs
    assert (ROOT / "AGENTS.md") in docs
    assert (ROOT / "CONTRIBUTING.md") in docs
    assert (ROOT / "SECURITY.md") in docs
    assert (ROOT / "CHANGELOG.md") in docs
    assert (ROOT / "analitics" / "PROD-STAGE-PROMPTS.md") in docs
    assert checker.check_files(docs) == []


def test_detects_missing_file_and_anchor(tmp_path: Path) -> None:
    checker = load_checker()
    (tmp_path / "target.md").write_text("# Real Heading\n", encoding="utf-8")
    doc = tmp_path / "doc.md"
    doc.write_text(
        "[ok](./target.md#real-heading)\n"
        "[missing file](./nope.md)\n"
        "[missing anchor](./target.md#not-a-heading)\n"
        "[broken local anchor](#no-such-heading)\n"
        "[external](https://example.com/docs)\n"
        "[mailto](mailto:security@example.com)\n"
        "```markdown\n[fenced](./ignored.md)\n```\n",
        encoding="utf-8",
    )
    broken = checker.check_file(doc, root=tmp_path)
    assert len(broken) == 3
    reasons = {(item.target, item.reason) for item in broken}
    assert ("./nope.md", "file not found") in reasons
    assert ("./target.md#not-a-heading", "heading anchor not found") in reasons
    assert ("#no-such-heading", "heading anchor not found") in reasons


def test_heading_slug_handles_emoji_and_punctuation() -> None:
    checker = load_checker()
    assert checker.heading_slug("🎯 Development phases") == "-development-phases"
    assert checker.heading_slug("6. One-file installers (PS-15)") == "6-one-file-installers-ps-15"
