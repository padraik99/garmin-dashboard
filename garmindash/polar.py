"""Import hand-kept Polar workout logs: spreadsheets with one tab per month,
one row per day, saved from Google Sheets as .xlsx.

The sheets have quirks this module handles on purpose:

* Dates are typed without a year ("Mon Jan-2"). The year comes from the
  weekday: the year closest to the one in the file name in which that date
  falls on that weekday. If a cell holds a real date, it is used as is.
* Some month tabs are leftover copies of another month's template (a "July"
  tab whose rows are dated Jun-1..Jun-30). Rows whose month doesn't match the
  tab's month are skipped and counted, so a copied placeholder row can't be
  imported six times.
* Columns move between months (one "In Zone" column early on, five zone
  columns later, Avg HR and Max HR swapped), so columns are found by their
  header text, never by position.
* Tabs that aren't named after a month (calculators, notes) are skipped.

.xlsx files are read with the standard library (zipfile + XML), so this adds
no dependency.
"""
from __future__ import annotations

import re
import sqlite3
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
EXCEL_EPOCH = date(1899, 12, 30)

# Activity shorthand -> tag. Checked against each comma/semicolon-separated
# part of the Activity cell; a part can match more than one. The raw text is
# always kept, so an unknown code (e.g. "TB") loses nothing.
ACTIVITY_TAGS = [
    (re.compile(r"^R\b|^R=|treadmill|\brun", re.I), "run"),
    (re.compile(r"\bKB\b"), "kickboxing"),
    (re.compile(r"\bB?JJ\b"), "jiu-jitsu"),
    (re.compile(r"grappl|gr(ou)?nd\s*work", re.I), "grappling"),
    (re.compile(r"\bLW\b|lunges|\bcore\b|sit-?ups", re.I), "weights"),
    (re.compile(r"^T\b|\bT\s*\(|tennis|serving", re.I), "tennis"),
    (re.compile(r"\bIT\b|(?i:^it\s+x)"), "intervals"),  # not the English "it"
    (re.compile(r"ell?i?pt", re.I), "elliptical"),
    (re.compile(r"\bbag\b|bag\s*w", re.I), "bag work"),
    (re.compile(r"shadow\s*box", re.I), "shadowboxing"),
    (re.compile(r"rowing", re.I), "rowing"),
    (re.compile(r"\bbike\b|cycl", re.I), "cycling"),
    (re.compile(r"\bhike|hiking", re.I), "hiking"),
    (re.compile(r"\bMB\b"), "medicine ball"),
    (re.compile(r"skipping|jump\s*rope", re.I), "skipping"),
    (re.compile(r"physio", re.I), "physio"),
]
# Warm-ups, stray set/score fragments ("x 2 (37s)", "4-6"), and "unknown".
IGNORED_PARTS = re.compile(r"^(wup|warm[\s-]?up|x\s*\d.*|\d+-\d+\)?|unknown.*)$", re.I)

HEADER_ALIASES = {
    "date": "date", "min": "minutes", "avg hr": "avg_hr", "max hr": "max_hr",
    "in zone": "in_zone_min", "in zone (min)*": "in_zone_min", "in zone (min)": "in_zone_min",
    "% iz": "in_zone_pct", "kcal": "kcal", "intsty": "intensity", "intnsty": "intensity",
    "intensity": "intensity", "activity": "activity", "comments": "comments",
    "comment": "comments", "h": "hours", "m": "mins",
}

DATE_TEXT = re.compile(r"^(?:([A-Za-z]{3})[a-z]*\.?\s+)?([A-Za-z]{3})[a-z]*[-\s](\d{1,2})$")


class PolarError(Exception):
    pass


# ---------------------------------------------------------------- xlsx reading
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


def read_xlsx(path: str | Path) -> list[tuple[str, list[list]]]:
    """[(sheet name, rows)], each row a list of str/float/None by column."""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise PolarError(f"{Path(path).name} is not an .xlsx file "
                         "(in Google Sheets: File > Download > Microsoft Excel)") from exc
    with zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        target = {r.get("Id"): r.get("Target") for r in rels.findall("pr:Relationship", NS)}
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        out = []
        for sh in wb.findall("m:sheets/m:sheet", NS):
            t = target[sh.get(f"{{{NS['r']}}}id")].lstrip("/")
            t = t if t.startswith("xl/") else "xl/" + t
            out.append((sh.get("name"), _read_sheet(zf.read(t), shared)))
        return out


def _read_sheet(xml: bytes, shared: list[str]) -> list[list]:
    rows: list[list] = []
    for row in ET.fromstring(xml).iter(f"{{{NS['m']}}}row"):
        r = int(row.get("r", len(rows) + 1)) - 1
        while len(rows) <= r:
            rows.append([])
        cells = rows[r]
        for i, c in enumerate(row.findall("m:c", NS)):
            col = _col_index(c.get("r")) if c.get("r") else i
            kind, v = c.get("t"), c.find("m:v", NS)
            if kind == "inlineStr":
                val = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
            elif v is None or v.text is None:
                continue
            elif kind == "s":
                val = shared[int(v.text)]
            elif kind in ("str", "e"):
                val = v.text
            elif kind == "b":
                val = float(v.text)
            else:
                try:
                    val = float(v.text)
                except ValueError:
                    val = v.text
            while len(cells) <= col:
                cells.append(None)
            cells[col] = val
    return rows


# ---------------------------------------------------------------- parsing
@dataclass
class Session:
    date: str
    minutes: int | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    kcal: int | None = None
    zones: list = field(default_factory=lambda: [None] * 5)
    in_zone_min: int | None = None
    in_zone_pct: float | None = None
    intensity: float | None = None
    intensity_text: str | None = None
    activity: str | None = None
    tags: str | None = None
    comments: str | None = None
    sheet: str = ""


@dataclass
class SheetReport:
    name: str
    status: str            # "used", "skipped"
    detail: str = ""
    year: int | None = None
    sessions: int = 0      # rows with minutes, HR or kcal
    notes: int = 0         # rows with only text ("sick", "sprained ankle")
    off_month: int = 0     # rows dated in another month (template copies)
    weekday_mismatch: int = 0


@dataclass
class PolarResult:
    file: str
    sheets: list[SheetReport] = field(default_factory=list)
    sessions: list[Session] = field(default_factory=list)
    added: int = 0
    updated: int = 0
    unchanged: int = 0


def _clean(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _num(v) -> float | None:
    v = _clean(v)
    if v is None:
        return None
    if isinstance(v, float):
        return v
    s = v.rstrip("%").strip()
    try:
        n = float(s)
    except ValueError:
        return None
    return n / 100 if v.endswith("%") else n


def _int(v) -> int | None:
    n = _num(v)
    return None if n is None else int(round(n))


def _split_top_level(text: str) -> list[str]:
    """Split on , and ; outside parentheses: 'wup, T(5-7, 2-6)' -> ['wup', 'T(5-7, 2-6)']."""
    parts, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")" and depth > 0
        if ch in ",;" and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def tags_for(activity: str | None) -> str | None:
    if not activity:
        return None
    tags = []
    for part in _split_top_level(activity):
        part = part.strip()
        if not part or IGNORED_PARTS.match(part):
            continue
        hit = [tag for rx, tag in ACTIVITY_TAGS if rx.search(part)]
        for tag in hit or ["other"]:
            if tag not in tags:
                tags.append(tag)
    return ",".join(tags) or None


def sheet_month(name: str) -> int | None:
    key = name.strip().lower()[:3]
    return MONTHS.index(key) + 1 if key in MONTHS else None


def year_hint(path: str | Path) -> int | None:
    """'workouts 2006' -> 2006, 'wrkts 08 (polar)' -> 2008."""
    stem = Path(path).stem
    m = re.search(r"(?<!\d)((?:19|20)\d\d)(?!\d)", stem)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<!\d)(\d\d)(?!\d)", stem)
    if m:
        yy = int(m.group(1))
        return 2000 + yy if yy < 70 else 1900 + yy
    return None


def _columns(rows: list[list]) -> tuple[int, dict[str, int]]:
    """Find the header row; return (first data row index, {field: column})."""
    for i, row in enumerate(rows[:10]):
        labels = [(_clean(c) or "") if isinstance(c, str) else "" for c in row]
        if not any(l.lower() == "date" for l in labels):
            continue
        cols: dict[str, int] = {}
        for j, l in enumerate(labels):
            f = HEADER_ALIASES.get(l.lower())
            if f and f not in cols:
                cols[f] = j
        start = i + 1
        sub = rows[i + 1] if i + 1 < len(rows) else []
        zone_cols = {}
        for j, c in enumerate(sub):
            n = _num(c)
            if n in (1, 2, 3, 4, 5) and not (isinstance(c, str) and DATE_TEXT.match(c.strip())):
                zone_cols[int(n)] = j
        if len(zone_cols) >= 2 and "date" in cols and not _clean(sub[cols["date"]] if cols["date"] < len(sub) else None):
            for z, j in zone_cols.items():
                cols[f"zone{z}"] = j
            cols.pop("in_zone_min", None)
            start = i + 2
        return start, cols
    return -1, {}


def _resolve_year(parts: list[tuple[int | None, int, int]], hint: int | None) -> tuple[int | None, int]:
    """Pick the year in which the most (weekday, month, day) triples fit.
    Returns (year, rows that don't fit it)."""
    dated = [p for p in parts if p[0] is not None]
    if not dated:
        return hint, 0
    base = hint or date.today().year
    best = None
    for off in range(0, 40):
        for y in {base - off, base + off}:
            fits = 0
            for wd, mo, dy in dated:
                try:
                    fits += date(y, mo, dy).weekday() == wd
                except ValueError:
                    pass
            if best is None or fits > best[1]:
                best = (y, fits)
        if best[1] == len(dated):
            break
    return best[0], len(dated) - best[1]


def parse_workbook(path: str | Path) -> PolarResult:
    res = PolarResult(file=Path(path).name)
    hint = year_hint(path)
    for name, rows in read_xlsx(path):
        month = sheet_month(name)
        if month is None:
            res.sheets.append(SheetReport(name, "skipped", "not a month tab"))
            continue
        start, cols = _columns(rows)
        if start < 0 or "date" not in cols:
            res.sheets.append(SheetReport(name, "skipped", "no 'Date' header row"))
            continue
        rep = SheetReport(name, "used")
        res.sheets.append(rep)
        # First pass: read dates so the sheet's year can be resolved once.
        parsed = []
        for row in rows[start:]:
            def get(f, row=row):
                return row[cols[f]] if f in cols and cols[f] < len(row) else None
            raw = _clean(get("date"))
            if raw is None:
                continue
            if isinstance(raw, float):
                d = EXCEL_EPOCH + timedelta(days=int(raw))
                parsed.append(("date", d, get))
                continue
            m = DATE_TEXT.match(raw)
            if not m or m.group(2).lower() not in MONTHS:
                continue
            wd = WEEKDAYS.index(m.group(1).lower()) if m.group(1) and m.group(1).lower() in WEEKDAYS else None
            parsed.append(("text", (wd, MONTHS.index(m.group(2).lower()) + 1, int(m.group(3))), get))
        texts = [p[1] for p in parsed if p[0] == "text"]
        year, rep.weekday_mismatch = _resolve_year(texts, hint)
        rep.year = year
        if texts and year is None:
            raise PolarError(f"{res.file} / {name}: dates have no year or weekday and the "
                             "file name has no year in it; rename the file to include the year")
        for kind, val, get in parsed:
            if kind == "text":
                try:
                    d = date(year, val[1], val[2])
                except ValueError:
                    continue
            else:
                d = val
                rep.year = rep.year or d.year
            s = _session(d, get, name)
            if s is None:
                continue
            if d.month != month:
                rep.off_month += 1
                continue
            if s.minutes or s.avg_hr or s.kcal:
                rep.sessions += 1
            else:
                rep.notes += 1
            res.sessions.append(s)
        if not (rep.sessions or rep.notes):
            rep.status = "skipped"
            rep.detail = (f"{rep.off_month} rows dated in another month: a copied template?"
                          if rep.off_month else "no workouts")
    return res


def _session(d: date, get, sheet: str) -> Session | None:
    minutes = _int(get("minutes"))
    if not minutes:
        h, m = _int(get("hours")) or 0, _int(get("mins")) or 0
        minutes = h * 60 + m or None
    activity = _clean(get("activity"))
    activity = None if activity is None else str(activity)
    avg_hr, kcal = _int(get("avg_hr")), _int(get("kcal"))
    if not (minutes or avg_hr or kcal or activity or _clean(get("comments"))):
        return None  # empty day
    # Rows with only text ("sick", "arrived in NY") are kept as notes; the
    # dashboard counts a row as a workout only if it has minutes, HR or kcal.
    raw_int = _clean(get("intensity"))
    intensity = _num(raw_int)
    pct = _num(get("in_zone_pct"))
    comments = _clean(get("comments"))
    zones = [_int(get(f"zone{z}")) for z in range(1, 6)]
    in_zone = _int(get("in_zone_min"))
    if in_zone is None and pct is not None and zones[0] is not None and zones[1:] == [None] * 4:
        # May 2006 layout: five zone columns, but only the first used, next
        # to "% IZ". That number is the old single in-zone total, not zone 1.
        in_zone, zones = zones[0], [None] * 5
    return Session(
        date=d.isoformat(), minutes=minutes, avg_hr=avg_hr, max_hr=_int(get("max_hr")),
        kcal=kcal, zones=zones, in_zone_min=in_zone,
        in_zone_pct=None if pct is None else round(pct * 100 if pct <= 1 else pct, 1),
        intensity=intensity,
        intensity_text=None if raw_int is None or intensity is not None else str(raw_int),
        activity=activity, tags=tags_for(activity),
        comments=None if comments is None else str(comments), sheet=sheet)


# ---------------------------------------------------------------- storing
FIELDS = ["minutes", "avg_hr", "max_hr", "kcal", "zone1_min", "zone2_min", "zone3_min",
          "zone4_min", "zone5_min", "in_zone_min", "in_zone_pct", "intensity",
          "intensity_text", "activity", "tags", "comments", "source_file", "sheet"]


def _values(s: Session, source: str) -> list:
    return [s.minutes, s.avg_hr, s.max_hr, s.kcal, *s.zones, s.in_zone_min, s.in_zone_pct,
            s.intensity, s.intensity_text, s.activity, s.tags, s.comments, source, s.sheet]


def import_polar(conn: sqlite3.Connection, path: str | Path) -> PolarResult:
    res = parse_workbook(path)
    source = Path(path).name
    with conn:
        for s in res.sessions:
            vals = _values(s, source)
            old = conn.execute(f"SELECT {', '.join(FIELDS)} FROM polar_sessions WHERE date = ?",
                               (s.date,)).fetchone()
            if old is None:
                conn.execute(f"INSERT INTO polar_sessions (date, {', '.join(FIELDS)}) "
                             f"VALUES (?{', ?' * len(FIELDS)})", [s.date, *vals])
                res.added += 1
            elif list(old) != vals:
                conn.execute(f"UPDATE polar_sessions SET {', '.join(f + ' = ?' for f in FIELDS)} "
                             "WHERE date = ?", [*vals, s.date])
                res.updated += 1
            else:
                res.unchanged += 1
    return res


def polar_files(folder: str | Path) -> list[Path]:
    folder = Path(folder)
    return sorted(p for p in folder.glob("*.xlsx") if p.is_file() and not p.name.startswith("~$"))
