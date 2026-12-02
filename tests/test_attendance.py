import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from civiq.attendance import Inputs, calculate_month, load_inputs
from civiq.attendance_events import CASES, CREWS, FIRE, Dispatch, Event, read_duty_log
from civiq.attendance_report import save_review, write_tables
from civiq.attendance_roster import (
    AFTER_DUTY, ANNUAL_LEAVE, DAY_SHIFT, HOLIDAY, KAKEROMA, OFF, SETOUCHI, UNKNOWN,
    Roster, at, make_shift,
)
from civiq.workbook import Workbook, WorkbookError

FIRST = date(2026, 10, 1)
NEXT = FIRST + timedelta(days=1)
THIRD = NEXT + timedelta(days=1)
PERSON = "合成 試験員"


def table_from_cells(name, width, records):
    def cells(record):
        return tuple(record.get(index, "") for index in range(1, width + 1))

    return name, cells(records[0]), [cells(row) for row in records[1:]], (15,) * width


def synthetic_inputs(folder, conflict=False):
    roster_path, dispatch_path = folder / "synthetic-roster.xlsx", folder / "synthetic-dispatch.xlsm"
    roster_days = {i + 4: FIRST.replace(day=i).isoformat() for i in range(1, 32)}
    write_tables(roster_path, [table_from_cells(
        "10月", 35, [{}, {}, {}, roster_days, {}, {2: PERSON, 5: "○", 6: "加", 7: ""}],
    )])
    key_header = {1: "覚知年月", 2: "署所コード", 3: "出場番号"}
    write_tables(dispatch_path, [
        table_from_cells(CASES, 52, [
            {**key_header, 6: "覚知年月日", 16: "出場時間", 19: "帰署時間", 49: "出動車両"},
            {1: 202610, 2: "A", 3: 1, 6: FIRST.isoformat(), 15: "20:25",
             16: "20:30", 19: "22:31", 49: "瀬戸内救1"},
            {1: 202610, 2: "B", 3: 1, 6: FIRST.isoformat(), 15: "23:20",
             16: "23:30", 19: "4:30", 49: "合成別署救"},
            {1: 202610, 2: "A", 3: 2, 6: THIRD.isoformat(), 15: "7:10",
             16: "7:15", 19: "8:00", 49: "加計呂麻救1"},
        ] + ([
            {1: 202610, 2: "A", 3: 1, 6: "2026-11-01", 15: "23:25",
             16: "23:30", 19: "00:31", 49: "瀬戸内救1"},
        ] if conflict else [])),
        table_from_cells(CREWS, 5, [
            {**key_header, 5: "隊員コード"},
            {1: 202610, 2: "A", 3: 1, 5: "合成試験員"},
            {1: 202610, 2: "B", 3: 1, 5: "対象外試験員"},
            {1: 202610, 2: "A", 3: 2, 5: "合成　試験員"},
        ]),
        table_from_cells(FIRE, 19, [
            {1: "覚知年月日", 2: "出動種別", 3: "署所", 5: "分隊長名", 16: "出動時間", 19: "帰署時間"},
            {1: FIRST.isoformat(), 2: "消防", 3: SETOUCHI, 5: PERSON,
             15: "21:58", 16: "22:00", 19: "22:31"},
            {1: FIRST.isoformat(), 2: "消防", 3: SETOUCHI, 5: "未照合試験員",
             15: "23:00", 16: "23:03", 19: "23:20"},
        ]),
    ])
    return roster_path, dispatch_path


def memory_inputs(shifts, events):
    months = tuple(sorted({shift.day.isoformat()[:7] for shift in shifts}))
    roster = Roster({(shift.person, shift.day): shift for shift in shifts}, months, "synthetic")
    return Inputs(roster, Dispatch(events, [], {event.start.date() for event in events}, "synthetic"), [], ())


class AttendanceTest(unittest.TestCase):
    def test_shift_codes_and_overnight_cutoffs(self):
        for marker, day, night in (
            ("●", SETOUCHI, SETOUCHI), ("◯", SETOUCHI, SETOUCHI), ("〇", SETOUCHI, SETOUCHI),
            ("△/○", OFF, SETOUCHI), ("○／△", SETOUCHI, OFF), ("加/△", KAKEROMA, OFF),
            ("◻︎", DAY_SHIFT, OFF), ("日", DAY_SHIFT, OFF), ("休", HOLIDAY, HOLIDAY),
            (None, AFTER_DUTY, AFTER_DUTY), ("昼年1.0", ANNUAL_LEAVE, UNKNOWN),
        ):
            with self.subTest(marker=marker):
                shift = make_shift(PERSON, FIRST, marker)
                self.assertEqual((shift.day_kind, shift.night_kind), (day, night))
        shift = make_shift(PERSON, FIRST, "加")
        self.assertEqual(list(shift.scheduled()), [
            (at(FIRST, 7, 30), at(FIRST, 17)), (at(FIRST, 17), at(NEXT, 7, 30)),
        ])
        self.assertTrue(make_shift(PERSON, FIRST, "●").cycle_start)

    def test_monthly_rounding_is_only_done_after_sum(self):
        shifts, events = [], []
        for offset, minutes in enumerate((89, 61, 60)):
            day = FIRST + timedelta(days=offset)
            start = at(day, 8, 30)
            shifts.append(make_shift(PERSON, day, "△"))
            events.append(Event(start, start + timedelta(minutes=minutes), (PERSON,), "overtime", "", f"合成{offset}", day))
        result = calculate_month(memory_inputs(shifts, events), "2026-10")
        self.assertEqual((result.people[0].overtime, result.people[0].rounded_hours), (210, 4))

    def test_shift_change_leaves_night_off_and_requires_review(self):
        shift = make_shift(PERSON, FIRST, "○/△")
        event = Event(at(FIRST, 22), at(NEXT, 1), (PERSON,), "救急", SETOUCHI, "合成1")
        result = calculate_month(memory_inputs([shift], [event]), "2026-10")
        self.assertEqual(result.people[0].overtime, 0)
        self.assertEqual(result.people[0].night_tours, 0)
        self.assertTrue(any("夜勤の割当" in item.message for item in result.review))

    def test_month_crossing_and_kakeroma_after_cutoff(self):
        earlier = FIRST - timedelta(days=1)
        shifts = [make_shift(PERSON, earlier, "加"), make_shift(PERSON, FIRST, None)]
        events = [
            Event(at(earlier, 22), at(FIRST, 0, 1), (PERSON,), "救急", KAKEROMA, "合成1"),
            Event(at(FIRST, 7, 15), at(FIRST, 8), (PERSON,), "救急", KAKEROMA, "合成2"),
            Event(at(FIRST, 7, 45), at(FIRST, 8, 5), (PERSON,), "救急", KAKEROMA, "合成3"),
        ]
        inputs = memory_inputs(shifts, events)
        prior = calculate_month(inputs, "2026-09")
        present = calculate_month(inputs, "2026-10")
        self.assertEqual((prior.days[0].threshold_minutes, prior.days[0].kakeroma_tail), (1, 35))
        self.assertEqual((prior.people[0].overtime, present.people[0].overtime), (36, 0))
        self.assertTrue(any("月をまたぐ" in item.message for item in prior.review))

    def test_two_excel_inputs_and_one_review_workbook(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            roster, dispatch = synthetic_inputs(folder)
            inputs = load_inputs(roster, dispatch)
            result = calculate_month(inputs, inputs.suggested_month)
            person, = result.people
            self.assertEqual((person.overtime, person.rounded_hours, person.deep_night, person.night_allowance),
                             (31, 1, 31, 30))
            self.assertEqual(len(result.days), 2)
            self.assertTrue(any("同じ氏名" in item.message for item in result.review))
            saved = save_review(result, folder / "synthetic-review.xlsx", (roster, dispatch))
            with Workbook(saved) as workbook:
                self.assertEqual(list(workbook.sheets), ["月次集計", "当務内訳", "要確認", "入力と算出条件"])
                self.assertEqual(dict(workbook.rows("月次集計"))[2]["B"], 31)
            with ZipFile(saved) as package:
                self.assertFalse(any(b"<f>" in package.read(part) for part in package.namelist() if "worksheets/" in part))
            original = roster.read_bytes()
            with self.assertRaises(WorkbookError):
                save_review(result, roster, (roster, dispatch))
            self.assertEqual(roster.read_bytes(), original)
            second = save_review(result, saved, (roster, dispatch))
            self.assertEqual(second.name, "synthetic-review_2.xlsx")
            self.assertTrue(saved.is_file())

    def test_existing_json_entry_accepts_jst_and_keeps_source_fingerprint(self):
        payload = dict(
            event_id="E1", duty_date="2026-10-01", category="dispatch",
            starts_at="2026-10-01T23:45+09:00", ends_at="2026-10-02T00:15+09:00",
            participant_ids=["S1", "S2"],
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-log.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            events, digest = read_duty_log(path)
            self.assertEqual(events[0].end - events[0].start, timedelta(minutes=30))
            self.assertEqual(events[0].duty_date, FIRST)
            self.assertEqual(len(digest), 64)
            path.write_text(json.dumps({"employee_names": {"S1": PERSON}, "entries": [payload]}), encoding="utf-8")
            mapped, _ = read_duty_log(path)
            self.assertEqual(mapped[0].people, (PERSON, "S2"))
            path.write_text(json.dumps([payload, payload]), encoding="utf-8")
            with self.assertRaises(WorkbookError):
                read_duty_log(path)

    def test_conflicting_case_and_erroneous_crew_are_surfaced(self):
        with tempfile.TemporaryDirectory() as directory:
            roster, dispatch = synthetic_inputs(Path(directory), conflict=True)
            with ZipFile(dispatch) as archive:
                files = {name: archive.read(name) for name in archive.namelist()}
            xpath = "xl/worksheets/sheet3.xml"
            sheet = ET.fromstring(files[xpath])
            cell = sheet.find(".//{*}c[@r='F2']")
            cell.clear()
            cell.attrib.update(r="F2", t="e")
            namespace = cell.tag.split("}")[0] + "}"
            ET.SubElement(cell, namespace + "v").text = "#REF!"
            files[xpath] = ET.tostring(sheet)
            with ZipFile(dispatch, "w") as archive:
                for path, xml in files.items():
                    archive.writestr(path, xml)
            inputs = load_inputs(roster, dispatch)
            result = calculate_month(inputs, "2026-10")
            self.assertEqual(result.people[0].overtime, 30)
            self.assertTrue(any("集計を保留" in item.message for item in result.review))
            self.assertTrue(any(item.day == date(2026, 11, 1) and "集計を保留" in item.message
                                for item in inputs.dispatch.review))
            self.assertTrue(any(item.source == FIRE + "!F2" and "数式エラー" in item.message for item in result.review))
