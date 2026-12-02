"""Generate a local, traceable monthly review of attendance and dispatches."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .attendance_events import Dispatch, Review, read_dispatch, read_duty_log
from .attendance_roster import (
    AFTER_DUTY, HOLIDAY, KAKEROMA, OFF, SETOUCHI, STATIONS, UNKNOWN, Roster, Shift, at, compact, read_roster,
)
from .attendance_time import merge_intervals, night_overtime_minutes, overlap_minutes, round_monthly_hours
from .workbook import WorkbookError

ONE_MINUTE = timedelta(minutes=1)
ONE_DAY = timedelta(days=1)
RULE_LABEL = "照合用 2026-12-02（20:30～翌5:00の当務内120分超・加計呂麻の翌7:30以降・月末丸め）"


@dataclass
class Inputs:
    roster: Roster
    dispatch: Dispatch
    log_events: list
    sources: tuple

    @property
    def months(self):
        return self.roster.months

    @property
    def suggested_month(self):
        recorded = {day.isoformat()[:7] for day in self.dispatch.days}
        recorded.update((event.duty_date or event.start.date()).isoformat()[:7] for event in self.log_events)
        return max(set(self.months) & recorded, default=self.months[0])


@dataclass(frozen=True)
class Daily:
    shift: Shift
    sources: tuple
    intervals: tuple
    night_band: int
    deep_night: int
    threshold_minutes: int
    kakeroma_tail: int
    overtime: int
    night_allowance: int


@dataclass(frozen=True)
class PersonMonth:
    person: str
    name: str
    overtime: int
    rounded_hours: int
    night_allowance: int
    deep_night: int
    night_tours: int


@dataclass
class Monthly:
    month: str
    people: list
    days: list
    review: list
    sources: tuple
    dispatch_coverage: tuple


def load_inputs(roster_path, dispatch_path=None, log_path=None, journal_folder=None):
    roster = read_roster(roster_path)
    dispatch = Dispatch([], [], set(), "")
    logs = []
    sources = [(Path(roster_path).name, roster.source_hash)]
    if dispatch_path:
        dispatch = read_dispatch(dispatch_path, roster.people)
        sources.append((Path(dispatch_path).name, dispatch.source_hash))
    if log_path:
        logs, digest = read_duty_log(log_path)
        sources.append((Path(log_path).name, digest))
    if journal_folder:
        from .journal_store import DATABASE_NAME, JournalStore
        saved, digest = JournalStore(journal_folder).monthly_events(include_imported=not dispatch_path)
        logs.extend(saved)
        if digest:
            sources.append((DATABASE_NAME, digest))
    return Inputs(roster, dispatch, logs, tuple(sources))


def _holds(shift, instant):
    return shift is not None and any(start <= instant < end for start, end in shift.scheduled())


def _assign(roster, person, event):
    """Use the assigned duty date when present, else use the roster's actual shifts."""
    if event.duty_date is not None:
        if (event.start.date() - event.duty_date).days not in (0, 1):
            return None, "勤務日と実日時の関係を確認してください。"
        return roster.shifts.get((person, event.duty_date)), ""
    today = event.start.date()
    current = roster.shifts.get((person, today))
    prior = roster.shifts.get((person, today - ONE_DAY))
    on_duty_now = _holds(current, event.start)
    on_prior_duty = prior is not None and prior.night_kind in STATIONS and _holds(prior, event.start)
    if on_prior_duty and on_duty_now:
        if event.station == prior.night_kind != current.day_kind:
            return prior, ""
        if event.station == current.day_kind != prior.night_kind:
            return current, ""
        return None, "前日と当日の勤務が重なります。どちらの当務か確認してください。"
    if on_prior_duty:
        return prior, ""
    if on_duty_now:
        return current, ""
    if prior is not None and prior.night_kind == KAKEROMA and event.start >= at(today, 7, 30):
        if event.station == KAKEROMA and current is not None:
            off_today = current.day_kind in (AFTER_DUTY, OFF, HOLIDAY)
            starts_later = any(event.start < begin for begin, _ in current.scheduled())
            if off_today or starts_later:
                return prior, ""
    if current is not None and current.day_kind == AFTER_DUTY and current.night_kind == AFTER_DUTY:
        return None, "明けの出動です。前日の当務と応援・時間外の記録を確認してください。"
    return current, ""


def _clip(intervals, lower, upper):
    return [(max(start, lower), min(end, upper)) for start, end in intervals if start < upper and lower < end]


def _after_minutes(intervals, free_minutes):
    remaining = timedelta(minutes=free_minutes)
    result = []
    for start, end in intervals:
        consumed = min(remaining, end - start)
        remaining -= consumed
        if start + consumed < end:
            result.append((start + consumed, end))
    return result


def _difference(intervals, excluded):
    result = []
    for start, end in intervals:
        for left, right in excluded:
            if right <= start:
                continue
            if left >= end:
                break
            if start < left:
                result.append((start, left))
            start = max(start, right)
            if start >= end:
                break
        if start < end:
            result.append((start, end))
    return result


def _minutes(intervals):
    return sum((end - start) // ONE_MINUTE for start, end in intervals)


def _month_label(day):
    return day.isoformat()[:7]


def _group_events(inputs, first, stop, review):
    grouped = defaultdict(list)
    for event in (*inputs.dispatch.events, *inputs.log_events):
        hint = event.duty_date or event.start.date()
        if not first - ONE_DAY <= hint < stop + ONE_DAY:
            continue
        for name in event.people:
            key = compact(name)
            shift, reason = _assign(inputs.roster, key, event)
            if shift is None:
                if first <= hint < stop:
                    review.append(Review(hint, event.source, reason or "勤務実績に該当する職員・勤務日がありません。", name))
                continue
            grouped[shift].append(event)
    return grouped


def _daily(shift, events, prior_claims, review):
    day = shift.day
    following = day + ONE_DAY
    intervals = merge_intervals((event.start, event.end) for event in events)
    scheduled = merge_intervals(shift.scheduled())
    dispatches = merge_intervals(
        (event.start, event.end) for event in events
        if event.category in ("救急", "消防", "支援", "dispatch", "出動")
    )
    band = _clip(dispatches, at(day, 20, 30), at(following, 5))
    band_minutes = _minutes(band)
    deep = overlap_minutes(dispatches, at(day, 22), at(following, 5))
    eligible_night = shift.night_kind in STATIONS
    night_excess = night_overtime_minutes(band_minutes) if eligible_night else 0
    trailing = []
    if shift.night_kind == KAKEROMA:
        trailing = _clip(intervals, at(following, 7, 30), at(following + ONE_DAY, 0))
    declared = merge_intervals(
        (event.start, event.end) for event in events if event.category in ("overtime", "時間外")
    )
    declared_outside = _difference(declared, scheduled)
    proposed = merge_intervals(trailing + _after_minutes(band, band_minutes - night_excess) + declared_outside)
    credit = _difference(proposed, prior_claims)
    sources = tuple(sorted({event.source for event in events}))
    source = "、".join(sources)

    if UNKNOWN in (shift.day_kind, shift.night_kind):
        review.append(Review(day, shift.source, f"勤務記号「{shift.marker}」が未確認です。", shift.name))
    if not eligible_night and deep:
        review.append(Review(day, source, "夜勤の割当がありません。深夜勤務の扱いを確認してください。", shift.name))
    if eligible_night and deep >= 120:
        review.append(Review(day, source, "深夜活動が2時間以上です。夜間特殊勤務手当の扱いを確認してください。", shift.name))
    if any(_month_label(t.date()) != _month_label(day) for pair in intervals for t in (pair[0], pair[1] - ONE_MINUTE)):
        review.append(Review(day, source, "月をまたぐ出動です。勤務日で集計しています。", shift.name))
    if any(event.station and event.station not in (shift.day_kind, shift.night_kind) for event in events):
        review.append(Review(day, source, "出動の署所と勤務実績の割当が異なります。", shift.name))
    outside = _difference(intervals, merge_intervals(scheduled + trailing + declared_outside))
    if outside:
        review.append(Review(day, source, "所定勤務外の区間があります。応援・勤務変更・時間外命令を確認してください。", shift.name))
    noon = overlap_minutes(intervals, at(day, 12), at(day, 13))
    evening = shift.night_kind == SETOUCHI and overlap_minutes(intervals, at(day, 17, 15), at(day, 18, 15))
    if noon or evening:
        review.append(Review(day, source, "昼・夕の休憩候補と重なります。実際の休憩割当を確認してください。", shift.name))
    if _minutes(credit) != _minutes(proposed):
        review.append(Review(day, source, "別の勤務日と重複する時間外候補を除きました。", shift.name))

    return Daily(
        shift, sources, tuple(intervals), band_minutes, deep, night_excess,
        _minutes(trailing), _minutes(credit), max(0, deep - night_excess) if eligible_night else 0,
    ), proposed


def calculate_month(inputs, month):
    if month not in inputs.months:
        raise WorkbookError("勤務実績に対象月がありません。")
    first = date.fromisoformat(month + "-01")
    stop = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    review = [item for item in inputs.dispatch.review if item.day is None or first <= item.day < stop]
    coverage = tuple(sorted(day for day in inputs.dispatch.days if first <= day < stop))
    if not coverage and inputs.dispatch.source_hash:
        review.append(Review(first, "夜間出動ブック", "出動Excelに対象月の記録がありません。入力の対象月を確認してください。"))
    grouped = _group_events(inputs, first, stop, review)
    claims, people = defaultdict(list), defaultdict(list)
    details = []
    for shift in sorted(grouped, key=lambda item: (item.day, item.person)):
        messages = review if first <= shift.day < stop else []
        daily, proposed = _daily(shift, grouped[shift], claims[shift.person], messages)
        claims[shift.person] = merge_intervals(claims[shift.person] + proposed)
        if first <= shift.day < stop:
            details.append(daily)
            people[shift.person].append(daily)
    employees = {
        shift.person: shift.name for shift in inputs.roster.shifts.values() if first <= shift.day < stop
    }
    summary = []
    for person, name in sorted(employees.items()):
        records = people[person]
        minutes = sum(record.overtime for record in records)
        summary.append(PersonMonth(
            person, name, minutes, round_monthly_hours(minutes),
            sum(record.night_allowance for record in records),
            sum(record.deep_night for record in records),
            sum(record.deep_night > 0 and record.shift.night_kind in STATIONS for record in records),
        ))
    review = sorted(set(review), key=lambda item: (item.day or date.min, item.person, item.source, item.message))
    return Monthly(month, summary, details, review, inputs.sources, coverage)
