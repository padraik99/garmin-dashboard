"""Polar log spreadsheets. Layouts copy the quirks of the real 2006/2008
sheets; every value and comment here is invented."""
from __future__ import annotations

from datetime import date

import pytest

from garmindash import db, polar
from garmindash.cli import main
from xlsxfixture import Serial, write_xlsx

ONE_ZONE = ["Date", "Min", "Avg HR", "Max HR", "In Zone", "% IZ", "Kcal", "Intnsty",
            "Activity", "Comments", "H", "M"]
FIVE_ZONES = ["Date", "Min", "In Zone (min)*", None, None, None, None, "Max HR", "Avg HR",
              "Kcal", "Intnsty", "Activity", "Comments", "H", "M"]
ZONE_ROW = [None, None, 1, 2, 3, 4, 5]


def june_template(label="Jun"):
    """A five-zone month tab; the real sheets copied June's for July..Dec."""
    return [FIVE_ZONES, ZONE_ROW,
            [f"Thu {label}-1"],
            [f"Fri {label}-2", 51, 4, 14, 25, 2, 0, 153, 120, 493, 3.5,
             "wup, LW, core & bag wrk", None, None, 51],
            [f"Sat {label}-3", 68, 24, 23, 11, 0, 0, 140, 105, 499, 2.5, "wup, serving practice"],
            [f"Mon {label}-5", 128, 35, 43, 22, 2, 0, 158, 107, 979, 3.0,
             "wup, T(3-6, 3-2, 0-6)", "long rallies", 2, 8],
            [f"Tue {label}-6", 0]]


@pytest.fixture
def book_2006(tmp_path):
    return write_xlsx(tmp_path / "workouts 2006.xlsx", {
        "Jan": [ONE_ZONE,
                ["Sun Jan-1"],
                ["Mon Jan-2", 38, 118, 143, 36, 0.95, 524, 4.0, "R, Skipping, lunges",
                 "steady pace", None, 38],
                ["Tue Jan-3"],
                ["Wed Jan-4", 166, 114, 162, 63, 0.38, 961, 3.0, "R=4.5 KB", "sparring", 2, 46],
                ["Fri Jan-6", None, None, None, None, None, None, None, None, None, 0, 0]],
        "Feb": [ONE_ZONE,
                ["Wed Feb-1", 177, 113, 162, 69, 0.39, 1087, "1-4", "R=2.2; KB", None, 2, 57],
                ["Thu Feb-2", None, 110, 148, 31, 0.35, 536, 2.0, "wup, tennis clinic", None, 1, 29],
                ["Tue Feb-7", None, None, None, None, None, None, None, None, "sick"],
                ["Sat Feb-11", 60, 120, 150, None, None, 500, 3.0, "TB", None, 1, 0]],
        "May": [["Date", "Min", "Avg HR", "Max HR", "In Zone (min)*", None, None, None, None,
                 "% IZ", "Kcal", "Intnsty", "Activity", "Comments", "H", "M"],
                [None, None, None, None, 1, 2, 3, 4, 5],
                ["Wed May-3", 179, 131, 168, 88, None, None, None, None, 0.49, 1810, 8.0,
                 "R=4.4, KB", None, 2, 59]],
        "June": june_template(),
        "July": june_template(),      # leftover copy: rows still say Jun-*
        "bodyfat calc": [["Men's Body Fat Calculator"], ["Step 1", "Step 2"], [4.5, 180]],
    })


@pytest.fixture
def book_08(tmp_path):
    return write_xlsx(tmp_path / "wrkts 08 (polar) copy.xlsx", {
        "other": june_template(),     # a June 2006 copy
        "Jan": [FIVE_ZONES, ZONE_ROW, ["Mon Jan-1"], ["Tue Jan-2", 0]],   # 2007 template
        "April": [FIVE_ZONES, ZONE_ROW,
                  ["Tue Apr-1", 77, 13, 16, 5, 17, 0, 165, 107, 721, None, None, None, 1, 17],
                  ["Wed Apr-2", 89, 24, 3, 0, 0, 0, 142, 83, 356, None, "JJ", None, 1, 29]],
        "May": [FIVE_ZONES, ZONE_ROW,           # real date cells instead of text
                [Serial(date(2008, 5, 1)), 75, None, None, None, None, None, 147, 104, 517]],
    })


def test_year_hint():
    assert polar.year_hint("workouts 2006.xlsx") == 2006
    assert polar.year_hint("wrkts 08 (polar) copy.xlsx") == 2008
    assert polar.year_hint("polar log.xlsx") is None


@pytest.mark.parametrize("text, tags", [
    ("wup, R=2, LW, bagwork", "run,weights,bag work"),
    ("wup, T(5-7, 2-6, 5-7)", "tennis"),
    ("R=4.5 KB", "run,kickboxing"),
    ("Treadmill IT (20 m)", "run,intervals"),
    ("ellptical, serving", "elliptical,tennis"),
    ("wup, IT (4x1:27), MB, TB", "intervals,medicine ball,other"),
    ("JJ", "jiu-jitsu"),
    ("physio", "physio"),
    ("R=4.75, KB BJJ", "run,kickboxing,jiu-jitsu"),
    ("grnd work, light bag", "grappling,bag work"),
    ("wup T (6-7 (4), 4-6)", "tennis"),
    ("wup, (8:34) IT x 5(1:23);  x 2 (37s)", "intervals"),
    ("it X 1:45", "intervals"),
    ("made it to the gym", "other"),           # English "it" is not intervals
    ("bike ride to pool, shadowboxing, hike", "cycling,shadowboxing,hiking"),
    ("unknown-watch didn't register", None),
    ("wup", None),
    (None, None),
])
def test_tags(text, tags):
    assert polar.tags_for(text) == tags


def test_parse_2006(book_2006):
    res = polar.parse_workbook(book_2006)
    by_date = {s.date: s for s in res.sessions}
    assert sorted(by_date) == ["2006-01-02", "2006-01-04", "2006-02-01", "2006-02-02", "2006-02-07",
                               "2006-02-11", "2006-05-03", "2006-06-02", "2006-06-03", "2006-06-05"]
    jan2 = by_date["2006-01-02"]
    assert (jan2.minutes, jan2.avg_hr, jan2.max_hr, jan2.kcal) == (38, 118, 143, 524)
    assert (jan2.in_zone_min, jan2.in_zone_pct, jan2.intensity) == (36, 95.0, 4.0)
    assert jan2.zones == [None] * 5 and jan2.comments == "steady pace"
    # a day with only a remark is kept as a note row
    assert {s.name: s for s in res.sheets}["Feb"].notes == 1
    sick = by_date["2006-02-07"]
    assert sick.comments == "sick" and sick.minutes is None and sick.kcal is None
    # Min blank: fall back to H/M; intensity that isn't a number is kept as text
    assert by_date["2006-02-02"].minutes == 89
    feb1 = by_date["2006-02-01"]
    assert feb1.intensity is None and feb1.intensity_text == "1-4"
    # May layout: zone columns present but only the first used = old single total
    may3 = by_date["2006-05-03"]
    assert may3.in_zone_min == 88 and may3.zones == [None] * 5 and may3.in_zone_pct == 49.0
    # five-zone layout with Max/Avg swapped
    jun2 = by_date["2006-06-02"]
    assert jun2.zones == [4, 14, 25, 2, 0] and jun2.in_zone_min is None
    assert (jun2.max_hr, jun2.avg_hr) == (153, 120)
    sheets = {s.name: s for s in res.sheets}
    assert sheets["July"].status == "skipped" and sheets["July"].off_month == 3
    assert sheets["bodyfat calc"].status == "skipped"
    assert all(s.weekday_mismatch == 0 for s in res.sheets)


def test_parse_2008_resolves_each_tab_year(book_08):
    res = polar.parse_workbook(book_08)
    sheets = {s.name: s for s in res.sheets}
    assert sheets["other"].status == "skipped"           # not a month tab
    assert sheets["Jan"].year == 2007 and sheets["Jan"].status == "skipped"
    assert sheets["April"].year == 2008
    assert [s.date for s in res.sessions] == ["2008-04-01", "2008-04-02", "2008-05-01"]
    assert res.sessions[1].tags == "jiu-jitsu"


def test_weekday_mismatch_is_counted(tmp_path):
    book = write_xlsx(tmp_path / "log 2006.xlsx", {
        "Jan": [ONE_ZONE, ["Mon Jan-2", 30], ["Tue Jan-3", 40], ["Fri Jan-4", 50]]})
    res = polar.parse_workbook(book)
    assert res.sheets[0].year == 2006 and res.sheets[0].weekday_mismatch == 1


def test_no_year_anywhere_is_an_error(tmp_path):
    book = write_xlsx(tmp_path / "log.xlsx", {"Jan": [ONE_ZONE, ["Jan-2", 30]]})
    with pytest.raises(polar.PolarError, match="include the year"):
        polar.parse_workbook(book)


def test_not_xlsx(tmp_path):
    p = tmp_path / "x.xlsx"
    p.write_text("not a zip")
    with pytest.raises(polar.PolarError, match="Microsoft Excel"):
        polar.read_xlsx(p)


def test_import_is_idempotent_and_updates(tmp_path, book_2006):
    conn = db.connect(tmp_path / "g.db")
    r1 = polar.import_polar(conn, book_2006)
    assert (r1.added, r1.updated, r1.unchanged) == (10, 0, 0)
    r2 = polar.import_polar(conn, book_2006)
    assert (r2.added, r2.updated, r2.unchanged) == (0, 0, 10)
    conn.execute("UPDATE polar_sessions SET kcal = 1 WHERE date = '2006-01-02'")
    r3 = polar.import_polar(conn, book_2006)
    assert (r3.added, r3.updated, r3.unchanged) == (0, 1, 9)
    row = conn.execute("SELECT * FROM polar_sessions WHERE date = '2006-06-05'").fetchone()
    assert row["tags"] == "tennis" and row["zone2_min"] == 43 and row["sheet"] == "June"
    assert row["source_file"] == "workouts 2006.xlsx"


def test_cli_import_polar_folder(tmp_path, book_2006, book_08, capsys):
    dbp = str(tmp_path / "g.db")
    assert main(["import-polar", "--db", dbp, str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "workouts 2006.xlsx: 10 added" in out
    assert "wrkts 08 (polar) copy.xlsx: 3 added" in out
    assert "July: skipped (3 rows dated in another month: a copied template?)" in out
    assert "Jan: skipped (no workouts)" in out
    assert "April: 2008, 2 workouts" in out


def test_cli_import_polar_empty_folder(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main(["import-polar", "--db", str(tmp_path / "g.db"), str(tmp_path / "empty")]) == 1
