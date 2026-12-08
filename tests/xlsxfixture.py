"""Write minimal .xlsx files for tests, shaped like Google Sheets' download:
shared strings for text, plain numbers for numbers. All data is invented."""
from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape


class Serial(float):
    """A date cell: written as an Excel serial number, like a real date."""

    def __new__(cls, d: date):
        return super().__new__(cls, (d - date(1899, 12, 30)).days)


def _ref(col: int, row: int) -> str:
    s, col = "", col + 1
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return f"{s}{row + 1}"


def write_xlsx(path: Path, sheets: dict[str, list[list]]) -> Path:
    strings: list[str] = []
    index: dict[str, int] = {}
    sheet_xml = []
    for rows in sheets.values():
        out = []
        for r, row in enumerate(rows):
            cells = []
            for c, v in enumerate(row):
                if v is None or v == "":
                    continue
                if isinstance(v, str):
                    if v not in index:
                        index[v] = len(strings)
                        strings.append(v)
                    cells.append(f'<c r="{_ref(c, r)}" t="s"><v>{index[v]}</v></c>')
                else:
                    cells.append(f'<c r="{_ref(c, r)}"><v>{float(v):g}</v></c>')
            out.append(f'<row r="{r + 1}">{"".join(cells)}</row>')
        sheet_xml.append(
            '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns='
            '"http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(out)}</sheetData></worksheet>')
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    names = list(sheets)
    workbook = (f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{main}" xmlns:r="{rel}">'
                "<sheets>" + "".join(
                    f'<sheet name="{escape(n, {chr(34): "&quot;"})}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
                    for i, n in enumerate(names)) + "</sheets></workbook>")
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns='
            '"http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
                f'<Relationship Id="rId{i + 1}" Type="{rel}/worksheet" '
                f'Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(names)))
            + "</Relationships>")
    sst = (f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{main}">'
           + "".join(f"<si><t>{escape(s)}</t></si>" for s in strings) + "</sst>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/sharedStrings.xml", sst)
        for i, xml in enumerate(sheet_xml):
            zf.writestr(f"xl/worksheets/sheet{i + 1}.xml", xml)
    return path
