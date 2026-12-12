"""One-step refresh: import whatever is new, then rebuild the dashboard.

Looks for the newest FitNotes backup (*.fitnotes) in the data folder and in
any extra folders listed in data/sources.txt, imports activity FIT files
from data/fit/ and old Polar log spreadsheets from data/polar/, and rebuilds
dashboard.html. Every import is idempotent, so running it with nothing new
changes nothing.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from garmindash import fit, fitnotes, polar, report


@dataclass
class UpdateResult:
    backup: Path | None = None
    workouts: fitnotes.FitNotesResult | None = None
    fit: fit.FitImportResult | None = None
    polar: list[polar.PolarResult] = field(default_factory=list)
    report: Path | None = None
    warnings: list[str] = field(default_factory=list)


def source_folders(data_dir: Path) -> tuple[list[Path], list[str]]:
    """data_dir plus the folders listed in data_dir/sources.txt (one per line,
    # for comments, %VARS% / ~ expanded). Missing folders become warnings."""
    folders, warnings = [data_dir], []
    listing = data_dir / "sources.txt"
    if listing.exists():
        for line in listing.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip().strip('"')
            if not line or line.startswith("#"):
                continue
            folder = Path(os.path.expanduser(os.path.expandvars(line)))
            if folder.is_dir():
                folders.append(folder)
            else:
                warnings.append(f"sources.txt: folder not found: {line}")
    return folders, warnings


def newest_backup(folders: list[Path]) -> Path | None:
    found = [p for folder in folders for p in folder.glob("*.fitnotes") if p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def run(conn: sqlite3.Connection, data_dir: str | Path, out: str | Path) -> UpdateResult:
    data_dir = Path(data_dir)
    res = UpdateResult()
    if not data_dir.is_dir():
        res.warnings.append(f"no {data_dir} folder; nothing to import")
        folders = []
    else:
        folders, res.warnings = source_folders(data_dir)
    res.backup = newest_backup(folders)
    if res.backup is not None:
        res.workouts = fitnotes.import_fitnotes(conn, res.backup)
    fit_dir = data_dir / "fit"
    if fit_dir.is_dir():
        res.fit = fit.import_fit_folder(conn, fit_dir)
    polar_dir = data_dir / "polar"
    if polar_dir.is_dir():
        res.polar = [polar.import_polar(conn, f) for f in polar.polar_files(polar_dir)]
    res.report = report.build(conn, out)
    return res
