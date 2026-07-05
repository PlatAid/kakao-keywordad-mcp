"""Split a yyyyMMdd date range into windows of at most `max_days` (inclusive).

Kakao report endpoints likely cap the queryable span per request (exact max
awaits live verification). This utility lets the report path fetch a long range
as several throttled sub-requests. Pure and unit-tested; the report layer
concatenates the per-window rows (metric summation is deferred until live field
names are confirmed).
"""

from __future__ import annotations

from datetime import date, timedelta


def _parse(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def _fmt(d: date) -> str:
    return f"{d.year:04d}{d.month:02d}{d.day:02d}"


def chunk_date_range(
    start: str, end: str, max_days: int | None
) -> list[tuple[str, str]]:
    """Return [(start,end), ...] windows covering [start,end], each ≤ max_days.

    max_days None/≤0 → a single window (no chunking). Raises if end < start.
    """
    s, e = _parse(start), _parse(end)
    if e < s:
        raise ValueError(f"end({end}) < start({start})")
    if max_days is None or max_days <= 0:
        return [(start, end)]
    out: list[tuple[str, str]] = []
    cur = s
    while cur <= e:
        chunk_end = min(e, cur + timedelta(days=max_days - 1))
        out.append((_fmt(cur), _fmt(chunk_end)))
        cur = chunk_end + timedelta(days=1)
    return out
