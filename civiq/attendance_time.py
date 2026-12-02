"""Integer-minute rules for merged work intervals."""

from collections.abc import Iterable
from datetime import datetime, timedelta

Interval = tuple[datetime, datetime]


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Merge overlapping and adjoining half-open intervals."""
    merged = []
    for start, end in sorted(intervals):
        if end <= start:
            raise ValueError("Interval end must be after its start.")
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))
    return merged


def overlap_minutes(intervals: Iterable[Interval], start: datetime, end: datetime) -> int:
    """Count the integer minutes in the union of the clipped intervals."""
    if end <= start:
        return 0
    return sum(
        (min(end, right) - max(start, left)) // timedelta(minutes=1)
        for left, right in merge_intervals(intervals)
        if left < end and start < right
    )


def night_overtime_minutes(total_minutes: int) -> int:
    """Return only the minutes after the first two hours of the duty."""
    return max(total_minutes - 120, 0)


def round_monthly_hours(total_minutes: int) -> int:
    """Round a nonnegative monthly total once, with 30 minutes rounding up."""
    return (total_minutes + 30) // 60
