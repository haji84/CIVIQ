"""Write a two-part workbook for checking a draft daily journal."""

from pathlib import Path

from .attendance_report import save_new_excel, save_workbook
from .journal import WEEKDAYS
from .journal_clock import duty_window
from .journal_template import template_parts, write_template


def person_text(people):
    return "、".join(people)


def activity_rows(journal):
    return [
        (item.category, f"{item.start:%m/%d %H:%M}", f"{item.end:%m/%d %H:%M}",
         item.vehicle, person_text(item.people), item.detail, item.source or "日誌で入力")
        for item in journal.activities
    ]


def save_journal_workbook(journal, folder, input_paths=(), template=None):
    begin, end = duty_window(journal.day, journal.station)
    weekday = WEEKDAYS[journal.day.weekday()]
    short_name = "瀬戸内" if journal.station.startswith("瀬戸内") else "加計呂麻"
    base = f"勤務日誌_{journal.day}_{short_name}_第{journal.revision}版"
    if template:
        parts = template_parts(template, journal)
        if parts is not None:
            return save_new_excel(Path(folder) / f"{base}_既存様式_下書き.xlsx", (*input_paths, template),
                                  lambda handle: write_template(handle, parts))
    name = f"{base}_下書き.xlsx"
    overview = [
        ("勤務日", f"{journal.day:%Y年%m月%d日}（{weekday}）"),
        ("署所", journal.station),
        ("当務時間", f"{begin:%m/%d %H:%M} ～ {end:%m/%d %H:%M}"),
        ("日勤の勤務者", person_text(journal.day_staff)),
        ("夜勤の勤務者", person_text(journal.night_staff)),
        ("日勤人数", len(journal.day_staff)),
        ("夜勤人数", len(journal.night_staff)),
        *[("引継ぎ・補足", line) for line in journal.notes.splitlines()],
        ("版", journal.revision),
        ("用途", "勤務日誌の下書き。現行の提出様式と担当割当は提出前に確認してください。"),
        *[("要確認", warning) for warning in journal.warnings],
        *[(label, digest) for label, digest in (
            ("勤務表 SHA-256", journal.roster_hash), ("出動Excel SHA-256", journal.dispatch_hash),
        ) if digest],
    ]
    tables = (
        ("勤務日誌", ("項目", "記録"), overview, (25, 92)),
        ("業務記録", ("業務区分", "開始（JST）", "終了（JST）", "車両", "従事者", "活動内容", "入力元"),
         activity_rows(journal), (15, 18, 18, 18, 34, 44, 25)),
    )
    return save_workbook(Path(folder) / name, input_paths, tables)
