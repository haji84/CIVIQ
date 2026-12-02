"""Read the dispatch workbook and the existing CIVIQ duty-log representation."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from .attendance_roster import JST, compact, station_name
from .duty_log import normalize_entry
from .workbook import UNAVAILABLE, Workbook, WorkbookError, text_value

CASES = "事案台帳"
CREWS = "出場隊員"
FIRE = "警防出動データ"
FIRE_PEOPLE = tuple("EFGHIJKLMN")


@dataclass(frozen=True)
class Event:
    start: datetime
    end: datetime
    people: tuple
    category: str
    station: str
    source: str
    duty_date: date | None = None
    awareness: datetime | None = None
    vehicle: str = ""


@dataclass(frozen=True)
class Review:
    day: date | None
    source: str
    message: str
    person: str = ""
    station: str = ""


@dataclass
class Dispatch:
    events: list
    review: list
    days: set
    source_hash: str


def _key_cell(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    label = compact(value)
    return str(int(label)) if label.isascii() and label.isdigit() and len(label) < 12 else label


def _case_key(row):
    return tuple(_key_cell(row.get(column)) for column in "ABC")


def _selected_rows(book, sheet, expected, *other_columns):
    rows = book.rows(sheet, set(expected).union(other_columns))
    number, header = next(rows, (None, {}))
    if number != 1 or any(compact(header.get(k)) != compact(v) for k, v in expected.items()):
        raise WorkbookError(f"「{sheet}」の見出しが合いません。夜間出動の元ブックを選んでください。")
    return rows


def _chosen_people(people, known, station, day, source, review):
    recognised = []
    for name in people:
        if compact(name) in known:
            recognised.append(name)
        elif station:
            review.append(Review(day, source, "勤務実績に同じ氏名がありません。", name, station))
    if not people and station:
        review.append(Review(day, source, "出動の従事者が記録されていません。", station=station))
    return tuple(recognised)


def _times(book, day, row):
    awareness, _ = book.timestamp(day, row.get("O"))
    start, absolute_start = book.timestamp(day, row.get("P"))
    end, absolute_end = book.timestamp(day, row.get("S"))
    if start is None or end is None:
        return None
    if awareness is not None and not absolute_start and start < awareness:
        start += timedelta(days=1)
    if not absolute_end:
        end += start.date() - day
        if end < start:
            end += timedelta(days=1)
    if not timedelta(0) < end - start <= timedelta(days=1) or not 0 <= (start.date() - day).days <= 1:
        return None
    return start.replace(tzinfo=JST), end.replace(tzinfo=JST), awareness.replace(tzinfo=JST) if awareness else None


def _add_event(book, row, day, people, category, station, source, events, review, *, vehicle=""):
    if day is None:
        review.append(Review(None, source, "覚知年月日を読み取れません。", station=station))
        return
    stamps = _times(book, day, row)
    if stamps is None:
        review.append(Review(day, source, "出動・帰署時刻を確認してください。欠落、矛盾、または分未満の値があります。",
                             station=station))
        return
    start, end, aware = stamps
    events.append(Event(start, end, people, category, station, source, awareness=aware, vehicle=vehicle))


def _ambulance_events(book, known, events, review, days):
    crew_header = {"A": "覚知年月", "B": "署所コード", "C": "出場番号", "E": "隊員コード"}
    crews, crew_sources, unresolved_crews = defaultdict(dict), {}, defaultdict(list)
    for number, row in _selected_rows(book, CREWS, crew_header):
        key, name = _case_key(row), text_value(row.get("E"))
        if row.get("E") is UNAVAILABLE:
            unresolved_crews[key].append(f"{CREWS}!E{number}")
        if not name:
            continue
        if not all(key):
            if compact(name) in known:
                review.append(Review(None, f"{CREWS}!E{number}", "隊員行の事案キーが欠けています。", name))
            continue
        identity = compact(name)
        crews[key][identity] = name
        crew_sources[(key, identity)] = f"{CREWS}!E{number}"

    case_header = {
        "A": "覚知年月", "B": "署所コード", "C": "出場番号", "F": "覚知年月日",
        "P": "出場時間", "S": "帰署時間", "AW": "出動車両",
    }
    records, seen, conflicts = [], {}, set()
    preceding = defaultdict(set)
    for number, row in _selected_rows(book, CASES, case_header, "O", "AZ"):
        key = _case_key(row)
        day = book.day(row.get("F"))
        if day:
            days.add(day)
        source = f"{CASES}!{number}行"
        station = station_name(row.get("AW"))
        people = _chosen_people(crews.get(key, {}).values(), known, station, day, source, review)
        if not all(key):
            if people or station:
                review.append(Review(day, source, "事案キーを確認してください。", station=station))
            continue
        signature = (day, *(row.get(column) for column in ("O", "P", "S", "AW", "AZ")))
        if key in seen:
            earlier, earlier_source, relevant = seen[key]
            if signature != earlier:
                conflicts.add(key)
                if relevant or people or station:
                    sources = f"{earlier_source}、{source}"
                    note = "同じ事案キーの内容が異なるため、集計を保留しました。"
                    earlier_day = earlier[0]
                    if earlier_day is None or day is None:
                        review.append(Review(None, sources, note))
                    else:
                        review.append(Review(earlier_day, sources, note))
                        if (earlier_day.year, earlier_day.month) != (day.year, day.month):
                            review.append(Review(day, sources, note))
            continue
        seen[key] = (signature, source, bool(people or station))
        if people or station:
            for cell in unresolved_crews.get(key, ()):
                review.append(Review(day, cell, "隊員欄の数式エラー・保存値の欠落を確認してください。", station=station))
        if not people:
            continue
        records.append((row, key, day, people, station, source))

    records = [record for record in records if record[1] not in conflicts]
    for row, key, day, people, station, _ in records:
        if station and row.get("O") is not None and row.get("AZ") is not None:
            preceding[(key[0], key[2], day, row["O"], row["AZ"])].update(map(compact, people))

    for row, key, day, people, station, source in records:
        vehicle = compact(row.get("AW"))
        if "おおとり" in vehicle and "1" in vehicle and key[2].isdigit():
            prior = (key[0], str(int(key[2]) - 1), day, row.get("O"), row.get("AZ"))
            duplicate_people = preceding.get(prior, set())
            people = tuple(name for name in people if compact(name) not in duplicate_people)
        if people:
            _add_event(book, row, day, people, "救急", station, source, events, review, vehicle=text_value(row.get("AW")))
    for key in crews.keys() - seen.keys():
        for person, name in crews[key].items():
            if person in known:
                review.append(Review(None, crew_sources[(key, person)], "隊員行に対応する事案がありません。", name))


def _fire_events(book, known, events, review, days):
    headers = {"A": "覚知年月日", "B": "出動種別", "C": "署所", "E": "分隊長名", "P": "出動時間", "S": "帰署時間"}
    for number, row in _selected_rows(book, FIRE, headers, "D", "O", *FIRE_PEOPLE):
        source = f"{FIRE}!{number}行"
        day = book.day(row.get("A"))
        if day:
            days.add(day)
        station = station_name(row.get("C"))
        names = {compact(row.get(c)): text_value(row.get(c)) for c in FIRE_PEOPLE}
        names.pop("", None)
        people = _chosen_people(names.values(), known, station, day, source, review)
        if people or station:
            for column in FIRE_PEOPLE:
                if row.get(column) is UNAVAILABLE:
                    review.append(Review(day, f"{FIRE}!{column}{number}", "隊員欄の数式エラー・保存値の欠落を確認してください。",
                                         station=station))
        if people:
            category = "支援" if "支援" in text_value(row.get("B")) else "消防"
            _add_event(book, row, day, people, category, station, source, events, review, vehicle=text_value(row.get("D")))


def read_dispatch(path, known):
    events, review, days = [], [], set()
    with Workbook(path) as book:
        if not {CASES, CREWS, FIRE} <= book.sheets.keys():
            raise WorkbookError("事案台帳・出場隊員・警防出動データの3シートがある元ブックを選んでください。")
        _ambulance_events(book, known, events, review, days)
        _fire_events(book, known, events, review, days)
        return Dispatch(events, review, days, book.sha256)


def read_duty_log(path):
    """Accept a single entry or an array using the existing JSON validation."""
    try:
        with Path(path).open("rb") as source:
            payload = source.read(16 * 1024 * 1024 + 1)
        if len(payload) > 16 * 1024 * 1024:
            raise WorkbookError("勤務日誌JSONが大きすぎます。対象の月ごとに分けてください。")
        data = json.loads(payload.decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        if isinstance(exc, WorkbookError):
            raise
        raise WorkbookError("勤務日誌JSONを読み取れません。") from exc
    aliases = {}
    if isinstance(data, dict) and "entries" in data:
        records = data["entries"]
        aliases = data.get("employee_names", {})
        if not isinstance(records, list) or not isinstance(aliases, dict) or any(
            not key.strip() or not compact(name) for key, name in aliases.items()
        ):
            raise WorkbookError("勤務日誌JSONの entries と employee_names を確認してください。")
    else:
        records = data if isinstance(data, list) else [data]
    events, identifiers = [], set()
    for number, record in enumerate(records, 1):
        try:
            entry = normalize_entry(record)
        except ValueError as exc:
            raise WorkbookError(f"勤務日誌JSONの{number}件目を確認してください。") from exc
        if entry["event_id"] in identifiers:
            raise WorkbookError(f"勤務日誌JSONの{number}件目でイベントIDが重複しています。")
        identifiers.add(entry["event_id"])
        people = tuple(dict.fromkeys(aliases.get(person, person) for person in entry["participant_ids"]))
        events.append(Event(
            datetime.fromisoformat(entry["starts_at"]), datetime.fromisoformat(entry["ends_at"]),
            people, entry["category"], "", f"勤務日誌JSON・{number}件目",
            date.fromisoformat(entry["duty_date"]),
        ))
    return events, sha256(payload).hexdigest()
