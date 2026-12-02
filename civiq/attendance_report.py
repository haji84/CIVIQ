"""Save one review workbook with searchable evidence and no executable cells."""

import os
import tempfile
import re
from itertools import count
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from .attendance import RULE_LABEL
from .workbook import WorkbookError, private_path

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
SUMMARY_HEADERS = ("職員", "時間外候補（分）", "月丸め後（時間）", "夜間手当候補（分）", "深夜活動（分）", "深夜勤務回数")
DAILY_HEADERS = (
    "勤務日", "職員", "勤務記号", "時間外候補（分）", "20:30～5:00（分）",
    "120分超（分）", "加計呂麻の翌7:30以降（分）", "夜間手当候補（分）", "深夜活動（分）",
    "出動・業務区間（JST）", "勤務実績のセル", "出動・日誌の参照",
)
REVIEW_HEADERS = ("勤務日・出動日", "職員", "確認する内容", "原本・日誌の参照")


def summary_rows(month):
    return [
        (p.name, p.overtime, p.rounded_hours, p.night_allowance, p.deep_night, p.night_tours)
        for p in month.people
    ]


def daily_rows(month):
    return [
        (
            d.shift.day.isoformat(), d.shift.name, d.shift.marker or "明け", d.overtime, d.night_band,
            d.threshold_minutes, d.kakeroma_tail, d.night_allowance, d.deep_night,
            "／".join(f"{a:%m/%d %H:%M}～{b:%m/%d %H:%M}" for a, b in d.intervals),
            d.shift.source, "、".join(d.sources),
        )
        for d in month.days
    ]


def review_rows(month):
    return [
        (r.day.isoformat() if r.day else "", r.person, r.message, r.source) for r in month.review
    ]


def _conditions(month):
    coverage = month.dispatch_coverage
    return [
        ("対象月", month.month, ""),
        ("用途", "勤務実績と出動の照合用。給与支給・正式提出には使用できません。", ""),
        ("出動ブックに記録がある期間",
         f"{coverage[0]} ～ {coverage[-1]}" if coverage else "対象月に記録なし",
         "この期間のすべての業務・時間外が含まれることを示すものではありません。"),
        ("ルール版", RULE_LABEL, ""),
        ("時間外候補", "重複区間を一度だけ計上。職員別の月合計を最後に30分基準で丸め。",
         "月をまたぐ場合は勤務日に帰属。要確認シートに表示。"),
        ("夜間手当候補", "当務の22:00～翌5:00の出動時間から、同じ当務の夜間120分超の分を控除。", ""),
        ("深夜勤務回数", "22:00～翌5:00に活動があった当務の回数。支給回数は要確認。",
         "特殊勤務手当条例 第5条 https://fd-ohshima.jp/reiki_2026/reiki_honbun/u424RG00000066.html"),
        ("当務・休憩", "交替勤務の休憩・仮眠、手当併給、正式帳票は承認済み資料との照合が必要。",
         "勤務時間等施行規則 第24条 https://fd-ohshima.jp/reiki_2026/reiki_honbun/u424RG00000047.html"),
        *[("入力のSHA-256", name, digest) for name, digest in month.sources],
    ]


def _column(number):
    name = ""
    while number:
        number, letter = divmod(number - 1, 26)
        name = chr(65 + letter) + name
    return name


def _xml(element):
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def _table(headers, rows, widths):
    sheet = ET.Element("worksheet", xmlns=MAIN)
    ET.SubElement(ET.SubElement(sheet, "sheetPr"), "pageSetUpPr", fitToPage="1")
    view = ET.SubElement(ET.SubElement(sheet, "sheetViews"), "sheetView", workbookViewId="0")
    ET.SubElement(view, "pane", ySplit="1", topLeftCell="A2", activePane="bottomLeft", state="frozen")
    ET.SubElement(view, "selection", pane="bottomLeft", activeCell="A2", sqref="A2")
    ET.SubElement(sheet, "sheetFormatPr", defaultRowHeight="19")
    columns = ET.SubElement(sheet, "cols")
    for index, width in enumerate(widths, 1):
        ET.SubElement(columns, "col", min=str(index), max=str(index), width=str(width), customWidth="1")
    data = ET.SubElement(sheet, "sheetData")
    for index, row in enumerate((headers, *rows), 1):
        line = ET.SubElement(data, "row", r=str(index))
        for column, value in enumerate(row, 1):
            cell = ET.SubElement(line, "c", r=f"{_column(column)}{index}", s="1" if index == 1 else "0")
            if isinstance(value, int):
                ET.SubElement(cell, "v").text = str(value)
            else:
                cell.set("t", "inlineStr")
                content = ET.SubElement(ET.SubElement(cell, "is"), "t")
                content.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                content.text = CONTROL_CHARS.sub(" ", str(value))[:32767]
    ET.SubElement(sheet, "autoFilter", ref=f"A1:{_column(len(headers))}{len(rows) + 1}")
    ET.SubElement(sheet, "pageMargins", left="0.3", right="0.3", top="0.4", bottom="0.4", header="0.15", footer="0.15")
    ET.SubElement(sheet, "pageSetup", paperSize="9", orientation="landscape", fitToWidth="1", fitToHeight="0")
    return _xml(sheet)


STYLES = f"""<styleSheet xmlns="{MAIN}">
  <fonts count="2">
    <font><sz val="11"/><name val="Yu Gothic"/></font>
    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Yu Gothic"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF164F52"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="2">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def write_tables(destination, sheets):
    """Write a workbook whose cells contain only plain string and integer values."""
    types = ET.Element("Types", xmlns=TYPES)
    ET.SubElement(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(types, "Override", PartName="/xl/workbook.xml", ContentType=MIME + "sheet.main+xml")
    ET.SubElement(types, "Override", PartName="/xl/styles.xml", ContentType=MIME + "styles+xml")
    root = ET.Element("Relationships", xmlns=PACKAGE)
    ET.SubElement(root, "Relationship", Id="rId1", Type=OFFICE + "/officeDocument", Target="xl/workbook.xml")
    workbook = ET.Element("workbook", xmlns=MAIN, attrib={"xmlns:r": OFFICE})
    ET.SubElement(ET.SubElement(workbook, "bookViews"), "workbookView", activeTab="0")
    definitions = ET.SubElement(workbook, "sheets")
    print_titles = ET.SubElement(workbook, "definedNames")
    links = ET.Element("Relationships", xmlns=PACKAGE)
    ET.SubElement(links, "Relationship", Id="styles", Type=OFFICE + "/styles", Target="styles.xml")
    with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        for i, (title, headers, rows, widths) in enumerate(sheets, 1):
            part = f"worksheets/sheet{i}.xml"
            ET.SubElement(definitions, "sheet", name=title, sheetId=str(i), attrib={"r:id": f"rId{i}"})
            ET.SubElement(links, "Relationship", Id=f"rId{i}", Type=OFFICE + "/worksheet", Target=part)
            ET.SubElement(types, "Override", PartName="/xl/" + part, ContentType=MIME + "worksheet+xml")
            ET.SubElement(print_titles, "definedName", name="_xlnm.Print_Titles", localSheetId=str(i - 1)).text = (
                "'" + title.replace("'", "''") + "'!$1:$1"
            )
            archive.writestr("xl/" + part, _table(headers, rows, widths))
        archive.writestr("[Content_Types].xml", _xml(types))
        archive.writestr("_rels/.rels", _xml(root))
        archive.writestr("xl/workbook.xml", _xml(workbook))
        archive.writestr("xl/_rels/workbook.xml.rels", _xml(links))
        archive.writestr("xl/styles.xml", STYLES)


def save_review(month, path, input_paths):
    """Publish a fresh review file atomically, outside the public checkout."""
    tables = (
        ("月次集計", SUMMARY_HEADERS, summary_rows(month), (20, 22, 22, 24, 20, 20)),
        ("当務内訳", DAILY_HEADERS, daily_rows(month), (15, 18, 18, 22, 22, 17, 30, 24, 20, 65, 24, 55)),
        ("要確認", REVIEW_HEADERS, review_rows(month), (20, 20, 70, 55)),
        ("入力と算出条件", ("項目", "内容", "根拠・照合情報"), _conditions(month), (29, 72, 96)),
    )
    return save_workbook(path, input_paths, tables)


def save_workbook(path, input_paths, tables):
    """Save a new Excel file; retain existing files even when the names match."""
    return save_new_excel(path, input_paths, lambda handle: write_tables(handle, tables))


def save_new_excel(path, input_paths, write):
    """Publish a workbook made by a writer without replacing an existing file."""
    path = private_path(path)
    if path.suffix.lower() != ".xlsx":
        raise WorkbookError("Excelの拡張子は .xlsx を選んでください。")
    if path in {Path(source).resolve() for source in input_paths if source}:
        raise WorkbookError("入力の原本と別のファイル名で保存してください。")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".civiq-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            write(handle)
        for number in count(1):
            candidate = path if number == 1 else path.with_name(f"{path.stem}_{number}{path.suffix}")
            try:
                # Windows rename fails if the destination already exists. Link
                # has the same no-replace guarantee on other supported hosts.
                if os.name == "nt":
                    os.rename(temporary, candidate)
                else:
                    os.link(temporary, candidate)
            except FileExistsError:
                continue
            return candidate
    except OSError as exc:
        raise WorkbookError("保存できません。Excelで開いている場合は閉じ、保存先の権限を確認してください。") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
