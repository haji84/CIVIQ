import unittest
from datetime import datetime, timedelta

from civiq.attendance_time import merge_intervals, night_overtime_minutes, overlap_minutes, round_monthly_hours

class AttendanceTimeTest(unittest.TestCase):
    def test_overlapping_and_adjacent(self):
        start = datetime.fromisoformat("2026-10-01T23:50+09:00")
        middle = start + timedelta(minutes=10)
        end = start + timedelta(minutes=20)
        intervals = [(middle, end), (start, middle), (start, end)]
        self.assertEqual(merge_intervals(intervals), [(start, end)])
        self.assertEqual(overlap_minutes(intervals, middle, end), 10)

    def test_night_threshold(self):
        self.assertEqual([night_overtime_minutes(n) for n in (119, 120, 121)], [0, 0, 1])

    def test_monthly_rounding(self):
        self.assertEqual([round_monthly_hours(n) for n in (1, 29, 30, 89, 90, 210)], [0, 0, 1, 1, 2, 4])