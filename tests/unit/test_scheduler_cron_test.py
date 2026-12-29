"""Unit tests for the lightweight 5-field cron parser (PS-17)."""

from datetime import UTC, datetime

import pytest

from app.workers.cron import parse_cron


def test_parse_every_field_form() -> None:
    cron = parse_cron("*/15 1-3/2 1,15 1,6 0,7")
    assert cron.minutes == frozenset({0, 15, 30, 45})
    assert cron.hours == frozenset({1, 3})
    assert cron.days_of_month == frozenset({1, 15})
    assert cron.months == frozenset({1, 6})
    assert cron.days_of_week == frozenset({0})


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-2 * * * *",
        "a * * * *",
        "1,,2 * * * *",
    ],
)
def test_invalid_expressions_rejected(expression: str) -> None:
    with pytest.raises(ValueError):
        parse_cron(expression)


def test_matches_utc() -> None:
    cron = parse_cron("0 2 * * *")
    assert cron.matches(datetime(2026, 1, 1, 2, 0, tzinfo=UTC))
    assert not cron.matches(datetime(2026, 1, 1, 2, 1, tzinfo=UTC))
    assert not cron.matches(datetime(2026, 1, 1, 3, 0, tzinfo=UTC))


def test_day_of_month_and_day_of_week_or_semantics() -> None:
    # 2026-01-01 is Thursday (dow=4); 2026-01-15 is Thursday (dow=4).
    cron = parse_cron("0 0 1 * 0")
    assert cron.matches(datetime(2026, 1, 1, 0, 0, tzinfo=UTC))  # dom match
    assert cron.matches(datetime(2026, 1, 4, 0, 0, tzinfo=UTC))  # Sunday dow match
    assert not cron.matches(datetime(2026, 1, 2, 0, 0, tzinfo=UTC))


def test_next_after_crosses_day_and_month() -> None:
    cron = parse_cron("30 1 * * *")
    assert cron.next_after(datetime(2026, 1, 31, 1, 30, tzinfo=UTC)) == datetime(
        2026, 2, 1, 1, 30, tzinfo=UTC
    )
    assert cron.next_after(datetime(2026, 1, 31, 1, 29, tzinfo=UTC)) == datetime(
        2026, 1, 31, 1, 30, tzinfo=UTC
    )


def test_next_after_leap_day() -> None:
    cron = parse_cron("0 0 29 2 *")
    assert cron.next_after(datetime(2024, 2, 28, 0, 0, tzinfo=UTC)) == datetime(
        2024, 2, 29, 0, 0, tzinfo=UTC
    )
    assert cron.next_after(datetime(2024, 2, 29, 0, 0, tzinfo=UTC)) == datetime(
        2028, 2, 29, 0, 0, tzinfo=UTC
    )


def test_next_after_impossible_date_raises() -> None:
    with pytest.raises(ValueError, match="No matching time"):
        parse_cron("0 0 31 2 *").next_after(datetime(2026, 1, 1, tzinfo=UTC))


def test_due_slots_half_open_and_capped() -> None:
    cron = parse_cron("0 * * * *")
    slots = cron.due_slots(
        datetime(2026, 1, 1, 1, 0, tzinfo=UTC),
        datetime(2026, 1, 1, 3, 15, tzinfo=UTC),
    )
    assert slots == [
        datetime(2026, 1, 1, 2, 0, tzinfo=UTC),
        datetime(2026, 1, 1, 3, 0, tzinfo=UTC),
    ]
    assert (
        cron.due_slots(
            datetime(2026, 1, 1, 3, 0, tzinfo=UTC), datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
        )
        == []
    )
    assert (
        len(
            cron.due_slots(
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                datetime(2026, 1, 5, 0, 0, tzinfo=UTC),
                max_slots=5,
            )
        )
        == 5
    )
