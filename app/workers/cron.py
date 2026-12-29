"""Lightweight 5-field UTC cron parser for the maintenance scheduler (PS-17).

Supports the standard Vixie-cron field syntax: ``*``, ``*/n``, ``a-b``,
``a-b/n`` and comma-separated lists. No external scheduler dependency is
needed — ``asyncio`` drives the tick loop and this module resolves due slots.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

__all__ = ["CronExpression", "parse_cron"]

_MINUTE_RANGE = (0, 59)
_HOUR_RANGE = (0, 23)
_DOM_RANGE = (1, 31)
_MONTH_RANGE = (1, 12)
_DOW_RANGE = (0, 7)  # 0 and 7 are Sunday

_MAX_SEARCH_YEARS = 5
_MAX_DUE_SLOTS = 1440  # at most one day of missed slots per tick


def _parse_field(
    raw: str, low: int, high: int, *, allow_sunday_seven: bool = False
) -> frozenset[int]:
    """Parse one cron field into a concrete set of integer values."""
    values: set[int] = set()
    for part in raw.split(","):
        if not part:
            raise ValueError(f"Empty cron field part in {raw!r}")
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            if not step_str.isdigit() or int(step_str) <= 0:
                raise ValueError(f"Invalid cron step in {part!r}")
            step = int(step_str)
        else:
            base = part

        if base == "*":
            start, end = low, high
        elif "-" in base:
            start_str, end_str = base.split("-", 1)
            if not start_str.isdigit() or not end_str.isdigit():
                raise ValueError(f"Invalid cron range in {part!r}")
            start, end = int(start_str), int(end_str)
            if start > end:
                raise ValueError(f"Reversed cron range in {part!r}")
        elif base.isdigit():
            start = end = int(base)
            if allow_sunday_seven and start == 7:
                start = end = 0
        else:
            raise ValueError(f"Invalid cron token in {part!r}")

        if start < low or end > high:
            raise ValueError(f"Cron value out of range [{low}, {high}]: {part!r}")
        values.update(range(start, end + 1, step))

    if not values:
        raise ValueError(f"Empty cron field: {raw!r}")
    return frozenset(values)


class CronExpression:
    """Parsed 5-field cron expression evaluated in UTC."""

    def __init__(self, expression: str) -> None:
        fields = expression.strip().split()
        if len(fields) != 5:
            raise ValueError(f"Cron expression must have 5 fields: {expression!r}")
        minute, hour, dom, month, dow = fields
        self.expression = expression.strip()
        self.minutes = _parse_field(minute, *_MINUTE_RANGE)
        self.hours = _parse_field(hour, *_HOUR_RANGE)
        self.days_of_month = _parse_field(dom, *_DOM_RANGE)
        self.months = _parse_field(month, *_MONTH_RANGE)
        self.days_of_week = _parse_field(dow, *_DOW_RANGE, allow_sunday_seven=True)
        # Standard cron: when both day fields are restricted, they are OR-ed.
        self._dom_restricted = dom != "*"
        self._dow_restricted = dow != "*"

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.days_of_month
        # Python weekday(): Monday=0..Sunday=6 -> cron: Sunday=0..Saturday=6.
        cron_dow = (dt.weekday() + 1) % 7
        dow_ok = cron_dow in self.days_of_week
        if self._dom_restricted and self._dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def matches(self, dt: datetime) -> bool:
        """Return True if the (UTC) datetime falls on a scheduled minute."""
        utc_dt = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        return (
            utc_dt.minute in self.minutes
            and utc_dt.hour in self.hours
            and utc_dt.month in self.months
            and self._day_matches(utc_dt)
        )

    def next_after(self, dt: datetime) -> datetime:
        """Return the first scheduled UTC minute strictly after ``dt``.

        Raises ``ValueError`` if no matching minute exists within 5 years
        (e.g. ``0 0 31 2 *``).
        """
        utc_dt = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        candidate = (utc_dt + timedelta(minutes=1)).replace(second=0, microsecond=0)
        last_year = candidate.year + _MAX_SEARCH_YEARS
        sorted_hours = sorted(self.hours)
        sorted_minutes = sorted(self.minutes)

        while candidate.year <= last_year:
            if candidate.month not in self.months:
                days_in_month = _days_in_month(candidate.year, candidate.month)
                candidate = candidate.replace(day=1, hour=0, minute=0) + timedelta(
                    days=days_in_month
                )
                continue
            if not self._day_matches(candidate):
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            for hour in sorted_hours:
                if candidate.hour > hour:
                    continue
                for minute in sorted_minutes:
                    moment = candidate.replace(hour=hour, minute=minute)
                    if moment > utc_dt:
                        return moment
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
        raise ValueError(
            f"No matching time within {_MAX_SEARCH_YEARS} years for {self.expression!r}"
        )

    def due_slots(
        self,
        start: datetime,
        end: datetime,
        *,
        max_slots: int = _MAX_DUE_SLOTS,
    ) -> list[datetime]:
        """Return scheduled UTC minutes in ``(start, end]`` (at most ``max_slots``)."""
        start_utc = start.astimezone(UTC) if start.tzinfo else start.replace(tzinfo=UTC)
        end_utc = end.astimezone(UTC) if end.tzinfo else end.replace(tzinfo=UTC)
        if end_utc <= start_utc:
            return []

        slots: list[datetime] = []
        cursor = start_utc
        while len(slots) < max_slots:
            try:
                nxt = self.next_after(cursor)
            except ValueError:
                break
            if nxt > end_utc:
                break
            slots.append(nxt)
            cursor = nxt
        return slots


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (datetime(year, month + 1, 1, tzinfo=UTC) - datetime(year, month, 1, tzinfo=UTC)).days


def parse_cron(expression: str) -> CronExpression:
    """Parse a 5-field cron expression (raises ``ValueError`` when invalid)."""
    return CronExpression(expression)
