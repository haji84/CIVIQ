"""Build a duty journal from the roster and any available dispatch records."""

from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from uuid import uuid4

from .attendance import _assign
from .attendance_roster import DAY_SHIFT, KAKEROMA, STATIONS, UNKNOWN, at, compact
from .duty_log import normalize_entry
from .journal_clock import ONE_DAY, activity_times, duty_window
from .workbook import WorkbookError

ACTIVITY_TYPES = ("救急", "消防", "支援", "出動", "訓練", "点検", "引継ぎ", "時間外", "その他")
WEEKDAYS = "月火水木金土日"


@dataclass(frozen=True)
class Activity:
    event_id: str
    category: str
    start: datetime
    end: datetime
    people: tuple[str, ...]
    detail: str = ""
    source: str = ""
    source_station: str = ""
    vehicle: str = ""


@dataclass(frozen=True)
class Journal:
    day: date
    station: str
    day_staff: tuple[str, ...]
    night_staff: tuple[str, ...]
    activities: tuple[Activity, ...] = ()
    notes: str = ""
    warnings: tuple[str, ...] = ()
    revision: int = 0
    roster_hash: str = ""
    dispatch_hash: str = ""


def names(values):
    by_identity = {}
    for name in values:
        identity = compact(name)
        if identity and identity not in by_identity:
            by_identity[identity] = name.strip()
    return tuple(by_identity.values())


def _station_for(shift, instant):
    if shift is None:
        return ""
    if shift.night_kind in STATIONS:
        night_start = at(shift.day, 17) if shift.night_kind == KAKEROMA else at(shift.day, 17, 15)
        if instant >= night_start:
            return shift.night_kind
    if shift.day_kind == DAY_SHIFT:
        return shift.day_station
    return shift.day_kind if shift.day_kind in STATIONS else ""


def _dispatch_owner(event, roster):
    assignments = set()
    for person in event.people:
        shift, _ = _assign(roster, compact(person), event)
        station = _station_for(shift, event.start)
        if station:
            assignments.add((shift.day, station))
    relevant = {(day, station) for day, station in assignments if not event.station or station == event.station}
    if len(relevant) == 1:
        day, station = next(iter(relevant))
        review = "従事者に別の署所の勤務が含まれます。応援の扱いを確認してください。" if assignments - relevant else ""
        return day, station, review
    if len(relevant) > 1:
        return None, "", "従事者の当務日または署所が分かれています。"
    if event.station in STATIONS:
        day = event.start.date()
        begin, _ = duty_window(day, event.station)
        if event.start < begin:
            day -= ONE_DAY
        return day, event.station, "勤務表の割当と一致しません。"
    return None, "", ""


def _dispatch_activities(day, station, roster, dispatch, warnings):
    activities, matched = [], set()
    for event in dispatch.events:
        if not day <= event.start.date() <= day + ONE_DAY:
            continue
        event_day, event_station, warning = _dispatch_owner(event, roster)
        if event_day != day or event_station != station:
            if warning and event_day is None and (not event.station or event.station == station):
                warnings.append(f"{event.source}　{warning}")
            if (station == KAKEROMA == event.station and event.start >= at(day + ONE_DAY, 7, 30)
                    and any(_missing_kakeroma_next_day(roster, compact(person), day) for person in event.people)):
                warnings.append(f"{event.source}　翌日の勤務表がありません。加計呂麻の翌7:30以降の当務を確認してください。")
            continue
        if warning:
            warnings.append(f"{event.source}　{warning}")
        matched.add(event.source)
        key = f"{event.source}|{event.start.isoformat()}"
        activities.append(Activity(
            "excel-" + sha256(key.encode()).hexdigest()[:24],
            event.category, event.start, event.end, event.people, source=event.source,
            source_station=event.station, vehicle=event.vehicle,
        ))
    for item in dispatch.review:
        if item.source in matched or (
            item.day == day and (not item.station or item.station == station)
        ) or (item.day in (None, day + ONE_DAY) and item.station == station):
            warnings.append("　".join(part for part in (item.source, item.person, item.message) if part))
    return tuple(sorted(activities, key=lambda activity: (activity.start, activity.source)))


def _missing_kakeroma_next_day(roster, person, day):
    prior = roster.shifts.get((person, day))
    return prior is not None and prior.night_kind == KAKEROMA and (person, day + ONE_DAY) not in roster.shifts


def build_journal(day, station, roster, dispatch=None):
    """Use the selected day's actual roster codes to create editable staffing candidates."""
    duty_window(day, station)
    shifts = [shift for shift in roster.shifts.values() if shift.day == day]
    if not shifts:
        raise WorkbookError("勤務表にこの日付がありません。対象日を確認してください。")
    warnings = []
    day_staff, night_staff = [], []
    for shift in shifts:
        if shift.day_kind == station or shift.day_kind == DAY_SHIFT and shift.day_station == station:
            day_staff.append(shift.name)
        if shift.night_kind == station:
            night_staff.append(shift.name)
        if shift.day_kind == DAY_SHIFT and not shift.day_station:
            warnings.append(f"{shift.source}　{shift.name}の日勤の署所を確認してください。")
        if UNKNOWN in (shift.day_kind, shift.night_kind):
            warnings.append(f"{shift.source}　{shift.name}の勤務記号「{shift.marker}」を確認してください。")
    if not day_staff and not night_staff:
        warnings.append("選んだ署所の勤務候補がありません。勤務表や交代を確認してください。")
    activities = _dispatch_activities(day, station, roster, dispatch, warnings) if dispatch else ()
    return Journal(
        day, station, names(day_staff), names(night_staff), activities, warnings=tuple(dict.fromkeys(warnings)),
        roster_hash=roster.source_hash, dispatch_hash=dispatch.source_hash if dispatch else "",
    )


def activity_record(day, activity):
    return {
        "event_id": activity.event_id, "duty_date": day.isoformat(), "category": activity.category,
        "starts_at": activity.start.isoformat(timespec="minutes"), "ends_at": activity.end.isoformat(timespec="minutes"),
        "participant_ids": list(activity.people), "detail": activity.detail, "source": activity.source,
        "source_station": activity.source_station, "vehicle": activity.vehicle,
    }


def new_activity(day, station, category, starts, ends, people, detail="", *, next_day=False, event_id=None, vehicle=""):
    if category not in ACTIVITY_TYPES:
        raise WorkbookError("業務区分を選んでください。")
    try:
        start, end = activity_times(day, station, starts, ends, next_day=next_day)
    except ValueError as exc:
        raise WorkbookError(str(exc)) from exc
    activity = Activity(event_id or uuid4().hex, category, start, end, names(people), detail.strip(), vehicle=vehicle.strip())
    if not activity.people:
        raise WorkbookError("従事者を1人以上選んでください。")
    normalize_entry(activity_record(day, activity))
    return activity
