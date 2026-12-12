import os
import time

from garmindash import db, update
from garmindash.cli import main
from test_fitnotes_backup import make_backup
from conftest import run_fit


def test_newest_backup_across_data_and_sources(tmp_path):
    data = tmp_path / "data"
    synced = tmp_path / "Google Drive" / "FitNotes"
    data.mkdir(); synced.mkdir(parents=True)
    old = make_backup(data / "FitNotes_Backup_old.fitnotes")
    new = make_backup(synced / "FitNotes_Backup_new.fitnotes")
    past = time.time() - 3600
    os.utime(old, (past, past))
    (data / "sources.txt").write_text(
        f"# extra folders\n\n\"{synced}\"\n{tmp_path / 'missing'}\n", encoding="utf-8")
    folders, warnings = update.source_folders(data)
    assert folders == [data, synced]
    assert len(warnings) == 1 and "missing" in warnings[0]
    assert update.newest_backup(folders) == new


def test_update_imports_backup_and_fit_then_builds(tmp_path, capsys):
    data = tmp_path / "data"
    (data / "fit").mkdir(parents=True)
    make_backup(data / "FitNotes_Backup.fitnotes")
    (data / "fit" / "run.fit").write_bytes(run_fit())
    dbp, out = str(tmp_path / "g.db"), tmp_path / "dash.html"
    args = ["update", "--db", dbp, "--data", str(data), "--out", str(out), "--no-open"]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "FitNotes_Backup.fitnotes: 5 added" in text
    assert "watch files: activities: 1 added" in text
    assert out.exists() and "dashboard: wrote" in text
    assert main(args) == 0  # second run: nothing new
    text = capsys.readouterr().out
    assert "0 added, 0 updated, 5 unchanged" in text and "activities: 0 added" in text
    conn = db.connect(dbp)
    assert conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0] == 5


def test_update_with_nothing_to_import_still_builds(tmp_path, capsys):
    out = tmp_path / "dash.html"
    assert main(["update", "--db", str(tmp_path / "g.db"), "--data", str(tmp_path / "nope"),
                 "--out", str(out), "--no-open"]) == 0
    text = capsys.readouterr().out
    assert "no .fitnotes backup found" in text and out.exists()


def test_update_imports_polar_folder(tmp_path, capsys):
    from test_polar import ONE_ZONE
    from xlsxfixture import write_xlsx
    data = tmp_path / "data"
    (data / "polar").mkdir(parents=True)
    write_xlsx(data / "polar" / "workouts 2006.xlsx",
               {"Jan": [ONE_ZONE, ["Mon Jan-2", 38, 118, 143, 36, 0.95, 524, 4.0, "R"]]})
    (data / "polar" / "~$workouts 2006.xlsx").write_bytes(b"excel lock file")
    args = ["update", "--db", str(tmp_path / "g.db"), "--data", str(data),
            "--out", str(tmp_path / "d.html"), "--no-open"]
    assert main(args) == 0
    assert "Polar log: workouts 2006.xlsx: 1 added" in capsys.readouterr().out
