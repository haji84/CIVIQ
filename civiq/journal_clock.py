"""Local whole-minute times for one CIVIQ duty."""

import re
from datetime import timedelta

from .attendance_roster import KAKEROMA, STATIONS, at

ONE_DAY = timedelta(days=1)


def duty_window(day, station):
    """Return the half-open duty interval for a station in JST."""
    if station not in STATIONS:
        raise ValueError("署所を選んでください。")
    hour = 7 if station == KAKEROMA else 8
    return at(day, hour, 30), at(day + ONE_DAY, hour, 30)


def _clock(day, value):
    match = re.fullmatch(r"([0-9]{1,2}):([0-9]{2})", value.strip())
    if match is None:
        raise ValueError("時刻は時:分で入力してください。")
    hour, minute = map(int, match.groups())
    if hour > 23 or minute > 59:
        raise ValueError("時刻は0:00から23:59の間で入力してください。")
    return at(day, hour, minute)


def activity_times(day, station, starts, ends, *, next_day=False):
    """Map clock entry to actual JST dates, including overnight activity."""
    boundary, _ = duty_window(day, station)
    start = _clock(day, starts)
    if start < boundary or next_day:
        start += ONE_DAY
    end = _clock(start.date(), ends)
    if end < start:
        end += ONE_DAY
    if end <= start or end.date() > day + ONE_DAY:
        raise ValueError("開始・終了と翌日の指定を確認してください。")
    return start, end
