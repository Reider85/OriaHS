"""Normalize legacy search_events partitions to literal daily bounds (PS-17).

Migration 007 created ``search_events_0000..0029`` with expression bounds
``(CURRENT_DATE + INTERVAL 'N days')::timestamp`` and 4-digit names. Those
names do not match the ``search_events_YYYYMMDD`` convention used by
``scripts/run_partition_management.py`` / ``SearchEventQueries.list_partitions``,
and their ranges overlap with literal daily partitions created on the same day.

This migration converts legacy partitions in place without data loss:
each legacy partition is detached from the parent first (freeing its range),
then its rows are grouped by UTC date and copied into literal-bounded
``search_events_YYYYMMDD`` partitions (created together with their indexes),
and only after that is the detached legacy table dropped. Empty legacy
partitions are replaced by the corresponding literal partition when the range
is free. Safe to run when no legacy partitions remain.

Downgrade is intentionally a no-op: literal daily partitions are the canonical
format, and reverting would require destructive DDL.
"""

from __future__ import annotations

import re
from datetime import date

import sqlalchemy as sa
from alembic import op

revision = "015_normalize_search_events_partitions"
down_revision = "014_profile_update_state"
branch_labels = None
depends_on = None

_LEGACY_NAME_RE = re.compile(r"^search_events_([0-9]{4})$")
_LITERAL_BOUND_RE = re.compile(
    r"FROM \('([0-9]{4}-[0-9]{2}-[0-9]{2})[^']*'\) TO \('([0-9]{4}-[0-9]{2}-[0-9]{2})[^']*'\)"
)


def _existing_ranges(conn: sa.Connection) -> list[tuple[date, date]]:
    rows = conn.execute(
        sa.text(
            """
            SELECT pg_get_expr(c.relpartbound, c.oid) AS bound_expr
            FROM pg_inherits i
            JOIN pg_class c ON i.inhrelid = c.oid
            JOIN pg_class p ON i.inhparent = p.oid
            WHERE p.relname = 'search_events'
              AND c.relname != 'search_events_default'
            """
        )
    ).fetchall()
    ranges: list[tuple[date, date]] = []
    for row in rows:
        match = _LITERAL_BOUND_RE.search(row.bound_expr or "")
        if match:
            ranges.append((date.fromisoformat(match.group(1)), date.fromisoformat(match.group(2))))
    return ranges


def _overlaps(lower: date, upper: date, ranges: list[tuple[date, date]]) -> bool:
    return any(
        lower < existing_upper and existing_lower < upper
        for existing_lower, existing_upper in ranges
    )


def _create_daily_partition(day: date) -> str:
    name = f"search_events_{day.strftime('%Y%m%d')}"
    next_day = date.fromordinal(day.toordinal() + 1)
    op.execute(
        sa.text(
            f"""
            CREATE TABLE IF NOT EXISTS {name}
            PARTITION OF search_events
            FOR VALUES FROM ('{day.isoformat()}') TO ('{next_day.isoformat()}')
            """
        )
    )
    op.execute(
        sa.text(
            f"CREATE INDEX IF NOT EXISTS ix_{name}_user_time_idx "
            f"ON {name} (user_id, created_at DESC)"
        )
    )
    op.execute(
        sa.text(
            f"CREATE INDEX IF NOT EXISTS ix_{name}_exp_idx "
            f"ON {name} (experiment_id, created_at DESC)"
        )
    )
    return name


def upgrade() -> None:
    conn = op.get_bind()
    legacy_rows = conn.execute(
        sa.text(
            """
            SELECT c.relname AS partition_name
            FROM pg_inherits i
            JOIN pg_class c ON i.inhrelid = c.oid
            JOIN pg_class p ON i.inhparent = p.oid
            WHERE p.relname = 'search_events'
              AND c.relname ~ '^search_events_[0-9]{4}$'
            ORDER BY c.relname
            """
        )
    ).fetchall()

    for row in legacy_rows:
        legacy_name = str(row.partition_name)
        match = _LEGACY_NAME_RE.fullmatch(legacy_name)
        if not match:
            continue
        day_offset = int(match.group(1))

        # Detach first so its expression-bound range no longer conflicts with
        # the literal-bounded replacement we are about to create.
        op.execute(sa.text(f"ALTER TABLE search_events DETACH PARTITION {legacy_name}"))
        ranges = _existing_ranges(conn)
        data_dates = [
            date.fromisoformat(str(d))
            for d in conn.execute(
                sa.text(
                    f"SELECT DISTINCT (created_at AT TIME ZONE 'UTC')::date AS d "
                    f"FROM {legacy_name} ORDER BY d"
                )
            ).scalars()
        ]

        if not data_dates:
            effective_day = date.fromisoformat(
                str(
                    conn.execute(
                        sa.text("SELECT (CURRENT_DATE + :offset * INTERVAL '1 day')::date"),
                        {"offset": day_offset},
                    ).scalar_one()
                )
            )
            next_day = date.fromordinal(effective_day.toordinal() + 1)
            if not _overlaps(effective_day, next_day, ranges):
                _create_daily_partition(effective_day)
            op.execute(sa.text(f"DROP TABLE {legacy_name}"))
            continue

        # Data-bearing legacy partition: every row must be moved before DROP.
        for day in data_dates:
            next_day = date.fromordinal(day.toordinal() + 1)
            if _overlaps(day, next_day, ranges):
                raise RuntimeError(
                    f"Cannot normalize {legacy_name}: literal partition for {day} already exists"
                )
            target = _create_daily_partition(day)
            conn.execute(
                sa.text(
                    f"INSERT INTO {target} "
                    f"SELECT * FROM {legacy_name} "
                    f"WHERE (created_at AT TIME ZONE 'UTC')::date = :day"
                ),
                {"day": day.isoformat()},
            )
            ranges.append((day, next_day))

        op.execute(sa.text(f"DROP TABLE {legacy_name}"))


def downgrade() -> None:
    """No-op: normalized literal partitions remain valid and contain the data."""
