import unittest
from datetime import date

from civiq.attendance_roster import KAKEROMA, SETOUCHI, at
from civiq.journal_clock import activity_times, duty_window


class JournalClockTest(unittest.TestCase):
    def test_windows_have_station_specific_boundaries(self):
        day = date(2026, 10, 1)
        following = date(2026, 10, 2)
        self.assertEqual(duty_window(day, SETOUCHI), (at(day, 8, 30), at(following, 8, 30)))
        self.assertEqual(duty_window(day, KAKEROMA), (at(day, 7, 30), at(following, 7, 30)))
        with self.assertRaises(ValueError):
            duty_window(day, "合成不明署所")

    def test_after_midnight_and_after_shift_activity(self):
        day = date(2026, 10, 1)
        following = date(2026, 10, 2)
        self.assertEqual(activity_times(day, SETOUCHI, "23:50", "0:15"), (at(day, 23, 50), at(following, 0, 15)))
        self.assertEqual(activity_times(day, KAKEROMA, "7:15", "8:00"), (at(following, 7, 15), at(following, 8)))
        self.assertEqual(
            activity_times(day, KAKEROMA, "7:45", "8:05", next_day=True),
            (at(following, 7, 45), at(following, 8, 5)),
        )

    def test_rejects_bad_clock_and_implausible_next_day(self):
        day = date(2026, 10, 1)
        for begin, end, next_day in (("24:00", "1:00", False), ("8:00", "8:00", False), ("22:00", "1:00", True)):
            with self.subTest(begin=begin, end=end), self.assertRaises(ValueError):
                activity_times(day, KAKEROMA, begin, end, next_day=next_day)
