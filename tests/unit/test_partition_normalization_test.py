"""Unit checks for legacy partition normalization helpers (PS-17, revision 015)."""

import importlib.util
from datetime import date
from pathlib import Path

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "015_normalize_search_events_partitions.py"
)
_spec = importlib.util.spec_from_file_location(
    "normalize_search_events_partitions", _MIGRATION_PATH
)
assert _spec is not None and _spec.loader is not None
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


def test_legacy_and_literal_bound_patterns() -> None:
    assert migration._LEGACY_NAME_RE.fullmatch("search_events_0000")
    assert migration._LEGACY_NAME_RE.fullmatch("search_events_0029") is not None
    assert migration._LEGACY_NAME_RE.fullmatch("search_events_20261229") is None
    assert migration._LEGACY_NAME_RE.fullmatch("search_events_default") is None

    expr = "FOR VALUES FROM ('2026-12-29') TO ('2026-12-30')"
    match = migration._LITERAL_BOUND_RE.search(expr)
    assert match is not None
    assert match.group(1) == "2026-12-29"
    assert match.group(2) == "2026-12-30"


def test_overlap_detection() -> None:
    existing = [(date(2026, 1, 1), date(2026, 1, 2)), (date(2026, 1, 3), date(2026, 1, 4))]
    assert migration._overlaps(date(2026, 1, 2), date(2026, 1, 3), existing) is False
    assert migration._overlaps(date(2026, 1, 1), date(2026, 1, 2), existing) is True
    assert migration._overlaps(date(2026, 1, 2), date(2026, 1, 4), existing) is True
