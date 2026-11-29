#!/usr/bin/env python3
"""Load the analysis data (station history, forecast archives, METAR, Dengemarsh) into kitewind.db.

The JSON/JSONL files under logs/ stay the source of truth. This script copies
them into a database for analysis. It is incremental: it only reprocesses
files whose size or mtime changed, and every insert is idempotent, so it's safe
to run as often as you like.

    python3 db_load.py            # incremental load
    python3 db_load.py --rebuild  # delete the db and reload everything
"""
import gzip, json, math, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
DB = ROOT / "kitewind.db"
LONDON = ZoneInfo("Europe/London")

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS ingested_files (
  path TEXT PRIMARY KEY, size INTEGER, mtime REAL, loaded_at_utc TEXT
);

-- Full hourly output of every deterministic model run (collect_forecasts.py).
-- run_key = model init time (YYYYMMDDTHHMMZ) when known, else 'fetch-<time>'.
CREATE TABLE IF NOT EXISTS forecast_hourly (
  model TEXT NOT NULL,
  run_key TEXT NOT NULL,
  model_run_utc TEXT,                 -- model initialisation time (NULL if unknown)
  fetched_at_utc TEXT NOT NULL,
  spot TEXT NOT NULL,
  valid_time_utc TEXT NOT NULL,
  lead_hours REAL,                    -- valid_time - model_run (or - fetched_at if run unknown)
  wind_speed_10m REAL, wind_direction_10m REAL, wind_gusts_10m REAL,
  wind_speed_80m REAL, wind_direction_80m REAL, wind_speed_100m REAL, wind_direction_100m REAL,
  temperature_2m REAL, dew_point_2m REAL, pressure_msl REAL, cloud_cover REAL, precipitation REAL,
  cape REAL, boundary_layer_height REAL, visibility REAL, weather_code REAL,
  PRIMARY KEY (model, run_key, spot, valid_time_utc)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS ix_fh_valid ON forecast_hourly(spot, valid_time_utc, model);

-- Ensemble runs summarised per hour (raw members stay in the .json.gz files).
CREATE TABLE IF NOT EXISTS ensemble_hourly (
  model TEXT NOT NULL, run_key TEXT NOT NULL, model_run_utc TEXT, fetched_at_utc TEXT NOT NULL,
  spot TEXT NOT NULL, valid_time_utc TEXT NOT NULL, lead_hours REAL,
  n_members INTEGER,
  speed_mean REAL, speed_sd REAL, speed_min REAL, speed_p10 REAL, speed_p25 REAL, speed_p50 REAL,
  speed_p75 REAL, speed_p90 REAL, speed_max REAL,
  gust_mean REAL, gust_p50 REAL, gust_p90 REAL,
  dir_mean_deg REAL, dir_spread_deg REAL,   -- circular mean / circular std dev
  p_ge_12kn REAL, p_ge_18kn REAL, p_ge_22kn REAL, p_ge_27kn REAL,   -- category thresholds
  PRIMARY KEY (model, run_key, spot, valid_time_utc)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS ix_eh_valid ON ensemble_hourly(spot, valid_time_utc, model);

-- Marine forecast (waves, sea temp, sea level, currents).
CREATE TABLE IF NOT EXISTS marine_hourly (
  fetched_at_utc TEXT NOT NULL, spot TEXT NOT NULL, valid_time_utc TEXT NOT NULL, lead_hours REAL,
  wave_height REAL, wave_direction REAL, wave_period REAL, wind_wave_height REAL, wind_wave_direction REAL,
  swell_wave_height REAL, swell_wave_direction REAL, swell_wave_period REAL,
  sea_surface_temperature REAL, sea_level_height_msl REAL,
  ocean_current_velocity REAL, ocean_current_direction REAL,
  PRIMARY KEY (fetched_at_utc, spot, valid_time_utc)
) WITHOUT ROWID;

-- Historical forecasts from Open-Meteo archives (backfill_forecasts.py).
-- source='previous_runs': lead_day 0..7 = forecast made N days before valid time.
-- source='historical': short-range archive (lead_day 0) incl. a few extra variables.
CREATE TABLE IF NOT EXISTS forecast_archive (
  source TEXT NOT NULL, model TEXT NOT NULL, spot TEXT NOT NULL,
  valid_time_utc TEXT NOT NULL, lead_day INTEGER NOT NULL,
  wind_speed_10m REAL, wind_gusts_10m REAL, wind_direction_10m REAL,
  temperature_2m REAL, dew_point_2m REAL, pressure_msl REAL, cloud_cover REAL, precipitation REAL,
  PRIMARY KEY (source, model, spot, valid_time_utc, lead_day)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS ix_fa_valid ON forecast_archive(spot, valid_time_utc);

-- Windguru 10-minute station history (station_history.py). Preferred ground truth.
CREATE TABLE IF NOT EXISTS station_history (
  station_id INTEGER NOT NULL, spot TEXT NOT NULL,
  obs_time_utc TEXT NOT NULL, obs_unixtime INTEGER NOT NULL,
  wind_avg_kn REAL, wind_max_kn REAL, wind_min_kn REAL, wind_direction_deg REAL,
  temperature_c REAL, rh_pct REAL, mslp_hpa REAL, gustiness REAL,
  PRIMARY KEY (station_id, obs_unixtime)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS ix_sh_spot_time ON station_history(spot, obs_time_utc);

-- Airport METAR history (metar_history.py, IEM archive). Independent ground truth near the spots,
-- e.g. EGMD Lydd for Greatstone/Camber. Every ~30 min; wind in kn, pressure in hPa (MSLP, else QNH).
CREATE TABLE IF NOT EXISTS metar_obs (
  station TEXT NOT NULL, obs_time_utc TEXT NOT NULL, obs_unixtime INTEGER NOT NULL,
  wind_kn REAL, wind_dir_deg REAL, gust_kn REAL, pressure_hpa REAL, temp_c REAL, dewpoint_c REAL,
  PRIMARY KEY (station, obs_unixtime)
) WITHOUT ROWID;

-- Dengemarsh weather station (dengemarsh_poll.py, clientraw.txt every 10 min;.
-- obs_time_utc is the station's own timestamp (local time converted to UTC); repeated polls of the
-- same reading collapse to one row. Wind in kn.
CREATE TABLE IF NOT EXISTS dengemarsh_obs (
  obs_time_utc TEXT NOT NULL PRIMARY KEY, fetched_at_utc TEXT,
  wind_avg_kn REAL, wind_now_kn REAL, wind_dir_deg REAL, gust_last_hour_kn REAL,
  temp_c REAL, pressure_hpa REAL
) WITHOUT ROWID;

-- Extra previous-run variables (backfill_forecasts.py source 'previous_runs_extra'): what the
-- long-range models forecast 1-7 days ahead for pressure, rain, temperature and 100 m wind, at the
-- spots and at three pressure-gradient points around the Dover Strait (point = 'pg_n'/'pg_e'/'pg_sw').
CREATE TABLE IF NOT EXISTS forecast_extra (
  model TEXT NOT NULL, point TEXT NOT NULL, valid_time_utc TEXT NOT NULL, lead_day INTEGER NOT NULL,
  pressure_msl REAL, precipitation REAL, temperature_2m REAL, wind_speed_100m REAL,
  PRIMARY KEY (model, point, valid_time_utc, lead_day)
) WITHOUT ROWID;

-- Station readings averaged per clock hour (UTC), centred on the hour, from the 10-min history.
CREATE VIEW IF NOT EXISTS v_station_hourly AS
SELECT spot, strftime('%Y-%m-%d %H:00:00', datetime(obs_time_utc, '+30 minutes')) AS hour_utc, COUNT(*) AS n,
       ROUND(AVG(wind_avg_kn), 1) AS wind_avg_kn, MAX(wind_max_kn) AS wind_max_kn,
       ROUND((DEGREES(ATAN2(AVG(SIN(RADIANS(wind_direction_deg))), AVG(COS(RADIANS(wind_direction_deg))))) + 360) % 360, 0) AS wind_direction_deg
FROM station_history GROUP BY spot, hour_utc;
"""


def local_to_utc(s):
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LONDON)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def utc_str(s):
    """Normalise an ISO timestamp to 'YYYY-MM-DD HH:MM:SS' UTC (SQLite datetime() friendly)."""
    if not s:
        return None
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def b(v):
    return None if v is None else int(bool(v))


def _gz(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


def _t(s):  # Open-Meteo GMT 'YYYY-MM-DDTHH:MM' -> 'YYYY-MM-DD HH:MM:SS'
    return s.replace("T", " ") + ":00"


def _lead(valid, ref):
    return round((datetime.fromisoformat(valid) - ref).total_seconds() / 3600, 2)


def _ref_time(d):
    r = d.get("model_run_utc") or d["fetched_at_utc"]
    return datetime.fromisoformat(r).astimezone(timezone.utc).replace(tzinfo=None)


def load_hourly_raw(cur, path):
    d = _gz(path)
    kind, model, run_key = d["kind"], d["model"], path.name[:-len(".json.gz")]
    ref = _ref_time(d)
    run_utc = utc_str(d["model_run_utc"]) if d.get("model_run_utc") else None
    fetched = utc_str(d["fetched_at_utc"])
    for spot, loc in zip(d["spots"], d["response"]):
        h = loc.get("hourly", {})
        times = h.get("time", [])
        if kind == "deterministic":
            rows = []
            for i, t in enumerate(times):
                vals = [h.get(c, [None] * len(times))[i] for c in DET_COLS]
                if all(v is None for v in vals):
                    continue
                vt = _t(t)
                rows.append((model, run_key, run_utc, fetched, spot, vt, _lead(vt, ref), *vals))
            cur.executemany(f"INSERT OR REPLACE INTO forecast_hourly VALUES ({','.join('?' * (7 + len(DET_COLS)))})", rows)
        elif kind == "ensemble":
            speed_keys = [k for k in h if k.startswith("wind_speed_10m")]
            gust_keys = [k for k in h if k.startswith("wind_gusts_10m")]
            dir_keys = [k for k in h if k.startswith("wind_direction_10m")]
            rows = []
            for i, t in enumerate(times):
                sp = sorted(x for x in (h[k][i] for k in speed_keys) if x is not None)
                if not sp:
                    continue
                gu = sorted(x for x in (h[k][i] for k in gust_keys) if x is not None)
                dr = [x for x in (h[k][i] for k in dir_keys) if x is not None]
                n = len(sp)
                mean = sum(sp) / n
                sd = math.sqrt(sum((x - mean) ** 2 for x in sp) / n)
                dmean = dspread = None
                if dr:
                    s = sum(math.sin(math.radians(x)) for x in dr) / len(dr)
                    c = sum(math.cos(math.radians(x)) for x in dr) / len(dr)
                    R = min(max(math.hypot(s, c), 1e-12), 1.0)
                    dmean = round(math.degrees(math.atan2(s, c)) % 360, 1)
                    dspread = round(math.degrees(math.sqrt(-2 * math.log(R))), 1)
                vt = _t(t)
                rows.append((model, run_key, run_utc, fetched, spot, vt, _lead(vt, ref), n,
                             round(mean, 2), round(sd, 2), sp[0], _q(sp, .1), _q(sp, .25), _q(sp, .5),
                             _q(sp, .75), _q(sp, .9), sp[-1],
                             round(sum(gu) / len(gu), 2) if gu else None, _q(gu, .5), _q(gu, .9),
                             dmean, dspread,
                             *[round(sum(x >= th for x in sp) / n, 3) for th in (12, 18, 22, 27)]))
            cur.executemany(f"INSERT OR REPLACE INTO ensemble_hourly VALUES ({','.join('?' * 26)})", rows)
        elif kind == "marine":
            rows = []
            for i, t in enumerate(times):
                vals = [h.get(c, [None] * len(times))[i] for c in MARINE_COLS]
                if all(v is None for v in vals):
                    continue
                vt = _t(t)
                rows.append((fetched, spot, vt, _lead(vt, ref), *vals))
            cur.executemany(f"INSERT OR REPLACE INTO marine_hourly VALUES ({','.join('?' * (4 + len(MARINE_COLS)))})", rows)


def _q(xs, p):
    if not xs:
        return None
    k = (len(xs) - 1) * p
    f = math.floor(k)
    c = min(f + 1, len(xs) - 1)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f), 2)


EXTRA_FIELDS = ("pressure_msl", "precipitation", "temperature_2m", "wind_speed_100m")


def load_backfill_extra(cur, d):
    model = d["model"]
    for point, loc in zip(d["spots"], d["response"]):
        h = loc.get("hourly", {})
        times = h.get("time", [])
        rows = []
        for lead in range(1, 8):
            cols = [h.get(f"{v}_previous_day{lead}") for v in EXTRA_FIELDS]
            for i, t in enumerate(times):
                vals = [c[i] if c else None for c in cols]
                if all(v is None for v in vals):
                    continue
                rows.append((model, point, _t(t), lead, *vals))
        cur.executemany("INSERT OR REPLACE INTO forecast_extra VALUES (?,?,?,?,?,?,?,?)", rows)


def load_metar(cur, path):
    import csv, io
    text = gzip.open(path, "rt").read()
    num = lambda v: None if v in ("M", "", None, "T") else float(v)
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        t = datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        mslp, alti = num(r.get("mslp")), num(r.get("alti"))
        pres = mslp if mslp else (round(alti * 33.8639, 1) if alti else None)
        tf, df = num(r.get("tmpf")), num(r.get("dwpf"))
        rows.append((r["station"], t.strftime("%Y-%m-%d %H:%M:%S"), int(t.timestamp()),
                     num(r.get("sknt")), num(r.get("drct")), num(r.get("gust")), pres,
                     round((tf - 32) / 1.8, 1) if tf is not None else None,
                     round((df - 32) / 1.8, 1) if df is not None else None))
    cur.executemany("INSERT OR REPLACE INTO metar_obs VALUES (?,?,?,?,?,?,?,?,?)", rows)


def load_dengemarsh(cur, path):
    rows = []
    for line in open(path):
        rec = json.loads(line)
        d = rec["raw"].split()
        f = lambda i: float(d[i]) if len(d) > i and d[i] not in ("", "-") else None
        try:
            local = datetime(int(d[141]), int(d[36]), int(d[35]), int(d[29]), int(d[30]), int(d[31]), tzinfo=LONDON)
        except (ValueError, IndexError):
            continue
        rows.append((local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), rec["fetched_at_utc"],
                     f(1), f(2), f(3), f(133), f(4), f(6)))
    cur.executemany("INSERT OR REPLACE INTO dengemarsh_obs VALUES (?,?,?,?,?,?,?,?)", rows)


def load_backfill(cur, path):
    d = _gz(path)
    src, model = d["source"], d["model"]
    if src == "previous_runs_extra":
        return load_backfill_extra(cur, d)
    if src == "previous_runs_points":   # analysis-only stations: same layout as previous_runs
        src = "previous_runs"
    for spot, loc in zip(d["spots"], d["response"]):
        h = loc.get("hourly", {})
        times = h.get("time", [])
        rows = []
        if src == "previous_runs":
            for lead in range(8):
                sp, gu, dr = (h.get(f"{v}_previous_day{lead}") for v in ("wind_speed_10m", "wind_gusts_10m", "wind_direction_10m"))
                for i, t in enumerate(times):
                    vals = (sp[i] if sp else None, gu[i] if gu else None, dr[i] if dr else None)
                    if all(v is None for v in vals):
                        continue
                    rows.append((src, model, spot, _t(t), lead, *vals, None, None, None, None, None))
        else:
            for i, t in enumerate(times):
                vals = [h[c][i] if c in h else None for c in ("wind_speed_10m", "wind_gusts_10m", "wind_direction_10m", *ARCHIVE_EXTRA)]
                if all(v is None for v in vals):
                    continue
                rows.append((src, model, spot, _t(t), 0, *vals))
        cur.executemany("INSERT OR REPLACE INTO forecast_archive VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def load_station_history(cur, path):
    d = _gz(path)
    data, sid, spot = d["data"], d["station_id"], d["spot"]
    ut = data.get("unixtime") or []
    col = lambda k: data.get(k) or [None] * len(ut)
    avg, mx, mn, dr, tp, rh, pr, gs = (col(k) for k in ("wind_avg", "wind_max", "wind_min", "wind_direction",
                                                       "temperature", "rh", "mslp", "gustiness"))
    rows = [(sid, spot, datetime.fromtimestamp(u, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), u,
             avg[i], mx[i], mn[i], dr[i], tp[i], rh[i], pr[i], gs[i])
            for i, u in enumerate(ut) if u is not None]
    cur.executemany("INSERT OR REPLACE INTO station_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)


SOURCES = [
    ("station_history", "*/*.json.gz", load_station_history),
    ("forecast_hourly_raw", "**/*.json.gz", load_hourly_raw),
    ("forecast_backfill", "**/*.json.gz", load_backfill),
    ("metar", "*/*.csv.gz", load_metar),
    ("dengemarsh", "*.jsonl", load_dengemarsh),
]


def main():
    if "--rebuild" in sys.argv:
        for suffix in ("", "-wal", "-shm"):
            Path(str(DB) + suffix).unlink(missing_ok=True)
    con = sqlite3.connect(DB, timeout=300)  # several jobs may load at once
    # Views are cheap: recreate them every run so view changes in SCHEMA take effect.
    for (v,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
        con.execute(f"DROP VIEW IF EXISTS {v}")
    con.executescript(SCHEMA)
    cur = con.cursor()
    seen = {p: (s, m) for p, s, m in cur.execute("SELECT path, size, mtime FROM ingested_files")}
    loaded, failed = 0, []
    for sub, pattern, fn in SOURCES:
        for path in sorted((LOGS / sub).glob(pattern)):
            st = path.stat()
            rel = str(path.relative_to(ROOT))
            if seen.get(rel) == (st.st_size, st.st_mtime):
                continue
            try:
                fn(cur, path)
                cur.execute("INSERT OR REPLACE INTO ingested_files VALUES (?,?,?,?)",
                            (rel, st.st_size, st.st_mtime, datetime.now(timezone.utc).isoformat()))
                con.commit()
                loaded += 1
            except Exception as e:
                con.rollback()
                failed.append(f"{rel}: {e}")
    con.close()
    print(json.dumps({"files_loaded": loaded, "failed": failed}))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
