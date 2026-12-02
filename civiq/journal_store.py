"""Keep dated journal revisions in the user's selected local folder."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

from .attendance_events import Event
from .duty_log import normalize_entry
from .journal import Activity, Journal, activity_record, names
from .journal_clock import duty_window
from .workbook import WorkbookError, private_path

DATABASE_NAME = "CIVIQ-duty-journal.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_revisions (
    duty_date TEXT NOT NULL,
    station TEXT NOT NULL,
    revision INTEGER NOT NULL,
    saved_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (duty_date, station, revision)
)
"""


def _payload(journal):
    duty_window(journal.day, journal.station)
    records = [activity_record(journal.day, activity) for activity in journal.activities]
    ids = set()
    for record in records:
        normalize_entry(record)
        if record["event_id"] in ids:
            raise WorkbookError("日誌内に同じ業務記録が複数あります。")
        ids.add(record["event_id"])
    return json.dumps({
        "day_staff": list(journal.day_staff), "night_staff": list(journal.night_staff),
        "notes": journal.notes, "warnings": list(journal.warnings), "activities": records,
        "roster_hash": journal.roster_hash, "dispatch_hash": journal.dispatch_hash,
    }, ensure_ascii=False, sort_keys=True)


def _journal(day, station, revision, payload):
    try:
        data = json.loads(payload)
        activities = []
        for raw in data["activities"]:
            entry = normalize_entry(raw)
            if entry["duty_date"] != day.isoformat():
                raise ValueError("Duty date mismatch")
            activities.append(Activity(
                entry["event_id"], entry["category"], datetime.fromisoformat(entry["starts_at"]),
                datetime.fromisoformat(entry["ends_at"]), tuple(entry["participant_ids"]),
                raw["detail"], raw["source"], raw.get("source_station", ""), raw.get("vehicle", ""),
            ))
        return Journal(
            day, station, names(data["day_staff"]), names(data["night_staff"]),
            tuple(activities), data["notes"], tuple(data["warnings"]), revision,
            data["roster_hash"], data["dispatch_hash"],
        )
    except (TypeError, ValueError, KeyError) as exc:
        raise WorkbookError("保存済み日誌を読み取れません。保存先を確認してください。") from exc


class JournalStore:
    def __init__(self, folder):
        self.folder = private_path(folder)
        if not self.folder.is_dir():
            raise WorkbookError("日誌を保存するローカルフォルダを選んでください。")
        self.path = private_path(self.folder / DATABASE_NAME)
        if self.path.parent != self.folder:
            raise WorkbookError("日誌の保存先にリンクされたファイルがあります。別のフォルダを選んでください。")

    def _read(self):
        uri = self.path.as_uri() + "?mode=ro"
        return closing(sqlite3.connect(uri, uri=True, timeout=4))

    def load(self, day, station, revision=None):
        if not self.path.is_file():
            return None
        try:
            with self._read() as connection:
                key = (day.isoformat(), station)
                if revision is None:
                    row = connection.execute(
                        "SELECT revision, payload FROM journal_revisions WHERE duty_date=? AND station=? "
                        "ORDER BY revision DESC LIMIT 1", key,
                    ).fetchone()
                else:
                    row = connection.execute(
                        "SELECT revision, payload FROM journal_revisions WHERE duty_date=? AND station=? AND revision=?",
                        (*key, revision),
                    ).fetchone()
            return _journal(day, station, *row) if row else None
        except sqlite3.Error as exc:
            raise WorkbookError("保存済みの日誌を開けません。フォルダと権限を確認してください。") from exc

    def history(self, day, station):
        if not self.path.is_file():
            return ()
        try:
            with self._read() as connection:
                return tuple(connection.execute(
                    "SELECT revision, saved_at FROM journal_revisions WHERE duty_date=? AND station=? "
                    "ORDER BY revision DESC", (day.isoformat(), station),
                ))
        except sqlite3.Error as exc:
            raise WorkbookError("訂正履歴を読み取れません。") from exc

    def save(self, journal):
        try:
            payload = _payload(journal)
            with closing(sqlite3.connect(self.path, timeout=4)) as connection, connection:
                connection.execute(SCHEMA)
                connection.execute("BEGIN IMMEDIATE")
                key = (journal.day.isoformat(), journal.station)
                previous = connection.execute(
                    "SELECT revision, payload FROM journal_revisions WHERE duty_date=? AND station=? "
                    "ORDER BY revision DESC LIMIT 1", key,
                ).fetchone()
                revision = previous[0] if previous else 0
                if revision != journal.revision:
                    raise WorkbookError("同じ日誌に新しい保存がありました。一度開き直して確認してください。")
                if previous and previous[1] == payload:
                    return journal
                revision += 1
                connection.execute(
                    "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?)",
                    (*key, revision, datetime.now(timezone.utc).isoformat(timespec="seconds"), payload),
                )
            return replace(journal, revision=revision)
        except WorkbookError:
            raise
        except (sqlite3.Error, ValueError) as exc:
            raise WorkbookError("日誌を保存できません。入力と保存先を確認してください。") from exc

    def monthly_events(self, *, include_imported=False):
        """Return activities from the latest revision of each journal."""
        if not self.path.is_file():
            return [], ""
        try:
            with self._read() as connection:
                records = connection.execute(
                    "SELECT r.duty_date, r.station, r.revision, r.payload FROM journal_revisions r "
                    "JOIN (SELECT duty_date, station, MAX(revision) revision FROM journal_revisions "
                    "GROUP BY duty_date, station) current USING (duty_date, station, revision) "
                    "ORDER BY r.duty_date, r.station"
                ).fetchall()
        except sqlite3.Error as exc:
            raise WorkbookError("保存済みの日誌を月次集計に読み込めません。") from exc
        fingerprint = sha256()
        events = []
        for raw_day, station, revision, payload in records:
            day = date.fromisoformat(raw_day)
            journal = _journal(day, station, revision, payload)
            fingerprint.update(json.dumps((raw_day, station, revision, payload), ensure_ascii=False).encode("utf-8"))
            for i, item in enumerate(journal.activities, 1):
                if include_imported or not item.source:
                    source = f"勤務日誌 {day}・第{revision}版 {i}件目"
                    if item.source:
                        source += f"（{item.source}）"
                    events.append(Event(
                        item.start, item.end, item.people, item.category,
                        item.source_station if item.source else station, source, None if item.source else day,
                        vehicle=item.vehicle,
                    ))
        return events, fingerprint.hexdigest()
