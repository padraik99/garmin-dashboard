"""Build a single self-contained dashboard.html from garmin.db.

Python does the aggregation; the page draws its own SVG charts with a little
inline JavaScript. Nothing is fetched from the network, so the file works
offline and the data never leaves the machine.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path

LB_PER_KG = 2.20462  # FitNotes' own factor; keeps converted backups exact
MAX_E1RM_REPS = 12   # Epley gets unreliable past ~12 reps
TOP_LIFTS = 6

# HRV model (see README, "Reading your HRV"). All averaging is done on
# ln(RMSSD), the convention in the HRV-monitoring literature, because RMSSD is
# right-skewed; values are turned back into ms only for display.
HRV_MIN_CLEAN = 80     # % clean differences below which a reading is left out
HRV_WEEK_DAYS = 7      # rolling-average window
HRV_WEEK_MIN = 3       # readings needed in that window
HRV_BASE_DAYS = 60     # baseline window
HRV_BASE_MIN = 14      # readings needed for a baseline
HRV_BAND_SD = 0.5      # normal range = baseline mean ± this many SDs (in ln units)


def _lb(weight, unit):
    if weight is None:
        return None
    return weight * LB_PER_KG if unit == "kg" else weight


def e1rm(weight_lb: float, reps: int) -> float | None:
    """Epley estimated one-rep max; None outside the reliable rep range."""
    if not weight_lb or not reps or reps < 1 or reps > MAX_E1RM_REPS:
        return None
    return weight_lb if reps == 1 else weight_lb * (1 + reps / 30)


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _clean_pcts(extra_json: str | None) -> tuple:
    """clean_pct_pre / clean_pct_post from the developer fields kept verbatim."""
    try:
        extra = json.loads(extra_json) if extra_json else {}
    except ValueError:
        extra = {}
    norm = {_norm(k): v for k, v in extra.items()} if isinstance(extra, dict) else {}
    out = []
    for key in ("clean_pct_pre", "clean_pct_post"):
        v = norm.get(key)
        out.append(v if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
    return tuple(out)


def _usable(rmssd, clean) -> bool:
    return rmssd is not None and rmssd > 0 and (clean is None or clean >= HRV_MIN_CLEAN)


def _r(v, dp=1):
    return None if v is None else round(v, dp)


def hrv_model(conn: sqlite3.Connection, today: date | None = None) -> dict:
    """Breathe sessions plus a daily trend of the pre-session RMSSD.

    Only the "before" window feeds the trend: the "after" window follows paced
    slow breathing, which raises RMSSD for a while, so it measures the
    session's effect rather than your baseline.
    """
    today = today or date.today()
    rows = conn.execute(
        "SELECT COALESCE(a.start_local, b.start_utc) AS t, b.pattern, b.minutes, "
        "b.breaths, b.hr_pre, b.hr_post, b.rmssd_pre, b.rmssd_post, b.extra_json "
        "FROM breathe_sessions b LEFT JOIN activities a ON a.id = b.activity_id "
        "ORDER BY t").fetchall()

    sessions, daily = [], {}
    for r in rows:
        clean_pre, clean_post = _clean_pcts(r["extra_json"])
        day = r["t"][:10]
        ok_pre = _usable(r["rmssd_pre"], clean_pre)
        ok_post = _usable(r["rmssd_post"], clean_post)
        sessions.append({
            "d": day, "t": r["t"][:16].replace("T", " "), "pattern": r["pattern"],
            "min": r["minutes"], "breaths": r["breaths"],
            "pre": _r(r["rmssd_pre"]), "post": _r(r["rmssd_post"]),
            "hrPre": _r(r["hr_pre"], 0), "hrPost": _r(r["hr_post"], 0),
            "cleanPre": clean_pre, "cleanPost": clean_post,
            "okPre": ok_pre, "okPost": ok_post,
        })
        # One reading per day: the first usable one, so a second session the
        # same evening (already relaxed) doesn't pull the day up.
        if ok_pre and day not in daily:
            daily[day] = (math.log(r["rmssd_pre"]), r["hr_pre"])

    trend = []
    if daily:
        first = date.fromisoformat(min(daily))
        last = max(today, date.fromisoformat(max(daily)))
        d = first
        while d <= last:
            week = [daily[k] for k in _days_back(d, HRV_WEEK_DAYS) if k in daily]
            base = [daily[k][0] for k in _days_back(d, HRV_BASE_DAYS) if k in daily]
            point = {"d": d.isoformat(), "v": None, "avg7": None, "hr7": None,
                     "n7": len(week), "lo": None, "hi": None, "base": None, "status": None}
            if d.isoformat() in daily:
                point["v"] = _r(math.exp(daily[d.isoformat()][0]))
            if len(week) >= HRV_WEEK_MIN:
                avg = sum(w[0] for w in week) / len(week)
                point["avg7"] = _r(math.exp(avg))
                hrs = [w[1] for w in week if w[1] is not None]
                point["hr7"] = _r(sum(hrs) / len(hrs)) if hrs else None
            if len(base) >= HRV_BASE_MIN:
                mean = sum(base) / len(base)
                sd = math.sqrt(sum((x - mean) ** 2 for x in base) / (len(base) - 1))
                point["base"] = _r(math.exp(mean))
                point["lo"] = _r(math.exp(mean - HRV_BAND_SD * sd))
                point["hi"] = _r(math.exp(mean + HRV_BAND_SD * sd))
                if point["avg7"] is not None:
                    point["status"] = ("below" if point["avg7"] < point["lo"] else
                                       "above" if point["avg7"] > point["hi"] else "normal")
            trend.append(point)
            d += timedelta(days=1)

    effects = sorted(math.log(s["post"] / s["pre"]) for s in sessions
                     if s["okPre"] and s["okPost"])
    effect = None
    if effects:
        mid = len(effects) // 2
        med = effects[mid] if len(effects) % 2 else (effects[mid - 1] + effects[mid]) / 2
        effect = {"pct": _r((math.exp(med) - 1) * 100, 0), "n": len(effects)}

    return {"sessions": sessions, "trend": trend, "effect": effect,
            "minClean": HRV_MIN_CLEAN, "bandSd": HRV_BAND_SD,
            "baseDays": HRV_BASE_DAYS, "baseMin": HRV_BASE_MIN}


def _days_back(d: date, n: int):
    return [(d - timedelta(days=i)).isoformat() for i in range(n)]


def gather(conn: sqlite3.Connection, today: date | None = None) -> dict:
    rows = conn.execute(
        "SELECT date, exercise, COALESCE(category, 'Uncategorised') AS category, "
        "weight, weight_unit, reps, comment FROM workouts ORDER BY date, id").fetchall()

    sessions: dict[str, dict] = {}
    cat_month: dict[tuple, int] = {}
    lift_best: dict[str, dict[str, dict]] = {}
    lift_days: dict[str, set] = {}
    notes: list[dict] = []
    seen_notes = set()

    for r in rows:
        d = r["date"]
        s = sessions.setdefault(d, {"d": d, "sets": 0, "vol": 0.0})
        s["sets"] += 1
        w = _lb(r["weight"], r["weight_unit"])
        reps = r["reps"]
        if w and reps:
            s["vol"] += w * reps
        key = (d[:7], r["category"])
        cat_month[key] = cat_month.get(key, 0) + 1
        est = e1rm(w, reps) if w else None
        if est:
            lift_days.setdefault(r["exercise"], set()).add(d)
            best = lift_best.setdefault(r["exercise"], {}).get(d)
            if best is None or est > best["e"]:
                lift_best[r["exercise"]][d] = {"d": d, "e": round(est, 1),
                                               "w": round(w, 1), "r": reps}
        if r["comment"]:
            k = (d, r["exercise"], r["comment"])
            if k not in seen_notes:
                seen_notes.add(k)
                notes.append({"d": d, "ex": r["exercise"], "text": r["comment"]})

    top = sorted(lift_days, key=lambda ex: (-len(lift_days[ex]), ex))[:TOP_LIFTS]
    lifts = [{"name": ex, "pts": [lift_best[ex][d] for d in sorted(lift_best[ex])]}
             for ex in top]
    for s in sessions.values():
        s["vol"] = round(s["vol"])
    polar = [{"d": r["date"], "min": r["minutes"], "avg": r["avg_hr"], "max": r["max_hr"],
              "kcal": r["kcal"], "int": r["intensity"] if r["intensity"] is not None
              else r["intensity_text"], "act": r["activity"], "tags": r["tags"],
              "c": r["comments"]}
             for r in conn.execute("SELECT * FROM polar_sessions ORDER BY date")]
    return {
        "sessions": [sessions[d] for d in sorted(sessions)],
        "catMonth": [{"m": m, "c": c, "n": n} for (m, c), n in sorted(cat_month.items())],
        "lifts": lifts,
        "notes": notes[::-1],
        "polar": polar,
        "unit": "lb",
        "hrv": hrv_model(conn, today),
    }


def _embed_json(data: dict) -> str:
    # Safe inside <script>: no "</script>", no HTML comment openers.
    return (json.dumps(data, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def render(data: dict, today: date | None = None) -> str:
    data = dict(data, today=(today or date.today()).isoformat())
    return TEMPLATE.replace("/*__DATA__*/null", _embed_json(data))


def build(db_conn: sqlite3.Connection, out: str | Path, today: date | None = None) -> Path:
    out = Path(out)
    out.write_text(render(gather(db_conn, today), today), encoding="utf-8")
    return out


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Training Dashboard</title>
<style>
:root {
  color-scheme: light;
  --page: #f9f9f9; --surface: #ffffff;
  --ink: #191919; --ink-2: #666666;
  --grid: #e7e7e7; --axis: #c2c2c2;
  --ring: rgba(11,11,11,0.10);
  --s1: #257de0; --s1-wash: rgba(37,125,224,0.10);
  --good: #006c10; --bad: #b3261e;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --page: #0b0b0b; --surface: #191919;
    --ink: #efefef; --ink-2: #9c9c9c;
    --grid: #303030; --axis: #474747;
    --ring: rgba(255,255,255,0.10);
    --s1: #338ced; --s1-wash: rgba(51,140,237,0.14);
    --good: #53c556; --bad: #eb6263;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --page: #0b0b0b; --surface: #191919;
  --ink: #efefef; --ink-2: #9c9c9c;
  --grid: #303030; --axis: #474747;
  --ring: rgba(255,255,255,0.10);
  --s1: #338ced; --s1-wash: rgba(51,140,237,0.14);
  --good: #53c556; --bad: #eb6263;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--ink);
  font: 15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1100px; margin: 0 auto; padding: 24px 16px 64px; }
h1 { font-size: 24px; margin: 0 0 4px; font-weight: 600; }
h2 { font-size: 17px; margin: 0; font-weight: 600; }
.sub { color: var(--ink-2); margin: 0; font-size: 13px; }
header { display: flex; flex-wrap: wrap; gap: 12px 24px; align-items: end;
  justify-content: space-between; margin-bottom: 20px; }
.range { display: inline-flex; border: 1px solid var(--ring); border-radius: 8px;
  background: var(--surface); padding: 2px; }
.range button { border: 0; background: none; color: var(--ink-2); font: inherit;
  font-size: 13px; padding: 6px 12px; border-radius: 6px; cursor: pointer; }
.range button[aria-pressed="true"] { background: var(--page); color: var(--ink); font-weight: 600; }
.range button:focus { outline: none; }
.range button:focus-visible { outline: 2px solid var(--s1); outline-offset: 1px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px; margin-bottom: 16px; }
.tile, .card { background: var(--surface); border: 1px solid var(--ring); border-radius: 12px; }
.tile { padding: 14px 16px; }
.tile .label { color: var(--ink-2); font-size: 13px; }
@media (max-width: 420px) { .tiles { grid-template-columns: 1fr 1fr; } }
.tile .value { font-size: 26px; font-weight: 600; margin-top: 2px; }
.tile .delta { font-size: 13px; color: var(--ink-2); }
.tile .delta.up { color: var(--good); } .tile .delta.down { color: var(--bad); }
.card { padding: 16px; margin-bottom: 16px; }
.card > .head { margin-bottom: 8px; }
.chart { position: relative; width: 100%; }
.multiples { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 8px 20px; }
.panel h3 { font-size: 14px; margin: 8px 0 0; font-weight: 600; }
.panel .sub { font-size: 12px; }
svg { display: block; overflow: visible; }
svg text { fill: var(--ink-2); font-size: 11px; font-variant-numeric: tabular-nums; }
.tip { position: absolute; pointer-events: none; background: var(--surface); color: var(--ink);
  border: 1px solid var(--ring); border-radius: 8px; padding: 6px 10px; font-size: 12px;
  box-shadow: 0 4px 16px rgba(0,0,0,0.12); white-space: nowrap; display: none; z-index: 2; }
.tip .k { color: var(--ink-2); }
.tip .v { font-weight: 600; }
details { margin-top: 8px; }
summary { color: var(--ink-2); font-size: 13px; cursor: pointer; }
table { border-collapse: collapse; width: 100%; font-size: 13px; margin-top: 6px; }
th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--grid);
  vertical-align: top; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.tablewrap { max-height: 320px; overflow: auto; }
.empty { color: var(--ink-2); padding: 24px 0; text-align: center; grid-column: 1 / -1; }
.note { color: var(--ink-2); font-size: 13px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12px; color: var(--ink-2); margin: 4px 0 6px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.legend i { display: inline-block; width: 14px; height: 10px; border-radius: 2px; }
.explain { font-size: 13px; color: var(--ink-2); margin: 8px 0 0; }
.explain p { margin: 4px 0; }
h2.group { font-size: 13px; text-transform: uppercase; letter-spacing: .04em; color: var(--ink-2);
  margin: 28px 0 10px; font-weight: 600; }
</style>
</head>
<body>
<main>
  <header>
    <div>
      <h1>Training dashboard</h1>
      <p class="sub" id="span"></p>
    </div>
    <div class="range" role="group" aria-label="Time range" id="range"></div>
  </header>
  <h2 class="group">HRV from Breathe sessions</h2>
  <section class="tiles" id="hrvTiles" aria-label="HRV summary"></section>

  <section class="card">
    <div class="head"><h2>HRV trend</h2>
      <p class="sub">RMSSD from the 60 s "sit still" window before each session, one reading per day.
        The 7-day average is what to watch; single days bounce around.</p></div>
    <div class="legend">
      <span><i style="background:var(--ink-2);opacity:.5;width:8px;height:8px;border-radius:50%"></i>daily reading</span>
      <span><i style="background:var(--s1);height:3px"></i>7-day average</span>
      <span><i style="background:var(--s1-wash);border:1px solid var(--ring)"></i>your normal range</span>
    </div>
    <div class="chart" id="hrvTrend"></div>
    <div class="explain" id="hrvExplain"></div>
  </section>

  <section class="card">
    <div class="head"><h2>Before and after each session</h2>
      <p class="sub">RMSSD in the minute before breathing and the minute after. The "after" reading shows
        what the session did; it is not a resting value, so it stays out of the trend.</p></div>
    <div class="legend">
      <span><i style="background:var(--ink-2);opacity:.6;width:8px;height:8px;border-radius:50%"></i>before</span>
      <span><i style="background:var(--s1);width:8px;height:8px;border-radius:50%"></i>after</span>
    </div>
    <div class="chart" id="hrvSessions"></div>
  </section>

  <h2 class="group">Training</h2>
  <section class="tiles" id="tiles" aria-label="Summary"></section>

  <section class="card">
    <div class="head"><h2>Workouts per week</h2>
      <p class="sub">Days trained, averaged over 4 weeks</p></div>
    <div class="chart" id="freq"></div>
  </section>

  <section class="card">
    <div class="head"><h2>Weekly volume</h2>
      <p class="sub">Weight × reps per week in lb, averaged over 4 weeks. Bodyweight and cardio sets add nothing here.</p></div>
    <div class="chart" id="vol"></div>
  </section>

  <section class="card">
    <div class="head"><h2>Main lifts</h2>
      <p class="sub">Best estimated 1-rep max per session (Epley, sets of 12 reps or fewer). Each panel has its own scale.</p></div>
    <div class="multiples" id="lifts"></div>
  </section>

  <section class="card">
    <div class="head"><h2>Training mix</h2>
      <p class="sub">Sets per month by category, on a shared scale</p></div>
    <div class="multiples" id="mix"></div>
  </section>

  <section class="card">
    <div class="head"><h2>Exercise notes</h2>
      <p class="sub">Most recent first</p></div>
    <div id="notes"></div>
  </section>

  <section class="card" id="polarCard" hidden>
    <div class="head"><h2>Polar log</h2>
      <p class="sub" id="polarSub"></p></div>
    <div class="multiples" id="polarMix"></div>
    <div id="polarTable"></div>
  </section>

  <p class="note">Sleep, daily heart rate and runs appear once the Garmin export is imported.</p>
</main>
<script id="data" type="application/json">/*__DATA__*/null</script>
<script>
"use strict";
const DATA = JSON.parse(document.getElementById("data").textContent);
const DAY = 86400000;
const RANGES = [["all", "All time"], ["24", "2 years"], ["12", "1 year"], ["6", "6 months"]];
let range = "all";
try { range = localStorage.getItem("gd-range") || "all"; } catch (e) {}
if (!RANGES.some(r => r[0] === range)) range = "all";

const ms = s => Date.parse(s + "T00:00:00Z");
const iso = t => new Date(t).toISOString().slice(0, 10);
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const fmtDate = t => { const d = new Date(t); return d.getUTCDate() + " " + MON[d.getUTCMonth()] + " " + d.getUTCFullYear(); };
const fmtMonth = t => { const d = new Date(t); return MON[d.getUTCMonth()] + " " + d.getUTCFullYear(); };
const fmtNum = (v, dp = 0) => v == null ? "–" : v.toLocaleString("en-US", { maximumFractionDigits: dp, minimumFractionDigits: dp });
const compact = v => Math.abs(v) >= 10000 ? (v / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 }) + "K" : v.toLocaleString("en-US");
const SVGNS = "http://www.w3.org/2000/svg";
function el(tag, attrs, parent) {
  const n = document.createElementNS(SVGNS, tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(n);
  return n;
}
function h(tag, text, cls) { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; }

const TODAY = ms(DATA.today);
const mondayOf = t => { const wd = (new Date(t).getUTCDay() + 6) % 7; return t - wd * DAY; };

// ---- weekly series over the whole history (rolling averages need the lead-in)
function weekly() {
  const s = DATA.sessions;
  if (!s.length) return [];
  const byWeek = new Map();
  for (const x of s) {
    const w = mondayOf(ms(x.d));
    const cur = byWeek.get(w) || { days: 0, vol: 0 };
    cur.days += 1; cur.vol += x.vol; byWeek.set(w, cur);
  }
  const out = [];
  for (let w = mondayOf(ms(s[0].d)); w <= mondayOf(TODAY); w += 7 * DAY) {
    const cur = byWeek.get(w) || { days: 0, vol: 0 };
    out.push({ t: w, days: cur.days, vol: cur.vol });
  }
  for (let i = 0; i < out.length; i++) {
    const win = out.slice(Math.max(0, i - 3), i + 1);
    out[i].days4 = win.reduce((a, b) => a + b.days, 0) / win.length;
    out[i].vol4 = win.reduce((a, b) => a + b.vol, 0) / win.length;
  }
  return out;
}
const WEEKS = weekly();

function rangeStart() {
  if (range === "all") return DATA.sessions.length ? ms(DATA.sessions[0].d) : TODAY;
  const d = new Date(TODAY); d.setUTCMonth(d.getUTCMonth() - Number(range));
  return d.getTime();
}

// ---- axes helpers
function niceTicks(max, count) {
  if (!(max > 0)) return [0, 1];
  const raw = max / count, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const ticks = []; for (let v = 0; v <= max + step * 0.001; v += step) ticks.push(v);
  if (ticks[ticks.length - 1] < max) ticks.push(ticks[ticks.length - 1] + step);
  return ticks;
}
function timeTicks(t0, t1, width) {
  const maxTicks = Math.max(2, Math.floor(width / 80));
  for (const months of [1, 2, 3, 6, 12, 24, 36, 60]) {
    const ticks = [];
    const d = new Date(t0); d.setUTCDate(1);
    d.setUTCMonth(Math.ceil(d.getUTCMonth() / months) * months);
    if (months >= 12) { d.setUTCMonth(0); if (d.getTime() < t0) d.setUTCFullYear(d.getUTCFullYear() + 1);
      while (d.getUTCFullYear() % (months / 12)) d.setUTCFullYear(d.getUTCFullYear() + 1); }
    while (d.getTime() < t0) d.setUTCMonth(d.getUTCMonth() + months);
    while (d.getTime() <= t1) { ticks.push(d.getTime()); d.setUTCMonth(d.getUTCMonth() + months); }
    if (ticks.length <= maxTicks) return { ticks, fmt: months >= 12 ? (t => String(new Date(t).getUTCFullYear())) : fmtMonth };
  }
  return { ticks: [t0, t1], fmt: fmtMonth };
}

function tooltip(container) {
  let tip = container.querySelector(".tip");
  if (!tip) { tip = h("div", null, "tip"); container.appendChild(tip); }
  return {
    show(rows, x, y) {
      tip.replaceChildren();
      rows.forEach(([k, v], i) => {
        const line = h("div");
        if (i === 0) { line.appendChild(h("span", k, "k")); }
        else { line.appendChild(h("span", v, "v")); line.appendChild(document.createTextNode(" ")); line.appendChild(h("span", k, "k")); }
        tip.appendChild(line);
      });
      tip.style.display = "block";
      const cw = container.clientWidth, tw = tip.offsetWidth;
      tip.style.left = Math.min(Math.max(0, x + 12), cw - tw) + "px";
      tip.style.top = Math.max(0, y - tip.offsetHeight - 8) + "px";
    },
    hide() { tip.style.display = "none"; }
  };
}

// ---- line chart: pts = [{t, v, tip: [[k, v], ...]}]
function lineChart(container, pts, opts) {
  container.replaceChildren();
  if (!pts.length) { container.appendChild(h("div", "No data in this period", "empty")); return; }
  const W = container.clientWidth || 600, H = opts.height || 220;
  const m = { l: 44, r: 16, t: 12, b: 26 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const t0 = opts.t0 ?? pts[0].t, t1 = opts.t1 ?? pts[pts.length - 1].t;
  const vmax = Math.max(...pts.map(p => p.v));
  const yt = niceTicks(vmax * 1.05, opts.small ? 3 : 4), ymax = yt[yt.length - 1];
  const X = t => m.l + (t1 === t0 ? pw / 2 : (t - t0) / (t1 - t0) * pw);
  const Y = v => m.t + ph - v / ymax * ph;
  const svg = el("svg", { width: W, height: H, role: "img", "aria-label": opts.label });
  for (const v of yt) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: v === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = compact(v);
  }
  const tt = timeTicks(t0, t1, pw);
  for (const t of tt.ticks) el("text", { x: X(t), y: H - 6, "text-anchor": "middle" }, svg).textContent = tt.fmt(t);
  const d = pts.map((p, i) => (i && !(opts.gap && p.t - pts[i - 1].t > opts.gap) ? "L" : "M") + X(p.t).toFixed(1) + " " + Y(p.v).toFixed(1)).join(" ");
  if (opts.area) el("path", { d: d + ` L${X(pts[pts.length - 1].t).toFixed(1)} ${Y(0)} L${X(pts[0].t).toFixed(1)} ${Y(0)} Z`, fill: "var(--s1-wash)" }, svg);
  el("path", { d, fill: "none", stroke: "var(--s1)", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  if (opts.dots) for (const p of pts) el("circle", { cx: X(p.t), cy: Y(p.v), r: 3, fill: "var(--s1)" }, svg);
  const last = pts[pts.length - 1];
  el("circle", { cx: X(last.t), cy: Y(last.v), r: 4, fill: "var(--s1)", stroke: "var(--surface)", "stroke-width": 2 }, svg);
  const cross = el("line", { y1: m.t, y2: m.t + ph, stroke: "var(--axis)", "stroke-width": 1, visibility: "hidden" }, svg);
  const hot = el("circle", { r: 4, fill: "var(--s1)", stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }, svg);
  const hit = el("rect", { x: m.l, y: 0, width: pw, height: H, fill: "transparent", tabindex: 0 }, svg);
  container.appendChild(svg);
  const tip = tooltip(container);
  let idx = pts.length - 1;
  const showAt = i => {
    idx = i; const p = pts[i];
    cross.setAttribute("x1", X(p.t)); cross.setAttribute("x2", X(p.t)); cross.setAttribute("visibility", "visible");
    hot.setAttribute("cx", X(p.t)); hot.setAttribute("cy", Y(p.v)); hot.setAttribute("visibility", "visible");
    tip.show(p.tip, X(p.t), Y(p.v));
  };
  const hide = () => { cross.setAttribute("visibility", "hidden"); hot.setAttribute("visibility", "hidden"); tip.hide(); };
  hit.addEventListener("pointermove", e => {
    const r = svg.getBoundingClientRect(), t = t0 + (e.clientX - r.left - m.l) / pw * (t1 - t0);
    let best = 0; for (let i = 1; i < pts.length; i++) if (Math.abs(pts[i].t - t) < Math.abs(pts[best].t - t)) best = i;
    showAt(best);
  });
  hit.addEventListener("pointerleave", hide);
  hit.addEventListener("focus", () => showAt(idx));
  hit.addEventListener("blur", hide);
  hit.addEventListener("keydown", e => {
    if (e.key === "ArrowLeft") { showAt(Math.max(0, idx - 1)); e.preventDefault(); }
    if (e.key === "ArrowRight") { showAt(Math.min(pts.length - 1, idx + 1)); e.preventDefault(); }
  });
}

// ---- column chart for small multiples: cols = [{t, v, label}]
function columnChart(container, cols, opts) {
  container.replaceChildren();
  const W = container.clientWidth || 300, H = opts.height || 120;
  const m = { l: 34, r: 8, t: 8, b: 22 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const yt = niceTicks(opts.ymax * 1.05, 2), ymax = yt[yt.length - 1];
  const Y = v => m.t + ph - v / ymax * ph;
  const svg = el("svg", { width: W, height: H, role: "img", "aria-label": opts.label });
  for (const v of yt) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: v === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = compact(v);
  }
  const slot = pw / cols.length, bw = Math.max(1, Math.min(24, slot - 2));
  const tt = timeTicks(cols[0].t, cols[cols.length - 1].t, pw);
  const Xc = i => m.l + slot * i + slot / 2;
  const tIndex = t => cols.findIndex(c => c.t === t);
  for (const t of tt.ticks) { const i = tIndex(t); if (i >= 0) el("text", { x: Xc(i), y: H - 6, "text-anchor": "middle" }, svg).textContent = tt.fmt(t); }
  const tip = tooltip(container);
  cols.forEach((c, i) => {
    if (c.v > 0) {
      const x = Xc(i) - bw / 2, y = Y(c.v), hgt = Y(0) - y, r = Math.min(bw > 6 ? 4 : 1, hgt);
      el("path", { d: `M${x} ${Y(0)} V${y + r} Q${x} ${y} ${x + r} ${y} H${x + bw - r} Q${x + bw} ${y} ${x + bw} ${y + r} V${Y(0)} Z`, fill: "var(--s1)" }, svg);
    }
    const hit = el("rect", { x: m.l + slot * i, y: 0, width: slot, height: H - m.b, fill: "transparent", tabindex: -1 }, svg);
    const show = () => tip.show([[c.label], [opts.unit || "sets", fmtNum(c.v)]], Xc(i), Y(c.v));
    hit.addEventListener("pointerenter", show);
    hit.addEventListener("pointerleave", () => tip.hide());
  });
  container.appendChild(svg);
}

// ---- axis that need not start at zero
function rangeTicks(lo, hi, count) {
  if (!(hi > lo)) { lo = lo - 1; hi = hi + 1; }
  const raw = (hi - lo) / count, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const ticks = []; for (let v = Math.floor(lo / step) * step; v <= hi + step * 0.999; v += step) ticks.push(+v.toFixed(6));
  return ticks;
}

// ---- HRV chart: days = [{t, v, avg7, lo, hi, tip}], pairs = [{t, a, b, tip}] (before/after)
function hrvChart(container, opts) {
  container.replaceChildren();
  const days = opts.days || [], pairs = opts.pairs || [];
  const vals = [];
  for (const d of days) for (const k of ["v", "avg7", "lo", "hi"]) if (d[k] != null) vals.push(d[k]);
  for (const p of pairs) for (const k of ["a", "b"]) if (p[k] != null) vals.push(p[k]);
  if (!vals.length) { container.appendChild(h("div", opts.empty || "No data in this period", "empty")); return; }
  const W = container.clientWidth || 600, H = opts.height || 240;
  const m = { l: 44, r: 16, t: 24, b: 26 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const pts = days.length ? days : pairs;
  const t0 = opts.t0 ?? pts[0].t, t1 = opts.t1 ?? pts[pts.length - 1].t;
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = (hi - lo) * 0.08 || 2;
  const yt = rangeTicks(Math.max(0, lo - pad), hi + pad, 4), y0 = yt[0], y1 = yt[yt.length - 1];
  const X = t => m.l + (t1 === t0 ? pw / 2 : (t - t0) / (t1 - t0) * pw);
  const Y = v => m.t + ph - (v - y0) / (y1 - y0) * ph;
  const svg = el("svg", { width: W, height: H, role: "img", "aria-label": opts.label });
  for (const v of yt) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: "var(--grid)", "stroke-width": 1 }, svg);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = compact(v);
  }
  el("text", { x: m.l - 6, y: 10, "text-anchor": "end" }, svg).textContent = "ms";
  const tt = timeTicks(t0, t1, pw);
  for (const t of tt.ticks) el("text", { x: X(t), y: H - 6, "text-anchor": "middle" }, svg).textContent = tt.fmt(t);
  // runs of consecutive non-null values, so gaps stay gaps
  const runs = key => { const out = []; let cur = []; for (const d of days) { if (d[key] == null) { if (cur.length) out.push(cur); cur = []; } else cur.push(d); } if (cur.length) out.push(cur); return out; };
  for (const run of runs("lo")) {
    const top = run.map((d, i) => (i ? "L" : "M") + X(d.t).toFixed(1) + " " + Y(d.hi).toFixed(1)).join(" ");
    const bot = run.slice().reverse().map(d => "L" + X(d.t).toFixed(1) + " " + Y(d.lo).toFixed(1)).join(" ");
    el("path", { d: top + " " + bot + " Z", fill: "var(--s1-wash)" }, svg);
  }
  for (const d of days) if (d.v != null) el("circle", { cx: X(d.t), cy: Y(d.v), r: 2.5, fill: "var(--ink-2)", "fill-opacity": 0.5 }, svg);
  for (const run of runs("avg7")) {
    const d = run.map((p, i) => (i ? "L" : "M") + X(p.t).toFixed(1) + " " + Y(p.avg7).toFixed(1)).join(" ");
    el("path", { d, fill: "none", stroke: "var(--s1)", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  for (const p of pairs) {
    if (p.a != null && p.b != null) el("line", { x1: X(p.t), x2: X(p.t), y1: Y(p.a), y2: Y(p.b), stroke: "var(--axis)", "stroke-width": 1.5 }, svg);
    if (p.a != null) el("circle", { cx: X(p.t), cy: Y(p.a), r: 3, fill: "var(--ink-2)", "fill-opacity": p.okA ? 0.6 : 0.2 }, svg);
    if (p.b != null) el("circle", { cx: X(p.t), cy: Y(p.b), r: 3, fill: "var(--s1)", "fill-opacity": p.okB ? 1 : 0.3 }, svg);
  }
  const cross = el("line", { y1: m.t, y2: m.t + ph, stroke: "var(--axis)", "stroke-width": 1, visibility: "hidden" }, svg);
  const hit = el("rect", { x: m.l, y: 0, width: pw, height: H, fill: "transparent", tabindex: 0 }, svg);
  container.appendChild(svg);
  const tip = tooltip(container);
  let idx = pts.length - 1;
  const yOf = p => p.avg7 ?? p.v ?? p.b ?? p.a ?? y1;
  const showAt = i => { idx = i; const p = pts[i]; cross.setAttribute("x1", X(p.t)); cross.setAttribute("x2", X(p.t)); cross.setAttribute("visibility", "visible"); tip.show(p.tip, X(p.t), Y(yOf(p))); };
  const hide = () => { cross.setAttribute("visibility", "hidden"); tip.hide(); };
  hit.addEventListener("pointermove", e => {
    const r = svg.getBoundingClientRect(), t = t0 + (e.clientX - r.left - m.l) / pw * (t1 - t0);
    let best = 0; for (let i = 1; i < pts.length; i++) if (Math.abs(pts[i].t - t) < Math.abs(pts[best].t - t)) best = i;
    showAt(best);
  });
  hit.addEventListener("pointerleave", hide);
  hit.addEventListener("focus", () => showAt(idx));
  hit.addEventListener("blur", hide);
  hit.addEventListener("keydown", e => {
    if (e.key === "ArrowLeft") { showAt(Math.max(0, idx - 1)); e.preventDefault(); }
    if (e.key === "ArrowRight") { showAt(Math.min(pts.length - 1, idx + 1)); e.preventDefault(); }
  });
}

function dataTable(parent, head, rows, numeric) {
  const det = h("details"); det.appendChild(h("summary", "Show data table"));
  const wrap = h("div", null, "tablewrap"), tbl = h("table"), thead = h("thead"), tr = h("tr");
  head.forEach((c, i) => tr.appendChild(h("th", c, numeric[i] ? "num" : null)));
  thead.appendChild(tr); tbl.appendChild(thead);
  const tb = h("tbody");
  for (const r of rows) { const row = h("tr"); r.forEach((c, i) => row.appendChild(h("td", c, numeric[i] ? "num" : null))); tb.appendChild(row); }
  tbl.appendChild(tb); wrap.appendChild(tbl); det.appendChild(wrap); parent.appendChild(det);
}

// ---- sections
function renderTiles(start) {
  const box = document.getElementById("tiles"); box.replaceChildren();
  const inRange = DATA.sessions.filter(s => ms(s.d) >= start);
  const recent = DATA.sessions.filter(s => ms(s.d) > TODAY - 84 * DAY).length;
  const prior = DATA.sessions.filter(s => ms(s.d) > TODAY - 168 * DAY && ms(s.d) <= TODAY - 84 * DAY).length;
  const sets = inRange.reduce((a, b) => a + b.sets, 0);
  const tile = (label, value, delta, cls) => {
    const t = h("div", null, "tile"); t.appendChild(h("div", label, "label")); t.appendChild(h("div", value, "value"));
    if (delta) t.appendChild(h("div", delta, "delta" + (cls ? " " + cls : ""))); box.appendChild(t);
  };
  tile("Workouts", fmtNum(inRange.length), range === "all" ? "all time" : "in this period");
  tile("Sets logged", fmtNum(sets), range === "all" ? "all time" : "in this period");
  const diff = recent - prior;
  tile("Last 12 weeks", fmtNum(recent) + " workouts",
       (diff > 0 ? "+" : diff < 0 ? "−" : "±") + Math.abs(diff) + " vs the 12 weeks before",
       diff > 0 ? "up" : diff < 0 ? "down" : "");
  const lastT = DATA.sessions.length ? ms(DATA.sessions[DATA.sessions.length - 1].d) : null;
  const ago = lastT == null ? "" : (n => n === 0 ? "today" : n === 1 ? "yesterday" : n + " days ago")(Math.round((TODAY - lastT) / DAY));
  tile("Last workout", lastT ? fmtDate(lastT) : "–", ago);
}

function renderWeekly(start) {
  const wk = WEEKS.filter(w => w.t + 6 * DAY >= start);
  const t0 = wk.length ? wk[0].t : start, t1 = wk.length ? wk[wk.length - 1].t : TODAY;
  const freq = document.getElementById("freq");
  lineChart(freq, wk.map(w => ({ t: w.t, v: w.days4, tip: [["Week of " + fmtDate(w.t)], ["workouts/week (4-wk avg)", fmtNum(w.days4, 1)], ["workouts that week", fmtNum(w.days)]] })),
            { t0, t1, area: true, label: "Workouts per week, 4-week average" });
  dataTable(freq, ["Week of", "Workouts", "4-week avg"], wk.slice().reverse().map(w => [iso(w.t), fmtNum(w.days), fmtNum(w.days4, 1)]), [0, 1, 1]);
  const vol = document.getElementById("vol");
  lineChart(vol, wk.map(w => ({ t: w.t, v: w.vol4, tip: [["Week of " + fmtDate(w.t)], ["lb/week (4-wk avg)", fmtNum(w.vol4)], ["lb that week", fmtNum(w.vol)]] })),
            { t0, t1, area: true, label: "Weekly volume in pounds, 4-week average" });
  dataTable(vol, ["Week of", "Volume (lb)", "4-week avg"], wk.slice().reverse().map(w => [iso(w.t), fmtNum(w.vol), fmtNum(w.vol4)]), [0, 1, 1]);
}

function renderLifts(start) {
  const box = document.getElementById("lifts"); box.replaceChildren();
  if (!DATA.lifts.length) { box.appendChild(h("div", "No weighted sets logged yet", "empty")); return; }
  for (const lift of DATA.lifts) {
    const pts = lift.pts.filter(p => ms(p.d) >= start);
    const panel = h("div", null, "panel"); panel.appendChild(h("h3", lift.name));
    if (pts.length) {
      const best = pts.reduce((a, b) => b.e > a.e ? b : a), last = pts[pts.length - 1];
      panel.appendChild(h("p", `Best ${fmtNum(best.e)} lb · latest ${fmtNum(last.e)} lb · ${pts.length} sessions`, "sub"));
    }
    const c = h("div", null, "chart"); panel.appendChild(c); box.appendChild(panel);
    lineChart(c, pts.map(p => ({ t: ms(p.d), v: p.e, tip: [[fmtDate(ms(p.d))], ["lb est. 1RM", fmtNum(p.e)], ["top set", `${fmtNum(p.w, 1)} lb × ${p.r}`]] })),
              { height: 150, small: true, dots: pts.length <= 40, gap: 60 * DAY, label: lift.name + " estimated 1-rep max" });
    dataTable(panel, ["Date", "Est. 1RM (lb)", "Top set"], pts.slice().reverse().map(p => [p.d, fmtNum(p.e), `${fmtNum(p.w, 1)} × ${p.r}`]), [0, 1, 0]);
  }
}

function renderMix(start) {
  const box = document.getElementById("mix"); box.replaceChildren();
  const startMonth = iso(start).slice(0, 7), endMonth = DATA.today.slice(0, 7);
  const rows = DATA.catMonth.filter(r => r.m >= startMonth);
  if (!rows.length) { box.appendChild(h("div", "No workouts in this period", "empty")); return; }
  const totals = new Map();
  for (const r of rows) totals.set(r.c, (totals.get(r.c) || 0) + r.n);
  const ranked = [...totals.keys()].sort((a, b) => totals.get(b) - totals.get(a));
  const shown = ranked.slice(0, ranked.length > 6 ? 5 : 6), other = ranked.length > 6;
  const months = []; const d = new Date(ms(startMonth + "-01"));
  while (iso(d.getTime()).slice(0, 7) <= endMonth) { months.push(d.getTime()); d.setUTCMonth(d.getUTCMonth() + 1); }
  const series = shown.map(c => ({ name: c, by: new Map() }));
  if (other) series.push({ name: "Other", by: new Map() });
  for (const r of rows) {
    const s = series.find(x => x.name === r.c) || (other ? series[series.length - 1] : null);
    if (s) s.by.set(r.m, (s.by.get(r.m) || 0) + r.n);
  }
  const ymax = Math.max(1, ...series.flatMap(s => [...s.by.values()]));
  for (const s of series) {
    const panel = h("div", null, "panel");
    const total = [...s.by.values()].reduce((a, b) => a + b, 0);
    panel.appendChild(h("h3", s.name)); panel.appendChild(h("p", fmtNum(total) + " sets", "sub"));
    const c = h("div", null, "chart"); panel.appendChild(c); box.appendChild(panel);
    columnChart(c, months.map(t => ({ t, v: s.by.get(iso(t).slice(0, 7)) || 0, label: fmtMonth(t) })), { ymax, label: s.name + " sets per month" });
  }
  const tblBox = h("div"); box.appendChild(tblBox);
  dataTable(tblBox, ["Month", ...series.map(s => s.name)],
            months.slice().reverse().map(t => [iso(t).slice(0, 7), ...series.map(s => fmtNum(s.by.get(iso(t).slice(0, 7)) || 0))]),
            [0, ...series.map(() => 1)]);
}

function renderNotes(start) {
  const box = document.getElementById("notes"); box.replaceChildren();
  const notes = DATA.notes.filter(n => ms(n.d) >= start);
  if (!notes.length) { box.appendChild(h("div", "No notes in this period", "empty")); return; }
  const wrap = h("div", null, "tablewrap"), tbl = h("table"), thead = h("thead"), tr = h("tr");
  ["Date", "Exercise", "Note"].forEach(c => tr.appendChild(h("th", c))); thead.appendChild(tr); tbl.appendChild(thead);
  const tb = h("tbody");
  for (const n of notes) { const row = h("tr"); [n.d, n.ex, n.text].forEach(c => row.appendChild(h("td", c))); tb.appendChild(row); }
  tbl.appendChild(tb); wrap.appendChild(tbl); box.appendChild(wrap);
}

const HRV = DATA.hrv || { sessions: [], trend: [], effect: null, minClean: 80 };
const STATUS = { normal: "within your normal range", below: "below your normal range", above: "above your normal range" };

function hrvStart() {
  if (range === "all") return HRV.trend.length ? ms(HRV.trend[0].d) : TODAY;
  const d = new Date(TODAY); d.setUTCMonth(d.getUTCMonth() - Number(range));
  return d.getTime();
}

function renderHrv() {
  const start = hrvStart();
  const tiles = document.getElementById("hrvTiles"); tiles.replaceChildren();
  const tile = (label, value, delta, cls) => {
    const t = h("div", null, "tile"); t.appendChild(h("div", label, "label")); t.appendChild(h("div", value, "value"));
    if (delta) t.appendChild(h("div", delta, "delta" + (cls ? " " + cls : ""))); tiles.appendChild(t);
  };
  const latest = HRV.trend.length ? HRV.trend[HRV.trend.length - 1] : null;
  const lastWithAvg = HRV.trend.slice().reverse().find(p => p.avg7 != null);
  const lastReading = HRV.trend.slice().reverse().find(p => p.v != null);
  if (!HRV.sessions.length) {
    tile("HRV", "–", "no Breathe sessions imported yet");
  } else {
    const cur = latest && latest.avg7 != null ? latest : null;
    tile("HRV, 7-day average", cur ? fmtNum(cur.avg7) + " ms" : "–",
         cur ? (cur.base != null ? `baseline ${fmtNum(cur.base)} ms` : `baseline after ${HRV.baseMin} readings`)
             : (lastWithAvg ? `last ${fmtNum(lastWithAvg.avg7)} ms on ${fmtDate(ms(lastWithAvg.d))}` : "needs 3 readings in a week"));
    tile("Status", cur && cur.status ? cur.status[0].toUpperCase() + cur.status.slice(1) : "–",
         cur && cur.lo != null ? `normal ${fmtNum(cur.lo)}–${fmtNum(cur.hi)} ms` : "building baseline",
         cur && cur.status === "below" ? "down" : "");
    tile("Heart rate before, 7-day", cur && cur.hr7 != null ? fmtNum(cur.hr7) + " bpm" : "–", "same readings as HRV");
    const ef = HRV.effect;
    tile("Typical session effect", ef ? (ef.pct > 0 ? "+" : ef.pct < 0 ? "−" : "±") + Math.abs(ef.pct) + "%" : "–",
         ef ? `median after vs before, ${ef.n} sessions` : "");
    tile("Last reading", lastReading ? fmtDate(ms(lastReading.d)) : "–",
         lastReading ? fmtNum(lastReading.v) + " ms · " + Math.round((TODAY - ms(lastReading.d)) / DAY) + " days ago" : "");
  }

  const days = HRV.trend.filter(p => ms(p.d) >= start).map(p => ({
    t: ms(p.d), v: p.v, avg7: p.avg7, lo: p.lo, hi: p.hi,
    tip: [[fmtDate(ms(p.d))],
          ["ms reading", p.v != null ? fmtNum(p.v) : "none"],
          ["ms 7-day avg", p.avg7 != null ? fmtNum(p.avg7) : `– (${p.n7} of 3 readings)`],
          ...(p.lo != null ? [["ms normal range", `${fmtNum(p.lo)}–${fmtNum(p.hi)}`]] : []),
          ...(p.status ? [["", STATUS[p.status]]] : [])]
  }));
  const trendBox = document.getElementById("hrvTrend");
  hrvChart(trendBox, { days, label: "HRV, daily readings, 7-day average and normal range",
                       empty: HRV.sessions.length ? "No usable readings in this period" : "No Breathe sessions imported yet. Run import-fit on the watch's Activity folder, then rebuild this page." });
  const shown = HRV.sessions.filter(x => ms(x.d) >= start);
  if (shown.length) dataTable(trendBox, ["When", "Pattern", "Min", "HR before", "HRV before", "Clean", "HR after", "HRV after", "Clean"],
    shown.slice().reverse().map(x => [x.t, x.pattern || "–", fmtNum(x.min), fmtNum(x.hrPre), (x.okPre ? "" : "✕ ") + fmtNum(x.pre),
                                      x.cleanPre != null ? x.cleanPre + "%" : "–", fmtNum(x.hrPost), (x.okPost ? "" : "✕ ") + fmtNum(x.post),
                                      x.cleanPost != null ? x.cleanPost + "%" : "–"]),
    [0, 0, 1, 1, 1, 1, 1, 1, 1]);

  const ex = document.getElementById("hrvExplain"); ex.replaceChildren();
  ex.appendChild(h("p", `Normal range: your average over the last ${HRV.baseDays} days ± ${HRV.bandSd} standard deviations, once there are ${HRV.baseMin} readings. ` +
    `Readings under ${HRV.minClean}% clean beats are left out (✕ in the table).`));
  ex.appendChild(h("p", "A few days below the range after hard training, poor sleep, alcohol or illness is the expected response. " +
    "Several days below it with heart rate also up is the signal to ease off. Compare against your own range, not other people's numbers."));

  const pairs = shown.map(x => ({ t: Date.parse(x.t.replace(" ", "T") + ":00Z"), a: x.pre, b: x.post, okA: x.okPre, okB: x.okPost,
    tip: [[x.t + (x.pattern ? " · " + x.pattern : "")], ["ms before", fmtNum(x.pre)], ["ms after", fmtNum(x.post)],
          ["bpm before → after", `${fmtNum(x.hrPre)} → ${fmtNum(x.hrPost)}`]] }));
  hrvChart(document.getElementById("hrvSessions"), { pairs, label: "HRV before and after each Breathe session",
    t0: pairs.length ? Math.min(start, pairs[0].t) : start, t1: pairs.length ? Math.max(TODAY, pairs[pairs.length - 1].t) : TODAY,
    empty: "No Breathe sessions in this period" });
}

// Polar log (2006-2008): its own time span, so the range buttons don't apply.
function renderPolar() {
  const ALL = DATA.polar, card = document.getElementById("polarCard");
  // Rows with only text ("sick", a body-fat reading) are notes, not workouts.
  const P = ALL.filter(p => p.min || p.avg || p.kcal);
  if (!P.length) { card.hidden = true; return; }
  card.hidden = false;
  const mins = P.reduce((a, p) => a + (p.min || 0), 0);
  document.getElementById("polarSub").textContent =
    `${fmtNum(P.length)} workouts, ${fmtNum(mins / 60)} hours, ${fmtDate(ms(P[0].d))} to ${fmtDate(ms(P[P.length - 1].d))}. ` +
    "Total minutes per month, then minutes by the first activity listed that day, for the days with one. " +
    "The range buttons don't apply here.";
  const box = document.getElementById("polarMix"); box.replaceChildren();
  const months = []; const d = new Date(ms(P[0].d.slice(0, 7) + "-01"));
  const last = P[P.length - 1].d.slice(0, 7);
  while (iso(d.getTime()).slice(0, 7) <= last) { months.push(d.getTime()); d.setUTCMonth(d.getUTCMonth() + 1); }
  const monthKey = t => iso(t).slice(0, 7);
  const totalBy = new Map(), byTag = new Map();
  let unlabelled = 0;
  for (const p of P) {
    const m = p.d.slice(0, 7), v = p.min || 0;
    totalBy.set(m, (totalBy.get(m) || 0) + v);
    if (!p.tags) { unlabelled += v; continue; }
    const tag = p.tags.split(",")[0];
    const tm = byTag.get(tag) || new Map(); byTag.set(tag, tm);
    tm.set(m, (tm.get(m) || 0) + v);
  }
  const totalPanel = h("div", null, "panel");
  totalPanel.appendChild(h("h3", "All workouts"));
  totalPanel.appendChild(h("p", `${fmtNum(mins / 60)} hours; ${fmtNum(unlabelled / 60)} of them with no activity written down`, "sub"));
  const tc = h("div", null, "chart"); totalPanel.appendChild(tc); box.appendChild(totalPanel);
  totalPanel.style.gridColumn = "1 / -1";
  columnChart(tc, months.map(m => ({ t: m, v: totalBy.get(monthKey(m)) || 0, label: fmtMonth(m) })),
              { ymax: Math.max(1, ...totalBy.values()), height: 150, unit: "minutes", label: "Minutes per month, all workouts" });
  const total = t => [...byTag.get(t).values()].reduce((a, b) => a + b, 0);
  let ranked = [...byTag.keys()].filter(t => t !== "other").sort((a, b) => total(b) - total(a));
  const rest = ranked.slice(5).concat(byTag.has("other") ? ["other"] : []);
  ranked = ranked.slice(0, 5);
  if (rest.length) {
    const merged = new Map();
    for (const t of rest) for (const [m, v] of byTag.get(t)) merged.set(m, (merged.get(m) || 0) + v);
    byTag.set("everything else", merged); ranked.push("everything else");
  }
  const ymax = Math.max(1, ...ranked.flatMap(t => [...byTag.get(t).values()]));
  for (const t of ranked) {
    const panel = h("div", null, "panel");
    panel.appendChild(h("h3", t.charAt(0).toUpperCase() + t.slice(1)));
    panel.appendChild(h("p", fmtNum(total(t) / 60, 1) + " hours", "sub"));
    const c = h("div", null, "chart"); panel.appendChild(c); box.appendChild(panel);
    columnChart(c, months.map(m => ({ t: m, v: byTag.get(t).get(monthKey(m)) || 0, label: fmtMonth(m) })),
                { ymax, unit: "minutes", label: t + " minutes per month" });
  }
  const tb = document.getElementById("polarTable"); tb.replaceChildren();
  dataTable(tb, ["Date", "Min", "Avg HR", "Max HR", "Kcal", "Effort", "Activity", "Comments"],
            ALL.slice().reverse().map(p => [p.d, fmtNum(p.min), fmtNum(p.avg), fmtNum(p.max), fmtNum(p.kcal),
                                          p.int == null ? "–" : String(p.int), p.act || "", p.c || ""]),
            [0, 1, 1, 1, 1, 1, 0, 0]);
}

function renderAll() {
  const start = rangeStart();
  const s = DATA.sessions;
  document.getElementById("span").textContent = s.length
    ? `FitNotes, ${fmtDate(ms(s[0].d))} to ${fmtDate(ms(s[s.length - 1].d))}`
    : "No workouts imported yet. Run import-fitnotes, then rebuild this page.";
  renderHrv(); renderTiles(start); renderWeekly(start); renderLifts(start); renderMix(start); renderNotes(start);
  renderPolar();
}

const rangeBox = document.getElementById("range");
for (const [key, label] of RANGES) {
  const b = h("button", label); b.type = "button"; b.setAttribute("aria-pressed", String(key === range));
  b.addEventListener("click", () => {
    range = key; try { localStorage.setItem("gd-range", key); } catch (e) {}
    for (const x of rangeBox.children) x.setAttribute("aria-pressed", String(x === b));
    renderAll();
  });
  rangeBox.appendChild(b);
}
let resizeTimer;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderAll, 150); });
renderAll();
</script>
</body>
</html>
"""
