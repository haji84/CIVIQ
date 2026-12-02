import unittest

from civiq.duty_log import normalize_entry


class DutyLogTest(unittest.TestCase):
    def setUp(self):
        self.sample = {
            "event_id": "E1",
            "duty_date": "2026-10-04",
            "category": "dispatch",
            "starts_at": "2026-10-04T23:45+09:00",
            "ends_at": "2026-10-05T00:15+09:00",
            "participant_ids": ["P1", "P2"],
            "dispatch_type": "synthetic",
        }

    def test_midnight_and_multiple_participants(self):
        result = normalize_entry(self.sample)
        self.assertEqual(result, {**self.sample, "duration_minutes": 30})

    def test_requires_jst(self):
        for timestamp in ("2026-10-04T23:45", "2026-10-04T23:45+00:00"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                normalize_entry({**self.sample, "starts_at": timestamp})

    def test_rejects_duplicate_participants(self):
        with self.assertRaises(ValueError):
            normalize_entry({**self.sample, "participant_ids": ["P1", "P1"]})

    def test_rejects_nonpositive_duration(self):
        with self.assertRaises(ValueError):
            normalize_entry({**self.sample, "ends_at": "2026-10-04T23:40+09:00"})
