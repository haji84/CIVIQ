import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from xml.dom import minidom

from civiq.attendance import Inputs, calculate_month, load_inputs
from civiq.attendance_events import Dispatch, Event, Review, read_dispatch
from civiq.attendance_roster import KAKEROMA, SETOUCHI, Roster, at, make_shift
from civiq.journal import build_journal, new_activity
from civiq.journal_report import save_journal_workbook
from civiq.journal_store import JournalStore
from civiq.journal_template import _drop_calculation_chain, _fill_sheet
from civiq.workbook import Workbook, WorkbookError
from test_attendance import synthetic_inputs

DAY = date(2026, 10, 1)
FOLLOWING = DAY + timedelta(days=1)


def roster_for(*shifts):
    return Roster({(s.person, s.day): s for s in shifts}, ("2026-10",), "synthetic")


class JournalTest(unittest.TestCase):
    def test_roster_only_prefills_by_date_station_and_shift(self):
        roster = roster_for(
            make_shift("合成昼", DAY, "○/△"),
            make_shift("合成夜", DAY, "△/○"),
            make_shift("合成分駐", DAY, "加"),
            make_shift("合成日勤", DAY, "□", day_station=SETOUCHI),
            make_shift("合成未確認", DAY, "日"),
            make_shift("合成翌日", FOLLOWING, "○"),
        )
        front = build_journal(DAY, SETOUCHI, roster)
        self.assertEqual(front.day_staff, ("合成昼", "合成日勤"))
        self.assertEqual(front.night_staff, ("合成夜",))
        self.assertFalse(front.activities)
        self.assertTrue(any("合成未確認" in warning for warning in front.warnings))
        self.assertEqual(build_journal(DAY, KAKEROMA, roster).night_staff, ("合成分駐",))
        self.assertEqual(build_journal(FOLLOWING, SETOUCHI, roster).day_staff, ("合成翌日",))

    def test_dispatch_rollover_uses_previous_kakeroma_duty(self):
        roster = roster_for(
            make_shift("合成分駐", DAY, "加"),
            make_shift("合成分駐", FOLLOWING, None),
            make_shift("合成分署", DAY, "○"),
        )
        calls = Dispatch([
            Event(at(FOLLOWING, 7, 45), at(FOLLOWING, 8, 5), ("合成分駐",), "救急", KAKEROMA, "合成!2行"),
            Event(at(DAY, 22), at(DAY, 23), ("合成分署",), "消防", SETOUCHI, "合成!3行"),
        ], [], {DAY, FOLLOWING}, "synthetic")
        self.assertEqual([a.category for a in build_journal(DAY, KAKEROMA, roster, calls).activities], ["救急"])
        self.assertFalse(build_journal(FOLLOWING, KAKEROMA, roster, calls).activities)
        self.assertEqual([a.category for a in build_journal(DAY, SETOUCHI, roster, calls).activities], ["消防"])

    def test_new_manual_activity_can_cross_midnight_and_needs_staff(self):
        entry = new_activity(DAY, SETOUCHI, "救急", "23:55", "1:05", ("合成甲", "合成乙"), "合成")
        self.assertEqual((entry.start, entry.end), (at(DAY, 23, 55), at(FOLLOWING, 1, 5)))
        self.assertEqual(entry.people, ("合成甲", "合成乙"))
        with self.assertRaises(WorkbookError):
            new_activity(DAY, SETOUCHI, "点検", "8:30", "9:00", (), "")

    def test_missing_dispatch_times_and_unassigned_morning_are_visible(self):
        roster = roster_for(make_shift("合成分駐", DAY, "加"))
        dispatch = Dispatch([
            Event(at(FOLLOWING, 7, 45), at(FOLLOWING, 8), ("合成分駐",), "救急", KAKEROMA, "事案台帳!3行"),
        ], [Review(DAY, "事案台帳!9行", "帰署時刻が空欄", station=KAKEROMA)], {DAY, FOLLOWING}, "synthetic")
        result = build_journal(DAY, KAKEROMA, roster, dispatch)
        self.assertFalse(result.activities)
        self.assertTrue(any("事案台帳!9行" in warning for warning in result.warnings))
        self.assertTrue(any("翌7:30" in warning for warning in result.warnings))

    def test_support_from_different_station_is_flagged_and_only_shown_once(self):
        roster = roster_for(make_shift("合成甲", DAY, "○"), make_shift("合成乙", DAY, "加"))
        dispatch = Dispatch([
            Event(at(DAY, 15), at(DAY, 16), ("合成甲", "合成乙"), "救急", SETOUCHI, "事案台帳!2行"),
        ], [], {DAY}, "synthetic")
        front = build_journal(DAY, SETOUCHI, roster, dispatch)
        self.assertEqual(len(front.activities), 1)
        self.assertFalse(build_journal(DAY, KAKEROMA, roster, dispatch).activities)
        self.assertTrue(any("応援" in warning for warning in front.warnings))

    def test_imported_dispatch_from_saved_journal_keeps_person_specific_duty(self):
        roster = roster_for(
            make_shift("合成分署", DAY, "○"),
            make_shift("合成分駐", DAY, "加"),
            make_shift("合成分駐", FOLLOWING, "加"),
        )
        event = Event(at(FOLLOWING, 7, 45), at(FOLLOWING, 8, 15), ("合成分署", "合成分駐"),
                      "救急", SETOUCHI, "事案台帳!2行")
        dispatch = Dispatch([event], [], {FOLLOWING}, "synthetic")
        journal = build_journal(DAY, SETOUCHI, roster, dispatch)
        with tempfile.TemporaryDirectory() as directory:
            store = JournalStore(directory)
            store.save(journal)
            records, _ = store.monthly_events(include_imported=True)
            inputs = Inputs(roster, Dispatch([], [], set(), ""), records, ())
            self.assertEqual(inputs.suggested_month, "2026-10")
            self.assertEqual(calculate_month(inputs, "2026-10").people, calculate_month(
                Inputs(roster, dispatch, [], ()), "2026-10",
            ).people)

    def test_revisions_survive_reopen_and_stale_edits_are_rejected(self):
        roster = roster_for(make_shift("合成員", DAY, "○"))
        draft = build_journal(DAY, SETOUCHI, roster)
        with tempfile.TemporaryDirectory() as directory:
            store = JournalStore(directory)
            first = store.save(replace(draft, notes="合成初稿"))
            second = store.save(replace(first, notes="合成訂正"))
            self.assertEqual(second.revision, 2)
            self.assertEqual(JournalStore(directory).load(DAY, SETOUCHI).notes, "合成訂正")
            self.assertEqual(store.load(DAY, SETOUCHI, revision=1).notes, "合成初稿")
            self.assertEqual(store.save(second).revision, 2)
            self.assertIsNone(store.load(FOLLOWING, SETOUCHI))
            self.assertIsNone(store.load(DAY, KAKEROMA))
            with self.assertRaises(WorkbookError):
                store.save(replace(first, notes="合成競合"))

    def test_saved_manual_activity_reaches_monthly_review_without_reimport(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            roster_path, dispatch_path = synthetic_inputs(base)
            inputs = load_inputs(roster_path, dispatch_path)
            draft = build_journal(DAY, SETOUCHI, inputs.roster, inputs.dispatch)
            entry = new_activity(DAY, SETOUCHI, "救急", "22:31", "23:01", draft.day_staff)
            JournalStore(base).save(replace(draft, activities=draft.activities + (entry,)))
            merged = load_inputs(roster_path, dispatch_path, journal_folder=base)
            self.assertEqual(len(merged.log_events), 1)
            self.assertEqual(calculate_month(merged, "2026-10").people[0].overtime, 61)
            logs_only = load_inputs(roster_path, journal_folder=base)
            self.assertEqual(len(logs_only.log_events), len(draft.activities) + 1)
            self.assertEqual(calculate_month(logs_only, "2026-10").people[0].overtime, 31)

    def test_journal_excel_includes_crew_times_and_notes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            roster_path, calls = synthetic_inputs(base)
            inputs = load_inputs(roster_path, calls)
            draft = build_journal(DAY, SETOUCHI, inputs.roster, inputs.dispatch)
            self.assertEqual(draft.activities[0].vehicle, "瀬戸内救1")
            saved = JournalStore(base).save(replace(draft, notes="合成の点検内容\n合成の引継ぎ事項"))
            filename = save_journal_workbook(saved, base, (roster_path, calls))
            with Workbook(filename) as workbook:
                details = dict(workbook.rows("勤務日誌"))
                activities = dict(workbook.rows("業務記録"))
                self.assertIn("2026年10月01日", details[2]["B"])
                self.assertEqual(details[5]["B"], "合成 試験員")
                self.assertEqual(details[6]["B"], "合成 試験員")
                self.assertEqual(activities[2]["A"], "救急")
                self.assertEqual(activities[2]["B"], "10/01 20:30")
                self.assertEqual(activities[2]["C"], "10/01 22:31")
                self.assertEqual(activities[2]["D"], "瀬戸内救1")
                self.assertEqual(activities[2]["E"], "合成試験員")
                self.assertEqual(details[9]["B"], "合成の点検内容")
                self.assertEqual(details[10]["B"], "合成の引継ぎ事項")

    def test_store_rejects_git_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / ".git").mkdir()
            with self.assertRaises(WorkbookError):
                JournalStore(folder)

    def test_original_layout_writes_numbers_and_replaces_formula_with_plain_text(self):
        xml = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
               '<sheetData><row r="5"><c r="K5" s="2"><f>1+1</f><v>2</v></c>'
               '<c r="S5" s="3"/></row></sheetData></worksheet>')
        filled = _fill_sheet(minidom.parseString(xml), {"K5": "=合成テスト", "S5": 3})
        parsed = minidom.parseString(filled)
        cells = {cell.getAttribute("r"): cell for cell in parsed.getElementsByTagName("c")}
        self.assertFalse(parsed.getElementsByTagName("f"))
        self.assertEqual(cells["K5"].getElementsByTagName("t")[0].firstChild.data, "=合成テスト")
        self.assertEqual(cells["S5"].getElementsByTagName("v")[0].firstChild.data, "3")
        self.assertEqual(cells["S5"].getAttribute("s"), "3")

    def test_removing_legacy_formula_also_removes_calculation_chain_references(self):
        parts = {
            "xl/calcChain.xml": b"cached formula",
            "xl/_rels/workbook.xml.rels": (
                b'<Relationships xmlns="urn:synthetic"><Relationship Type="urn:demo/calcChain"/>'
                b'<Relationship Type="urn:demo/worksheet"/></Relationships>'
            ),
            "[Content_Types].xml": b'<Types xmlns="urn:synthetic"><Override PartName="/xl/calcChain.xml"/></Types>',
        }
        _drop_calculation_chain(parts)
        self.assertNotIn("xl/calcChain.xml", parts)
        self.assertNotIn(b"calcChain", parts["xl/_rels/workbook.xml.rels"])
        self.assertIn(b"worksheet", parts["xl/_rels/workbook.xml.rels"])
        self.assertNotIn(b"calcChain", parts["[Content_Types].xml"])
