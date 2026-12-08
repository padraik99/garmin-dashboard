"""Command line: python -m garmindash <command> ..."""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from garmindash import corrections, db, export, fit, fitnotes, polar, report, update

STATUS_MARK = {"used": "USED", "known": "known", "unrecognised": "FLAG",
               "skipped": "skip", "error": "ERROR"}


def _print_fit_result(res: fit.FitImportResult) -> None:
    print(f"activities: {res.added} added, {res.duplicates} already present, "
          f"{res.not_activity} non-activity FIT files skipped, {len(res.errors)} errors")
    for err in res.errors[:20]:
        print(f"  error: {err}")


def cmd_import_export(args) -> int:
    conn = db.connect(args.db)
    result = export.process_export(args.zip, conn)
    print(f"sleep: {result.sleep} nights read, daily: {result.daily} days read (new or updated)")
    _print_fit_result(result.activities)
    breathe = conn.execute("SELECT COUNT(*) FROM breathe_sessions").fetchone()[0]
    print(f"breathe_sessions in db: {breathe}")
    flagged = sum(1 for f in _walk(result.files) if f.status in ("unrecognised", "error"))
    if flagged:
        print(f"{flagged} files flagged; run `python -m garmindash inspect {args.zip}`")
    return 0


def cmd_import_fit(args) -> int:
    conn = db.connect(args.db)
    _print_fit_result(fit.import_fit_folder(conn, args.folder))
    return 0


def cmd_import_fitnotes(args) -> int:
    conn = db.connect(args.db)
    try:
        res = fitnotes.import_fitnotes(conn, args.file, args.date_format)
    except (fitnotes.FitNotesError, sqlite3.DatabaseError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"workouts: {res.added} added, {res.updated} updated, {res.unchanged} unchanged")
    for r in res.updated_rows[:20]:
        print(f"  updated: {r}")
    if res.missing_from_source:
        print(f"  {res.missing_from_source} sets in the db are no longer in this backup "
              "(deleted in FitNotes?); left in place")
    for unit, n in sorted(res.unknown_units.items()):
        print(f"  {n} sets have distance in an unmapped unit, stored as '{unit}'; "
              "check one in FitNotes and add the code to DISTANCE_UNITS in garmindash/fitnotes.py")
    return 0


def print_polar_result(res: polar.PolarResult) -> None:
    print(f"{res.file}: {res.added} added, {res.updated} updated, {res.unchanged} unchanged")
    for sh in res.sheets:
        if sh.status == "used":
            line = f"  {sh.name}: {sh.year}, {sh.sessions} workouts"
            if sh.notes:
                line += f" + {sh.notes} note-only day{'s' if sh.notes != 1 else ''}"
            if sh.off_month:
                line += f", {sh.off_month} rows from another month skipped (template copy?)"
            if sh.weekday_mismatch:
                line += f", {sh.weekday_mismatch} dates whose weekday doesn't fit {sh.year}"
        else:
            line = f"  {sh.name}: skipped ({sh.detail})"
        print(line)


def cmd_import_polar(args) -> int:
    conn = db.connect(args.db)
    target = Path(args.path)
    files = polar.polar_files(target) if target.is_dir() else [target]
    if not files:
        print(f"no .xlsx files in {target}")
        return 1
    try:
        for f in files:
            print_polar_result(polar.import_polar(conn, f))
    except (polar.PolarError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _walk(reports):
    for r in reports:
        yield r
        yield from _walk(r.children)


def cmd_inspect(args) -> int:
    result = export.process_export(args.zip, conn=None)
    for rep in result.files:
        _print_report(rep, 0, args.all)
    print()
    print(f"would import: {result.sleep} sleep nights, {result.daily} daily rows, "
          f"{result.activities.added} activity FIT files")
    flagged = [r for r in _walk(result.files) if r.status in ("unrecognised", "error")]
    print(f"flagged: {len(flagged)}")
    return 0


def _print_report(rep, depth, show_all) -> None:
    pad = "    " * depth
    line = f"{pad}[{STATUS_MARK.get(rep.status, rep.status):5}] {rep.path}"
    if rep.detail:
        line += f"  -- {rep.detail}"
    print(line)
    if rep.children:
        shown = rep.children if show_all else [
            c for c in rep.children if c.status in ("unrecognised", "error")]
        for child in shown:
            _print_report(child, depth + 1, show_all)
        hidden = len(rep.children) - len(shown)
        if hidden:
            print(f"{pad}    ... {hidden} more entries not flagged (use --all to list)")


def _fmt_set(r) -> str:
    parts = [f"set {r['set_number']}"]
    if r["weight"] is not None:
        parts.append(f"{r['weight']:g} {r['weight_unit'] or ''}".strip())
    if r["reps"] is not None:
        parts.append(f"x{r['reps']}")
    if r["distance"] is not None:
        parts.append(f"{r['distance']:g} {r['distance_unit'] or ''}".strip())
    if r["time_seconds"] is not None:
        parts.append(f"{r['time_seconds']}s")
    if r["comment"]:
        parts.append(repr(r["comment"]))
    return "  ".join(parts)


def cmd_correct_workout(args) -> int:
    conn = db.connect(args.db)
    try:
        date = corrections.parse_day(args.date)
        if args.set is None:
            rows = corrections.sets_for(conn, date, args.exercise)
            if not rows:
                print(f"no sets of {args.exercise!r} on {date}")
                return 1
            print(f"{rows[0]['exercise']} on {date}:")
            for r in rows:
                print(f"  {_fmt_set(r)}")
            return 0
        if not args.changes:
            raise corrections.CorrectionError("give at least one field=value, "
                                              "e.g. distance_unit=mi")
        changes = dict(corrections.parse_assignment(c) for c in args.changes)
        before, after = corrections.add(conn, date, args.exercise, args.set, changes, args.note)
    except corrections.CorrectionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for name in after:
        print(f"{name}: {before[name]!r} -> {after[name]!r}")
    print("saved; it will be re-applied on future backup imports")
    return 0


def cmd_report(args) -> int:
    conn = db.connect(args.db)
    out = report.build(conn, args.out)
    n = conn.execute("SELECT COUNT(DISTINCT date) FROM workouts").fetchone()[0]
    print(f"wrote {out} ({n} workouts)")
    if not args.no_open:
        import webbrowser
        webbrowser.open(out.resolve().as_uri())
    return 0


def cmd_update(args) -> int:
    conn = db.connect(args.db)
    try:
        res = update.run(conn, args.data, args.out)
    except (fitnotes.FitNotesError, polar.PolarError, sqlite3.DatabaseError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for w in res.warnings:
        print(f"warning: {w}")
    if res.backup is None:
        print(f"FitNotes: no .fitnotes backup found in {args.data} (or sources.txt folders)")
    else:
        w = res.workouts
        print(f"FitNotes: {res.backup.name}: {w.added} added, {w.updated} updated, "
              f"{w.unchanged} unchanged")
    if res.fit is not None:
        print("watch files: ", end="")
        _print_fit_result(res.fit)
    for pr in res.polar:
        print("Polar log: ", end="")
        print_polar_result(pr)
    n = conn.execute("SELECT COUNT(DISTINCT date) FROM workouts").fetchone()[0]
    print(f"dashboard: wrote {res.report} ({n} workouts)")
    if not args.no_open:
        import webbrowser
        webbrowser.open(res.report.resolve().as_uri())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m garmindash",
                                description="Import Garmin and FitNotes data into SQLite.")
    sub = p.add_subparsers(dest="command", required=True)

    def with_db(sp):
        sp.add_argument("--db", default="garmin.db", help="SQLite file (default: garmin.db)")
        return sp

    sp = with_db(sub.add_parser("import-export", help="import a Garmin Connect export ZIP"))
    sp.add_argument("zip")
    sp.set_defaults(func=cmd_import_export)

    sp = with_db(sub.add_parser("import-fit", help="import activity FIT files from a folder"))
    sp.add_argument("folder")
    sp.set_defaults(func=cmd_import_fit)

    sp = with_db(sub.add_parser("import-fitnotes", help="import a FitNotes .fitnotes backup or CSV export"))
    sp.add_argument("file", help=".fitnotes backup or .csv export")
    sp.add_argument("--date-format", default=None,
                    help="CSV only: strptime format if dates are not YYYY-MM-DD, e.g. %%d/%%m/%%Y")
    sp.set_defaults(func=cmd_import_fitnotes)

    sp = with_db(sub.add_parser(
        "import-polar", help="import old Polar log spreadsheets (.xlsx, one tab per month)"))
    sp.add_argument("path", help=".xlsx file, or a folder of them")
    sp.set_defaults(func=cmd_import_polar)

    sp = with_db(sub.add_parser(
        "correct-workout", help="fix a FitNotes set that can't be edited in the app",
        description="Without SET, list that day's sets for the exercise. With SET and "
                    "field=value pairs, save a correction that survives re-imports. "
                    f"Fields: {', '.join(corrections.FIELDS)}. 'field=' sets it empty."))
    sp.add_argument("date", help="YYYY-MM-DD or M-D-YYYY")
    sp.add_argument("exercise", help='exercise name, quoted, e.g. "Running (Outdoor)"')
    sp.add_argument("set", nargs="?", type=int, help="set number shown by the listing")
    sp.add_argument("changes", nargs="*", metavar="field=value")
    sp.add_argument("--note", help="why (stored with the correction)")
    sp.set_defaults(func=cmd_correct_workout)

    sp = with_db(sub.add_parser("report", help="build dashboard.html and open it"))
    sp.add_argument("--out", default="dashboard.html", help="output file (default: dashboard.html)")
    sp.add_argument("--no-open", action="store_true", help="don't open it in the browser")
    sp.set_defaults(func=cmd_report)

    sp = with_db(sub.add_parser(
        "update", help="import the newest FitNotes backup and watch files, then rebuild the dashboard"))
    sp.add_argument("--data", default="data", help="folder to look in (default: data)")
    sp.add_argument("--out", default="dashboard.html", help="dashboard file (default: dashboard.html)")
    sp.add_argument("--no-open", action="store_true", help="don't open it in the browser")
    sp.set_defaults(func=cmd_update)

    sp = sub.add_parser("inspect", help="list an export's files and flag unknown ones")
    sp.add_argument("zip")
    sp.add_argument("--all", action="store_true", help="also list every file inside upload zips")
    sp.set_defaults(func=cmd_inspect)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
