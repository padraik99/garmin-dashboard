# garmin-dashboard

Personal dashboard for a Garmin Venu 2: sleep, resting HR, stress, Body
Battery, steps, activities, sessions from a custom Breathe Connect IQ app, and
gym workouts from FitNotes. The import commands load everything into one
SQLite file (`garmin.db`), and `report` turns that into a dashboard page. The
dashboard currently covers FitNotes workouts; Garmin sections come once the
account export has been imported.

No Garmin Connect API is used. Data comes from:

1. one Garmin Connect account export ("Export your data") for the full history,
2. activity FIT files copied off the watch over USB for ongoing top-ups,
3. FitNotes backups (or CSV exports) for gym sessions.

## Setup

Python 3.11 or newer.

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

(`source .venv/bin/activate` on macOS/Linux.)

```bash
pip install -e ".[dev]"
```

```bash
python -m pytest
```

Keep personal files in `data/` (git-ignored, as are `*.db`, `*.zip`, `*.fit`
and `*.csv` outside `tests/`).

## Everyday use

After the one-time setup, refreshing the dashboard is one step:
**double-click `update.bat`** in the project folder. It:

1. imports the newest FitNotes backup (`*.fitnotes`) it finds in `data\`, and
   in any extra folders listed in `data\sources.txt`,
2. imports activity FIT files you've copied into `data\fit\`,
3. imports old Polar log spreadsheets (`*.xlsx`) in `data\polar\`,
4. rebuilds `dashboard.html` and opens it.

Running it with nothing new changes nothing, since every import skips what's
already in the database. The same thing from PowerShell is
`.venv\Scripts\python.exe -m garmindash update`.

**Skipping the copy step.** If FitNotes saves its backups to a cloud folder
that syncs to this PC (for example Google Drive for desktop), list that folder
in `data\sources.txt`, one folder per line, e.g.

```
G:\My Drive\FitNotes
```

Then a new backup from the phone shows up on its own, and `update.bat` picks
the newest one. `data\` is git-ignored, so the paths stay private.

**Watch files.** Copy the files from the watch's `GARMIN\Activity` folder into
`data\fit\` with File Explorer. The Venu 2 may show up under This PC as a
device rather than a drive letter, which is why this step is a manual copy.

**On a schedule.** `update.bat quiet` does the same without opening the browser
or waiting for a key press, so Windows Task Scheduler can run it daily: Create
Basic Task → Daily → Start a program → `update.bat`, add argument `quiet`,
and set "Start in" to the project folder.

## Commands

Every import command takes `--db PATH` (default `garmin.db` in the current
folder) and creates the tables on first use. All imports are safe to re-run.

### `inspect <zip>` — run this first on a new export

```bash
python -m garmindash inspect data/garmin_export.zip
```

Dry run: reads the export without touching any database and prints one line
per file:

| Mark    | Meaning |
|---------|---------|
| `USED`  | importer read it (with how many records parsed) |
| `known` | a Garmin file the importer deliberately ignores for now |
| `FLAG`  | unrecognised JSON (top-level keys shown), a FIT file that isn't an activity (file type and message counts shown), or a recognised file name whose records didn't parse |
| `ERROR` | invalid JSON / corrupt FIT / bad zip |
| `skip`  | anything else |

Inside `UploadedFiles_*.zip` only flagged entries are listed; add `--all` to
list every FIT file with its sport, start time and whether it carries Breathe
fields. A `FLAG` line is the signal to adjust the matching rules in
`garmindash/export.py`.

### `import-export <zip>`

```bash
python -m garmindash import-export data/garmin_export.zip
```

Files are matched by name anywhere in the archive (case-insensitive):

| Pattern | Goes to |
|---------|---------|
| `*sleepData*.json` (usually `DI_CONNECT/DI-Connect-Wellness/`) | `sleep` |
| `UDSFile_*.json` (usually `DI_CONNECT/DI-Connect-Aggregator/`) | `daily` |
| `UploadedFiles_*.zip` (usually `DI_CONNECT/DI-Connect-Uploaded-Files/`) — every `.fit` inside | `activities`, `breathe_sessions` |
| any loose `*.fit` | `activities`, `breathe_sessions` |

Sleep and daily rows are upserted by date; a later or overlapping file fills
in or overwrites values but never replaces a value with NULL. Activities are
deduplicated (see below). Each field is looked up under several candidate key
names because Garmin's JSON has changed over the years.

### `import-fit <folder>`

```bash
python -m garmindash import-fit data\watch
```

**Getting the files off a Venu 2.** The Venu 2 connects over USB as a media
device (MTP), not a drive, so it has no `E:\` letter and Python can't read it
in place. Copy the files first:

1. Plug the watch into the PC. It shows under **This PC** as **Venu 2**.
2. Open **Venu 2 → Internal Storage → GARMIN → Activity**.
3. Select all the `.fit` files and copy them into `data\watch\` in this
   project folder (create it the first time). Re-copying everything each
   time is fine: duplicates are skipped on import.
4. Run the command above, then `python -m garmindash report`.

A single activity can also come from Garmin Connect on the web: open the
activity, then the gear menu, **Export Original**. That downloads a zip with
the original FIT file; unzip it into `data\watch\`.

Imports every `*.fit` under the folder, recursively. Pointing it at the whole
`GARMIN` folder is fine: non-activity FIT files (monitoring, settings, sleep)
are counted and skipped, corrupt files are reported and skipped.

Deduplication: an activity is skipped if the same file (SHA-256) or an
activity with the same start time and sport is already in the database. So
the watch copy and the export copy of one run produce one row, in either
import order; if the watch copy came first, the export fills in its Garmin
Connect activity ID.

Note: USB top-ups only cover **activities**. Sleep, stress, Body Battery and
daily summaries live in the watch's monitoring/sleep FIT files, whose format is
largely undocumented; those tables only grow with a fresh account export.

### `import-fitnotes <file>`

```bash
python -m garmindash import-fitnotes data/FitNotes_Backup_2026_05_01_20_15_51.fitnotes
```

Takes either FitNotes file; the type is detected from the content, not the
extension.

**`.fitnotes` backup (preferred).** This is a SQLite database. It's opened
read-only and never modified. Sets come from `training_log`, joined to
`exercise` and `Category` for names. Each set keeps FitNotes' own id
(`fitnotes_id`), so re-importing a newer backup adds new sets and updates
edited ones exactly. Sets deleted in FitNotes are counted and reported but
left in the database. Zero reps, distance or duration are stored as NULL;
zero weight is kept (bodyweight exercises).

FitNotes always stores weight in kg (`metric_weight`). When the app is set to
pounds (`settings.metric = 0`), weights are converted back with FitNotes' own
factor, 2.20462, which restores exactly what you typed (29.4835… kg → 65 lb).
Otherwise they stay kg. A set's comments are the `Comment` rows whose
`owner_id` is the set's id (owner type 1); several comments on one set are
joined with line breaks. In practice these are notes on how an exercise was
done that day (bands, slow descent), stored on whichever set's comment
bubble was tapped, so the dashboard should show them per exercise per day
rather than per set.

**CSV spreadsheet export.** Columns are matched by header name, so order and
missing columns don't matter. Only `Date` and `Exercise` are required.
Recognised headers (case-insensitive): `Date`, `Exercise`, `Category`,
`Weight (kgs)` / `Weight (lbs)` / `Weight` + `Weight Unit`, `Reps`,
`Distance`, `Distance Unit`, `Time` (`h:mm:ss`, `mm:ss` or seconds),
`Comment`/`Notes`. Dates must be `YYYY-MM-DD` unless you pass e.g.
`--date-format %d/%m/%Y`. CSV rows have no id, so each set is keyed by
(date, exercise, set number), where set number is its position among that
day's rows for that exercise.

Mixing the two is safe. A later backup import takes over matching CSV rows
instead of duplicating them, and a CSV import never overwrites rows that came
from a backup.

### `import-polar <file or folder>`

For the hand-kept Polar logs from 2006–2008: Google Sheets with one tab per
month and one row per day. Download each one from Google Sheets with
File → Download → Microsoft Excel (.xlsx), save it in `data\polar\`, then:

```bash
python -m garmindash import-polar data/polar
```

(`update.bat` also does this on every run.) It prints, for each tab, the year
it settled on and how many workouts it read, so you can check them against
the sheet. How it reads the sheets:

- **Years.** The dates are typed without a year ("Mon Jan-2"), so the year
  comes from the weekday: the year nearest the one in the file name
  (`workouts 2006` → 2006, `wrkts 08` → 2008) in which that date falls on that
  weekday. Each tab is worked out separately, so a leftover 2007 tab in the
  2008 file comes out as 2007. A file with no year in its name and no
  weekdays in its dates is refused; put the year in the file name. Real date
  cells are used as they are.
- **Template copies.** Rows dated in a different month from their tab (a
  "July" tab still showing Jun-1…Jun-30) are skipped and counted.
- **Tabs that aren't months** (body-fat calculator, notes) are skipped.
- **Columns** are found by their header, since they move between months. The
  early single "In Zone" figure goes in `in_zone_min`; the later five zone
  columns go in `zone1_min`…`zone5_min`.
- **Every day with anything written in it is kept**, but only days with
  minutes, heart rate or calories count as workouts. Days with only a remark
  ("sick", "sprained ankle", a body-fat reading) are stored as notes and
  listed in the dashboard's data table.
- **Activity codes** become tags for the dashboard: R → run, KB → kickboxing,
  JJ/BJJ → jiu-jitsu, LW → weights, T → tennis, IT → intervals, MB →
  medicine ball, plus grappling, elliptical, bag work, shadowboxing,
  skipping, rowing, cycling, hiking and physio by name. Warm-ups ("wup"),
  stray set or score fragments ("x 2 (37s)", "4-6") and "unknown" are
  ignored. Anything else, such as TB, is tagged `other`. The activity text is
  always kept exactly as typed.

Re-importing is safe: one row per date, and changed rows are updated.

### `correct-workout <date> <exercise> [set field=value ...]`

For FitNotes sets you can't fix in the app. List a day's sets for an exercise
to see the set numbers:

```bash
python -m garmindash correct-workout 4-21-2026 "Running (Outdoor)"
```

Then correct one:

```bash
python -m garmindash correct-workout 4-21-2026 "Running (Outdoor)" 1 distance_unit=mi --note "logged as m by mistake"
```

Dates are `YYYY-MM-DD` or `M-D-YYYY`, and exercise names ignore case. The
fields you can correct are `category`, `weight`, `weight_unit`, `reps`,
`distance`, `distance_unit`, `time_seconds` and `comment`; `field=` empties
one. Corrections are stored in `workout_corrections` and re-applied on every
later backup import, so a newer backup never undoes them. To change one, run
the command again with the new value. Only sets imported from a `.fitnotes`
backup can be corrected, because CSV rows have no stable id.

### `update`

```bash
python -m garmindash update
```

What `update.bat` runs: the newest `.fitnotes` backup from `data/` and the
folders in `data/sources.txt`, then FIT files in `data/fit/`, then Polar
spreadsheets in `data/polar/`, then `report`.
`--data DIR` looks somewhere other than `data/`, `--out FILE` and
`--no-open` work as for `report`.

### `report`

```bash
python -m garmindash report
```

Writes `dashboard.html` next to `garmin.db` and opens it in your browser.
Re-run it after any import to refresh the page. `--out FILE` writes somewhere
else and `--no-open` skips the browser. The page is one self-contained file:
the charts are drawn by code inside it, nothing loads from the internet, and
`dashboard*.html` is git-ignored because it contains your data.

What it shows, with a time-range switch (all time, 2 years, 1 year,
6 months) that applies to everything:

- **HRV from Breathe sessions:** tiles for the 7-day HRV average, whether it
  is inside your normal range, heart rate before sessions (7-day), the typical
  change from before to after a session, and the last reading. Then the HRV
  trend chart and a before/after chart per session. See
  [Reading your HRV](#reading-your-hrv).
- **Summary tiles:** workouts and sets in the range, workouts in the last 12
  weeks against the 12 weeks before, and the date of the last workout.
- **Workouts per week:** days trained per week, averaged over 4 weeks.
- **Weekly volume:** weight × reps in lb per week, averaged over 4 weeks.
  Bodyweight and cardio sets have no weight, so they add nothing here.
- **Main lifts:** the 6 weighted exercises you've done on the most days. Each
  point is that session's best estimated 1-rep max (Epley formula,
  weight × (1 + reps/30), from sets of 12 reps or fewer). Lines break across
  gaps of more than 60 days.
- **Training mix:** sets per month for your 5–6 biggest categories, on a
  shared scale.
- **Exercise notes:** your FitNotes comments, newest first.
- **Polar log** (once imported): total minutes per month for the 2006–2008
  logs, then minutes per month by activity for the days that name one (most
  of 2008 doesn't), and every day, notes included, in the data table. It covers its own
  years, so the range switch doesn't apply to it.

Every chart has a "Show data table" link with the numbers behind it, and
hovering a chart shows the values at that point. Light and dark mode follow
your system setting.

## Reading your HRV

**What the number is.** RMSSD is the typical change, in milliseconds, from one
heartbeat's gap to the next. Your vagus nerve (the "rest and digest" brake)
makes those small beat-to-beat adjustments, so more variation means more brake
on and a more recovered system. Higher is better *for you*; between people it
means little. Age, genes and fitness spread healthy adults from about 20 ms
to over 100 ms, so there is no good score to aim for.

**What feeds the trend.** Only the 60 s "sit still" window before each
session, one reading per day (the first usable one). The "after" window
follows paced slow breathing, which raises RMSSD for a while, so it shows what
the session did and is charted separately. Readings with under 80% clean beats
are left out; readings with no clean % (older app versions) are kept.

**The model.**

- Averages are taken on ln(RMSSD) and turned back into ms for display. RMSSD
  is skewed (a good day jumps further up than a bad day drops), and the log
  evens that out. This is the convention in the research below.
- **7-day average:** needs at least 3 readings in the last 7 days.
- **Normal range:** your average over the last 60 days ± 0.5 standard
  deviations of the daily readings, once there are 14 of them. Half an SD is a
  common "smallest worthwhile change" in HRV monitoring (Plews, Buchheit):
  movement inside it is treated as noise.
- **Status:** where the 7-day average sits against that range.

**How to use it.** Think of it as a fuel gauge, not a speedometer: look at
where the 7-day line sits against your band, not at any single dot. A dip
below the band for a few days after hard training, a bad night, alcohol or
illness is the system doing its job. Several days below it, especially with
heart rate before sessions also up, is the classic signal to ease off. A
7-day average that climbs over weeks of steady training usually means you are
adapting well.

**Your setup.** A chest strap gives clean beat-to-beat timing, so the 80%
filter will rarely bite. Evening readings carry the whole day (food, caffeine,
training, stress) and swing more than morning ones. Keep the timing and
posture the same each night and the trend stays fair.

**Sources.** Plews et al. 2012, *Eur J Appl Physiol* 112:3729 and 2013,
*Sports Med* 43:773 (ln RMSSD, rolling averages, individual bands);
Buchheit 2014, *Front Physiol* 5:73 (monitoring with HRV); Esco & Flatt 2014,
*J Sports Sci Med* 13:535 (ultra-short RMSSD windows); Shaffer & Ginsberg
2017, *Front Public Health* 5:258 (HRV metrics and norms); Laborde et al.
2017, *Front Psychol* 8:213 (breathing and vagal tone).

## Tables

All timestamps ending `_utc` are ISO 8601 UTC with a `Z` suffix
(`2026-09-01T11:00:00Z`). Dates are `YYYY-MM-DD`.

### `sleep` (key: `night_date`)

| Column | Notes |
|--------|-------|
| `night_date` | Garmin's `calendarDate`: the date you woke up |
| `start_utc`, `end_utc` | sleep window |
| `total_sleep_seconds` | deep + light + REM (awake excluded), unless Garmin gives a total |
| `deep_seconds`, `light_seconds`, `rem_seconds`, `awake_seconds` | stage totals |
| `source_file` | export file it came from |

### `daily` (key: `date`)

| Column | Notes |
|--------|-------|
| `resting_hr` | bpm |
| `avg_stress`, `max_stress` | whole-day ("TOTAL") values, 0–100; Garmin's -1/-2 "no data" stored as NULL |
| `body_battery_high`, `body_battery_low` | day's highest / lowest |
| `body_battery_charged`, `body_battery_drained` | day's totals |
| `steps` | |
| `source_file` | |

### `activities` (key: `id`; unique: `(start_utc, sport)` and `file_sha256`)

| Column | Notes |
|--------|-------|
| `id` | local row id |
| `garmin_activity_id` | Connect activity ID from the export file name, if known |
| `start_utc` | session start |
| `start_local` | watch wall-clock start (no offset), from the FIT `activity.local_timestamp` |
| `sport`, `sub_sport` | FIT enum names, e.g. `running`/`generic`, `meditation`/`breathing` |
| `duration_seconds` | timer time (excludes pauses) |
| `elapsed_seconds` | wall time including pauses |
| `distance_m` | metres |
| `avg_hr`, `max_hr`, `calories` | |
| `source_file`, `file_sha256` | where it came from |

Only the first session of a multi-sport activity is stored.

### `breathe_sessions` (key: `activity_id` → `activities.id`)

Created for any activity whose FIT session (or, failing that, lap) message
carries Connect IQ developer fields with these names. Names are matched
ignoring case and separators, so `HR Pre` also maps to `hr_pre`.

| Column | Type | |
|--------|------|-|
| `start_utc` | text | same as the activity |
| `pattern` | text | breathing pattern |
| `minutes` | int | |
| `breaths` | int | |
| `hr_pre`, `hr_post` | real | heart rate before / after |
| `rmssd_pre`, `rmssd_post` | real | HRV (RMSSD, ms) before / after |
| `extra_json` | text | any other developer fields, verbatim (the watch app's `clean_pct_pre` / `clean_pct_post` land here and are read by `report`) |

The Venu 2 has no overnight HRV Status, so these RMSSD readings are the HRV
series for the dashboard.

### `workouts` (key: `id`; unique: `fitnotes_id`, and `(date, exercise, set_number)` for CSV rows)

| Column | Notes |
|--------|-------|
| `fitnotes_id` | `training_log._id` from a backup; NULL for CSV-only rows |
| `date`, `exercise`, `set_number`, `category` | |
| `weight`, `weight_unit` | backup: `lb` if the app is set to pounds, else `kg`; CSV: as logged, `kg` or `lb` (no conversion) |
| `reps` | |
| `distance`, `distance_unit` | as typed in FitNotes. Backup unit codes: 2 = `m`, 5 = `mi`; any other code is stored as `fitnotes_unit_<code>` and reported on import |
| `time_seconds` | |
| `comment` | |

### `workout_corrections` (key: `(fitnotes_id, field)`)

Manual fixes from `correct-workout`: `fitnotes_id`, `field`, `value`, `note`.

### `polar_sessions` (key: `date`)

| column | |
|---|---|
| `minutes`, `avg_hr`, `max_hr`, `kcal` | |
| `zone1_min` … `zone5_min` | minutes per heart-rate zone (sheets from mid-2006 on) |
| `in_zone_min`, `in_zone_pct` | the earlier single target-zone figure |
| `intensity` | your own effort rating; `intensity_text` when it wasn't a number (e.g. `1-4`) |
| `activity` | as typed, e.g. `wup, R=2, LW, bagwork` |
| `tags` | derived from `activity`, e.g. `run,weights,bag work` |
| `comments`, `source_file`, `sheet` | |

## Tests

`python -m pytest`. Fixtures are synthetic and generated at test time:
`tests/fitwriter.py` is a small FIT encoder (written from the FIT protocol
spec, including developer fields), and `tests/conftest.py` builds a fake
export ZIP, fake FitNotes CSVs and a fake `.fitnotes` backup
with the app's table layout, and `tests/xlsxfixture.py` writes small `.xlsx`
files laid out like the Polar log sheets. No real personal data is in this repo.
