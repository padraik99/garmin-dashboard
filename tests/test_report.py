import json
import math
import re
from datetime import date, timedelta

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


# ---- HRV

def add_breathe(conn, local, pre, post=None, hr_pre=60.0, hr_post=56.0, clean_pre=95, clean_post=95,
                pattern="resonance"):
    cur = conn.execute(
        "INSERT INTO activities (start_utc, start_local, sport, sub_sport) VALUES (?, ?, 'meditation', 'breathing')",
        (local + "Z", local))
    extra = json.dumps({"clean_pct_pre": clean_pre, "clean_pct_post": clean_post})
    conn.execute(
        "INSERT INTO breathe_sessions (activity_id, start_utc, pattern, minutes, breaths, hr_pre, hr_post, "
        "rmssd_pre, rmssd_post, extra_json) VALUES (?, ?, ?, 10, 60, ?, ?, ?, ?, ?)",
        (cur.lastrowid, local + "Z", pattern, hr_pre, hr_post, pre, post, extra))


def test_hrv_empty(db_path):
    data = report.hrv_model(db.connect(db_path), today=date(2026, 3, 1))
    assert data["sessions"] == [] and data["trend"] == [] and data["effect"] is None


def test_hrv_rolling_average_is_geometric_and_needs_three(db_path):
    c = db.connect(db_path)
    add_breathe(c, "2026-03-01T21:00:00", 40)
    add_breathe(c, "2026-03-02T21:00:00", 90)
    add_breathe(c, "2026-03-03T21:00:00", 60)
    c.commit()
    trend = report.hrv_model(c, today=date(2026, 3, 3))["trend"]
    assert [p["d"] for p in trend] == ["2026-03-01", "2026-03-02", "2026-03-03"]
    assert trend[1]["avg7"] is None and trend[1]["n7"] == 2
    # mean of logs, back-transformed: (40*90*60)^(1/3) = 60.0, not the arithmetic 63.3
    assert trend[2]["avg7"] == pytest.approx(60.0, abs=0.05)
    assert trend[2]["hr7"] == 60.0
    assert trend[2]["base"] is None and trend[2]["status"] is None  # under 14 readings


def test_hrv_skips_doubtful_and_keeps_first_reading_per_day(db_path):
    c = db.connect(db_path)
    add_breathe(c, "2026-03-01T07:00:00", 30, clean_pre=60)    # under 80% clean: left out
    add_breathe(c, "2026-03-01T21:00:00", 50)                  # first usable that day
    add_breathe(c, "2026-03-01T22:00:00", 80)                  # second session, already relaxed
    add_breathe(c, "2026-03-02T21:00:00", None)                # no RMSSD at all
    c.commit()
    data = report.hrv_model(c, today=date(2026, 3, 2))
    assert [s["okPre"] for s in data["sessions"]] == [False, True, True, False]
    assert data["sessions"][0]["cleanPre"] == 60
    assert [(p["d"], p["v"]) for p in data["trend"]] == [("2026-03-01", 50.0), ("2026-03-02", None)]


def test_hrv_baseline_band_and_status(db_path):
    c = db.connect(db_path)
    # 20 days alternating 50/60 ms, then a week at 35 ms
    for i in range(20):
        add_breathe(c, (date(2026, 1, 1) + timedelta(days=i)).isoformat() + "T21:00:00", 50 if i % 2 else 60)
    for i in range(20, 27):
        add_breathe(c, (date(2026, 1, 1) + timedelta(days=i)).isoformat() + "T21:00:00", 35)
    c.commit()
    trend = report.hrv_model(c, today=date(2026, 1, 27))["trend"]
    day20 = trend[19]
    assert day20["status"] == "normal" and day20["lo"] < day20["avg7"] < day20["hi"]
    assert day20["base"] == pytest.approx(math.sqrt(50 * 60), abs=0.1)
    assert trend[-1]["status"] == "below" and trend[-1]["avg7"] == pytest.approx(35.0, abs=0.05)


def test_hrv_trend_runs_to_today_and_goes_stale(db_path):
    c = db.connect(db_path)
    for i in range(3):
        add_breathe(c, f"2026-03-0{i + 1}T21:00:00", 50)
    c.commit()
    trend = report.hrv_model(c, today=date(2026, 3, 12))["trend"]
    assert trend[-1]["d"] == "2026-03-12"
    assert trend[-1]["avg7"] is None and trend[2]["avg7"] == 50.0


def test_hrv_session_effect_is_median_ratio(db_path):
    c = db.connect(db_path)
    add_breathe(c, "2026-03-01T21:00:00", 40, post=60)   # +50%
    add_breathe(c, "2026-03-02T21:00:00", 50, post=55)   # +10%
    add_breathe(c, "2026-03-03T21:00:00", 50, post=45)   # -10%
    add_breathe(c, "2026-03-04T21:00:00", 50, post=99, clean_post=50)  # doubtful: excluded
    c.commit()
    assert report.hrv_model(c, today=date(2026, 3, 4))["effect"] == {"pct": 10, "n": 3}


def test_hrv_uses_local_date(db_path):
    c = db.connect(db_path)
    cur = c.execute("INSERT INTO activities (start_utc, start_local, sport) VALUES "
                    "('2026-03-02T03:30:00Z', '2026-03-01T21:30:00', 'meditation')")
    c.execute("INSERT INTO breathe_sessions (activity_id, start_utc, rmssd_pre) VALUES (?, '2026-03-02T03:30:00Z', 45)",
              (cur.lastrowid,))
    c.commit()
    data = report.hrv_model(c, today=date(2026, 3, 1))
    assert data["sessions"][0]["d"] == "2026-03-01" and data["sessions"][0]["cleanPre"] is None
    assert data["sessions"][0]["okPre"]   # no clean % recorded: trusted


def test_report_embeds_hrv(conn):
    add_breathe(conn, "2026-02-20T21:00:00", 48, post=62)
    conn.commit()
    data = embedded(report.render(report.gather(conn, date(2026, 3, 1)), today=date(2026, 3, 1)))
    assert data["hrv"]["sessions"][0]["pre"] == 48.0
    assert data["hrv"]["trend"][-1]["d"] == "2026-03-01"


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
