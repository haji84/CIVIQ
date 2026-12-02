"""Read the cached cells CIVIQ needs from local Excel workbooks."""

import hashlib
import math
import posixpath
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
CELL = re.compile(r"([A-Z]+)([0-9]+)")
UNAVAILABLE = object()
MAX_PART_BYTES = 48 * 1024 * 1024


def text_value(value):
    return value.strip() if isinstance(value, str) else ""


class WorkbookError(ValueError):
    """An input cannot be interpreted without changing the original."""


def private_path(path):
    """Resolve a user-selected location that cannot enter a Git checkout."""
    resolved = Path(path).resolve()
    checkout = Path(__file__).resolve().parents[1]
    under_checkout = resolved.is_relative_to(checkout) or any(
        (folder / ".git").exists() for folder in (resolved, *resolved.parents)
    )
    if under_checkout:
        raise WorkbookError("CIVIQの実績や日誌はGitの作業フォルダの外に保存してください。")
    if resolved.anchor.startswith("\\\\"):
        raise WorkbookError("取扱いが許可されたローカルフォルダを選んでください。")
    return resolved


class Workbook:
    def __init__(self, path):
        self.path = Path(path)

    def __enter__(self):
        try:
            self.input = self.path.open("rb")
        except OSError as exc:
            raise WorkbookError("Excelを開けません。場所と読み取り権限を確認してください。") from exc
        try:
            self.sha256 = hashlib.file_digest(self.input, "sha256").hexdigest()
            self.input.seek(0)
            self.archive = ZipFile(self.input)
            metadata = self._xml("xl/workbook.xml")
            options = metadata.find(MAIN + "workbookPr")
            self.epoch = (
                datetime(1904, 1, 1)
                if options is not None and options.get("date1904") in ("1", "true")
                else datetime(1899, 12, 30)
            )
            relations = {
                item.get("Id"): item.get("Target")
                for item in self._xml("xl/_rels/workbook.xml.rels")
                if item.get("TargetMode") != "External"
            }
            self.sheets = {}
            for sheet in metadata.findall(f"{MAIN}sheets/{MAIN}sheet"):
                target = relations.get(sheet.get(REL + "id"))
                if target:
                    relative = target[1:] if target.startswith("/") else posixpath.join("xl", target)
                    path = posixpath.normpath(relative)
                    if path.startswith("xl/worksheets/"):
                        self.sheets[sheet.get("name")] = path
            self.strings = []
            if "xl/sharedStrings.xml" in self.archive.namelist():
                self.strings = [self._rich_text(item) for item in self._xml("xl/sharedStrings.xml")]
            return self
        except (ET.ParseError, BadZipFile, KeyError, OSError, RuntimeError) as exc:
            self.__exit__()
            raise WorkbookError("Excelの内容を読み取れません。.xlsx または .xlsm を確認してください。") from exc
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        if hasattr(self, "archive"):
            self.archive.close()
        self.input.close()

    def _open(self, part):
        info = self.archive.getinfo(part)
        if info.file_size > MAX_PART_BYTES:
            raise WorkbookError("Excel内のデータが大きすぎます。対象の原本を確認してください。")
        return self.archive.open(info)

    def _xml(self, part):
        with self._open(part) as source:
            return ET.parse(source).getroot()

    @staticmethod
    def _rich_text(node):
        if node is None:
            return ""
        # Phonetic guides (rPh) are separate from the text displayed in a cell.
        return "".join(t.text or "" for t in node.findall(MAIN + "t") + node.findall(f"{MAIN}r/{MAIN}t"))

    def _cell_value(self, cell):
        kind = cell.get("t", "n")
        value = cell.findtext(MAIN + "v")
        if kind == "inlineStr":
            return self._rich_text(cell.find(MAIN + "is"))
        if kind == "e" or value is None and cell.find(MAIN + "f") is not None:
            return UNAVAILABLE
        if value is None:
            return None
        if kind == "s":
            try:
                index = int(value)
                return self.strings[index] if index >= 0 else UNAVAILABLE
            except (ValueError, IndexError):
                return UNAVAILABLE
        if kind in ("str", "d"):
            return value
        if kind == "n":
            try:
                number = float(value)
                return number if math.isfinite(number) else UNAVAILABLE
            except ValueError:
                return UNAVAILABLE
        return UNAVAILABLE

    def rows(self, sheet, columns=None, last_row=100_000):
        """Yield column/value dictionaries. Omitted cells are blank."""
        try:
            with self._open(self.sheets[sheet]) as source:
                data = None
                for event, element in ET.iterparse(source, events=("start", "end")):
                    if event == "start" and element.tag == MAIN + "sheetData":
                        data = element
                    if event != "end" or element.tag != MAIN + "row" or data is None:
                        continue
                    number = int(element.get("r", "0"))
                    if number > last_row:
                        if last_row == 100_000:
                            raise WorkbookError("Excelの行数が上限を超えています。")
                        break
                    cells = {}
                    for cell in element.findall(MAIN + "c"):
                        match = CELL.fullmatch(cell.get("r", ""))
                        if not match or columns is not None and match[1] not in columns:
                            continue
                        value = self._cell_value(cell)
                        if value is not None:
                            cells[match[1]] = value
                    data.remove(element)
                    if cells:
                        yield number, cells
        except (ET.ParseError, BadZipFile, KeyError, OSError, RuntimeError, ValueError) as exc:
            if isinstance(exc, WorkbookError):
                raise
            raise WorkbookError(f"「{sheet}」のセルを読み取れません。Excelで原本を確認してください。") from exc

    def day(self, value):
        if isinstance(value, float) and value.is_integer() and 0 < value < 100_000:
            return (self.epoch + timedelta(days=int(value))).date()
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip().replace("/", "-"))
            except ValueError:
                pass
        return None

    def timestamp(self, day, value):
        """Read a whole-minute Excel clock or an explicit Excel date/time."""
        if isinstance(value, float) and 0 <= value < 100_000:
            minutes = round(value * 1440)
            if not math.isclose(value * 1440, minutes, abs_tol=0.00001, rel_tol=0):
                return None, False
            if value < 1:
                return datetime.combine(day, datetime.min.time()) + timedelta(minutes=minutes), False
            return self.epoch + timedelta(minutes=minutes), True
        if isinstance(value, str):
            raw = value.strip()
            clock = re.fullmatch(r"(\d{1,2}):(\d{2})(?::00)?", raw)
            if clock and 0 <= int(clock[1]) < 24 and 0 <= int(clock[2]) < 60:
                return datetime(day.year, day.month, day.day, int(clock[1]), int(clock[2])), False
            try:
                stamp = datetime.fromisoformat(raw)
            except ValueError:
                return None, False
            if len(raw) > 10 and stamp.tzinfo is None and not (stamp.second or stamp.microsecond):
                return stamp, True
        return None, False
