"""Turn the shared shift sheet format into a local attendance roster."""

import calendar
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .workbook import UNAVAILABLE, Workbook, WorkbookError, text_value

JST = timezone(timedelta(hours=9))
SETOUCHI = "瀬戸内消防分署"
KAKEROMA = "加計呂麻消防分駐所"
STATIONS = (SETOUCHI, KAKEROMA)
DAY_SHIFT = "日勤"
AFTER_DUTY = "明け"
OFF = "週休（公休）"
HOLIDAY = "祝日休"
ANNUAL_LEAVE = "日勤帯年休"
UNKNOWN = "要確認"
SCHEDULED = (*STATIONS, DAY_SHIFT)
SHIFT_CODES = {
    "●": SETOUCHI, "○": SETOUCHI, "◯": SETOUCHI, "〇": SETOUCHI,
    "加": KAKEROMA, "日": DAY_SHIFT, "□": DAY_SHIFT, "◻": DAY_SHIFT,
    "△": OFF, "休": HOLIDAY, "": AFTER_DUTY,
}
DAY_COLUMNS = tuple("EFGHIJKLMNOPQRSTUVWXYZ") + tuple("A" + c for c in "ABCDEFGHI")


def compact(value):
    return "".join(unicodedata.normalize("NFKC", text_value(value)).split())


def shift_marker(code):
    return compact(code).replace("\ufe0e", "").replace("\ufe0f", "")


def station_name(value):
    label = compact(value)
    if "加計呂" in label:
        return KAKEROMA
    if "瀬戸内" in label:
        return SETOUCHI
    return ""


@dataclass(frozen=True)
class Shift:
    person: str
    name: str
    day: date
    marker: str
    day_kind: str
    night_kind: str
    source: str
    day_station: str = ""

    @property
    def cycle_start(self):
        return "●" in self.marker

    def scheduled(self):
        following = self.day + timedelta(days=1)
        if self.day_kind in SCHEDULED:
            if self.day_kind == KAKEROMA:
                yield at(self.day, 7, 30), at(self.day, 17)
            else:
                yield at(self.day, 8, 30), at(self.day, 17, 15)
        if self.night_kind == KAKEROMA:
            yield at(self.day, 17), at(following, 7, 30)
        elif self.night_kind == SETOUCHI:
            yield at(self.day, 17, 15), at(following, 8, 30)


def at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), JST)


def make_shift(name, day, raw, source="", day_station=""):
    marker = shift_marker(raw)
    if raw is UNAVAILABLE:
        marker = "数式の値を取得できません"
    elif raw is not None and not isinstance(raw, str):
        marker = "数値の勤務記号"
    pieces = marker.split("/")
    if len(pieces) == 2 and all(pieces):
        daytime = ANNUAL_LEAVE if pieces[0] == "昼年1.0" else SHIFT_CODES.get(pieces[0], UNKNOWN)
        nighttime = SHIFT_CODES.get(pieces[1], UNKNOWN)
        if nighttime == DAY_SHIFT:
            nighttime = UNKNOWN
    elif marker == "昼年1.0":
        daytime, nighttime = ANNUAL_LEAVE, UNKNOWN
    else:
        daytime = SHIFT_CODES.get(marker, UNKNOWN)
        nighttime = OFF if daytime == DAY_SHIFT else daytime
    return Shift(compact(name), name, day, marker, daytime, nighttime, source, day_station)


@dataclass
class Roster:
    shifts: dict
    months: tuple
    source_hash: str

    @property
    def people(self):
        return {person for person, _ in self.shifts}


def _month_days(book, sheet, row, month_number):
    first = book.day(row.get("E"))
    if first is None or first.month != month_number or first.day != 1:
        raise WorkbookError(f"「{sheet}」の1日の日付を読み取れません。Excelで再計算して保存してください。")
    count = calendar.monthrange(first.year, first.month)[1]
    dates = {column: first.replace(day=number) for number, column in enumerate(DAY_COLUMNS[:count], 1)}
    if any(book.day(row.get(column)) != day for column, day in dates.items()):
        raise WorkbookError(f"「{sheet}」の日付が連続していません。4行目・21行目を確認してください。")
    return dates


def read_roster(path):
    shifts, months = {}, set()
    with Workbook(path) as book:
        for sheet in book.sheets:
            month = re.fullmatch(r"(1[0-2]|[1-9])月", compact(sheet))
            if not month:
                continue
            rows = dict(book.rows(sheet, {"B", *DAY_COLUMNS}, last_row=36))
            day_station = station_name(rows.get(1, {}).get("Q"))
            primary = _month_days(book, sheet, rows.get(4, {}), int(month[1]))
            if 21 in rows:
                secondary = _month_days(book, sheet, rows[21], int(month[1]))
                if primary != secondary:
                    raise WorkbookError(f"「{sheet}」の上段と下段の年月が一致しません。")
            for number in (*range(6, 21), *range(23, 37)):
                row = rows.get(number, {})
                name = text_value(row.get("B"))
                if not name or compact(name) in ("氏名", "合計", "小計"):
                    if any(row.get(column) not in (None, "") for column in primary):
                        raise WorkbookError(f"「{sheet}」のB{number}に職員名がありません。")
                    continue
                for column, day in primary.items():
                    source = f"{sheet}!{column}{number}"
                    shift = make_shift(name, day, row.get(column), source, day_station)
                    key = (shift.person, day)
                    if key in shifts:
                        raise WorkbookError(f"「{sheet}」に同じ氏名が複数あります。B{number}と名簿を確認してください。")
                    shifts[key] = shift
                months.add(next(iter(primary.values())).isoformat()[:7])
        if not shifts:
            raise WorkbookError("勤務実績の月別シートが見つかりません。勤務実績Excelを選んでください。")
        return Roster(shifts, tuple(sorted(months)), book.sha256)
