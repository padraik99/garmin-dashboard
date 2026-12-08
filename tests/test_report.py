import json
import re
from datetime import date

import pytest

from garmindash import db, report
from garmindash.cli import main


def add(conn, d, ex, n, weight, reps, cat="Chest", unit="lb", comment=None):
    conn.execute(
        "INSERT INTO workouts (date, exercise, set_number, category, weight, weight_unit, reps, comment) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (d, ex, n, cat, weight, unit, reps, comment))


@pytest.fixture
def conn(db_path):
    c = db.connect(db_path)
    add(c, "2026-01-05", "Bench", 1, 100, 10, comment="used bands")
    add(c, "2026-01-05", "Bench", 2, 135, 5, comment="used bands")   # same note twice -> shown once
    add(c, "2026-01-05", "Plank", 1, 0, None, cat="Abs")
    add(c, "2026-01-07", "Bench", 1, 61.235, 1, unit="kg")         # 135 lb stored as kg
    add(c, "2026-01-07", "Bench", 2, 95, 20)                       # too many reps for e1RM
    add(c, "2026-02-10", "Squat", 1, 185, 5, cat="Legs", comment="3 s descent")
    c.commit()
    return c


def embedded(html):
    raw = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1)
    return json.loads(raw)


def test_e1rm():
    assert report.e1rm(100, 1) == 100
    assert report.e1rm(100, 10) == pytest.approx(133.33, abs=0.01)
    assert report.e1rm(100, 13) is None and report.e1rm(0, 5) is None


def test_gather(conn):
    data = report.gather(conn)
    assert data["sessions"] == [
        {"d": "2026-01-05", "sets": 3, "vol": 1675},   # 100*10 + 135*5
        {"d": "2026-01-07", "sets": 2, "vol": 2035},   # 61.235 kg -> 135 lb, + 95*20
        {"d": "2026-02-10", "sets": 1, "vol": 925},
    ]
    bench = next(l for l in data["lifts"] if l["name"] == "Bench")
    assert [(p["d"], p["e"]) for p in bench["pts"]] == [("2026-01-05", 157.5), ("2026-01-07", 135.0)]
    assert [l["name"] for l in data["lifts"]] == ["Bench", "Squat"]  # Plank has no weight
    assert {"m": "2026-01", "c": "Chest", "n": 4} in data["catMonth"]
    assert [n["text"] for n in data["notes"]] == ["3 s descent", "used bands"]


def test_render_is_self_contained_and_escapes(conn):
    add(conn, "2026-02-11", "Row", 1, 50, 8, cat="Back", comment="</script><b>x</b> & more")
    html = report.render(report.gather(conn), today=date(2026, 3, 1))
    assert "</script><b>" not in html
    data = embedded(html)
    assert data["today"] == "2026-03-01"
    assert any(n["text"] == "</script><b>x</b> & more" for n in data["notes"])
    assert not re.search(r'<script[^>]+src=|<link[^>]+href="http', html)  # no network loads


def test_empty_database(db_path):
    html = report.render(report.gather(db.connect(db_path)), today=date(2026, 3, 1))
    assert embedded(html)["sessions"] == []


def test_cli_report(conn, db_path, tmp_path, capsys):
    out = tmp_path / "dash.html"
    assert main(["report", "--db", str(db_path), "--out", str(out), "--no-open"]) == 0
    assert out.exists() and "Training dashboard" in out.read_text(encoding="utf-8")
    assert "(3 workouts)" in capsys.readouterr().out


def test_polar_sessions_in_report(conn, tmp_path):
    from test_polar import ONE_ZONE
    from xlsxfixture import write_xlsx
    from garmindash import polar
    book = write_xlsx(tmp_path / "workouts 2006.xlsx", {"Jan": [
        ONE_ZONE, ["Mon Jan-2", 38, 118, 143, 36, 0.95, 524, 4.0, "R, lunges", "</script>"],
        ["Wed Feb-1"]]})
    polar.import_polar(conn, book)
    data = embedded(report.render(report.gather(conn), today=date(2026, 3, 1)))
    assert data["polar"] == [{"d": "2006-01-02", "min": 38, "avg": 118, "max": 143, "kcal": 524,
                              "int": 4.0, "act": "R, lunges", "tags": "run,weights",
                              "c": "</script>"}]
    assert len(data["sessions"]) == 3   # FitNotes sessions untouched
