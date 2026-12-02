"""Fill the printed areas of an optional local, converted daily-log template."""

import re
from xml.dom import minidom
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .attendance_report import CONTROL_CHARS, MAIN
from .journal import WEEKDAYS

SHEET_PARTS = ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml")
LAYOUT = (
    ("A1:T42", {"A1:T2", "K5:P5", "F7:T8", "F11:T12"}),
    ("A1:U35", {"C7:H7", "A8:B8", "K8:R8", "S8:U8", "A30:O30", "A35:O35"}),
)


def _elements(root, name):
    return root.getElementsByTagNameNS(MAIN, name)


def _column_number(reference):
    number = 0
    for letter in reference:
        if letter.isdigit():
            break
        number = number * 26 + ord(letter) - 64
    return number


def _sheet_document(data, expected):
    if b"<!DOCTYPE" in data.upper():
        raise ValueError("Workbook markup must not contain a document type.")
    parsed = minidom.parseString(data)
    dimensions = _elements(parsed, "dimension")
    merges = {node.getAttribute("ref") for node in _elements(parsed, "mergeCell")}
    if len(dimensions) != 1 or dimensions[0].getAttribute("ref") != expected[0] or not expected[1] <= merges:
        raise ValueError("The journal layout is different from the checked print areas.")
    return parsed


def _fill_sheet(parsed, values):
    # A blank export must not carry the legacy sheet's cached formula value.
    for formula in list(_elements(parsed, "f")):
        cell = formula.parentNode
        for child in list(cell.childNodes):
            cell.removeChild(child)
        if cell.hasAttribute("t"):
            cell.removeAttribute("t")
    rows = {row.getAttribute("r"): row for row in _elements(parsed, "row")}
    for address, value in values.items():
        row_number = re.search(r"\d+$", address)[0]
        row = rows[row_number]
        column = _column_number(address)
        cells = [node for node in row.childNodes if node.nodeType == node.ELEMENT_NODE and node.localName == "c"]
        cell = next((node for node in cells if node.getAttribute("r") == address), None)
        if cell is None:
            cell = parsed.createElementNS(MAIN, "c")
            cell.setAttribute("r", address)
            above = next((node for node in cells if _column_number(node.getAttribute("r")) > column), None)
            row.insertBefore(cell, above)
        for child in list(cell.childNodes):
            cell.removeChild(child)
        if isinstance(value, int):
            if cell.hasAttribute("t"):
                cell.removeAttribute("t")
            literal = parsed.createElementNS(MAIN, "v")
            literal.appendChild(parsed.createTextNode(str(value)))
            cell.appendChild(literal)
        else:
            cell.setAttribute("t", "inlineStr")
            inline = parsed.createElementNS(MAIN, "is")
            literal = parsed.createElementNS(MAIN, "t")
            literal.setAttribute("xml:space", "preserve")
            literal.appendChild(parsed.createTextNode(CONTROL_CHARS.sub(" ", value)))
            inline.appendChild(literal)
            cell.appendChild(inline)
    return parsed.toxml(encoding="utf-8")


def _clock(stamp, duty_date):
    return ("翌" if stamp.date() != duty_date else "") + f"{stamp:%H:%M}"


def _drop_calculation_chain(parts):
    if parts.pop("xl/calcChain.xml", None) is None:
        return
    for filename, tag, attr, suffix in (
        ("xl/_rels/workbook.xml.rels", "Relationship", "Type", "/calcChain"),
        ("[Content_Types].xml", "Override", "PartName", "/calcChain.xml"),
    ):
        document = minidom.parseString(parts[filename])
        for item in list(document.getElementsByTagNameNS("*", tag)):
            if item.getAttribute(attr).endswith(suffix):
                item.parentNode.removeChild(item)
        parts[filename] = document.toxml(encoding="utf-8")


def template_parts(path, journal):
    """Return complete print-style XLSX parts, or None when the draft needs extra space."""
    notes = journal.notes.splitlines()
    staff = ["、".join(people) for people in (journal.day_staff, journal.night_staff)]
    activities = [(item, "　".join(filter(None, (item.detail, "、".join(item.people)))))
                  for item in journal.activities]
    if (len(notes) > 6 or len(activities) > 21 or any(len(line) > 45 for line in notes + staff)
            or any(len(detail) > 36 or "\n" in detail or len(item.vehicle) > 14 for item, detail in activities)):
        return None
    try:
        with ZipFile(path) as workbook:
            files = workbook.infolist()
            if sum(part.file_size for part in files) > 4 * 1024 * 1024:
                return None
            if any(any(word in part.filename.lower() for word in ("externallink", "vba", "connection", "embedding"))
                   for part in files):
                return None
            if any(b'TargetMode="External"' in workbook.read(part) for part in files if part.filename.endswith(".rels")):
                return None
            parts = {part.filename: workbook.read(part) for part in files}
        first, second = [_sheet_document(parts[part], expected) for part, expected in zip(SHEET_PARTS, LAYOUT)]
        front = {
            "A1": f"勤務日誌（下書き）　{journal.station}",
            "K5": f"{journal.day:%Y/%m/%d}", "Q5": WEEKDAYS[journal.day.weekday()],
            "F7": f"{len(journal.day_staff)}名　{staff[0]}", "F11": f"{len(journal.night_staff)}名　{staff[1]}",
        }
        back = {f"A{row}": "" for row in range(8, 29)}
        for row, (item, detail) in enumerate(activities, 8):
            back.update({
                f"A{row}": item.category, f"C{row}": _clock(item.start, journal.day),
                f"E{row}": "～", f"G{row}": _clock(item.end, journal.day),
                f"I{row}": item.vehicle, f"K{row}": detail, f"S{row}": len(item.people),
            })
        back.update({f"A{row}": line for row, line in enumerate(notes, 30)})
        parts[SHEET_PARTS[0]] = _fill_sheet(first, front)
        parts[SHEET_PARTS[1]] = _fill_sheet(second, back)
        _drop_calculation_chain(parts)
        return parts
    except (KeyError, ValueError, OSError, BadZipFile, ExpatError):
        return None


def write_template(destination, parts):
    with ZipFile(destination, "w", ZIP_DEFLATED) as workbook:
        for name, content in parts.items():
            workbook.writestr(name, content)
