#!/usr/bin/env python3
"""Backfill historical forecasts from Open-Meteo archives, one month per request.

- previous-runs API: what each model forecast for every past hour at
  0..7 days lead (wind speed / gust / direction), for all spots.
- historical-forecast API: short-range ("day 0") archive for models the
  previous-runs API doesn't carry (AROME/ARPEGE), with a few extra variables.

Saves logs/forecast_backfill/<source>/<model>/<YYYY-MM>.json.gz; db_load.py loads them.
Resumable: completed past months are skipped. The current month (and last month
for the first few days of a new one) is re-fetched each run so it fills in.
--max-calls caps API calls per run to stay well inside Open-Meteo's free daily limit;
run it daily until it reports remaining=0, then it just keeps the recent months fresh.
"""
import argparse, gzip, json, time, urllib.request, urllib.error
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / "settings.json").read_text())
OUT = ROOT / "logs" / "forecast_backfill"
STATE_FILE = OUT / "_state.json"
START = date(2024, 1, 1)  # earliest month to try; months with no data are recorded and skipped

PREV_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
HIST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"

PREV_MODELS = ["ecmwf_ifs025", "ecmwf_aifs025_single", "gfs_global", "icon_eu", "icon_d2", "icon_global",
               "ukmo_uk_deterministic_2km", "ukmo_global_deterministic_10km",
               "knmi_harmonie_arome_europe", "dmi_harmonie_arome_europe",
               "meteofrance_arome_france_hd", "meteofrance_arome_france", "meteofrance_arpege_europe"]
PREV_VARS = [f"{v}_previous_day{d}" for v in ("wind_speed_10m", "wind_gusts_10m", "wind_direction_10m")
             for d in range(8)]

HIST_MODELS = ["meteofrance_arome_france_hd", "meteofrance_arome_france", "meteofrance_arpege_europe",
               "ecmwf_ifs025", "gfs_global", "icon_eu", "icon_d2", "ukmo_uk_deterministic_2km"]
HIST_VARS = ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m", "temperature_2m",
             "dew_point_2m", "pressure_msl", "cloud_cover", "precipitation"]

# Extra previous-run variables for pattern work: pressure (for the pressure
# gradient / geostrophic wind across the eastern Channel), rain, temperature (air-sea stability)
# and 100 m wind, as forecast 1-7 days ahead by the long-range models. Fetched for the spots plus
# three pressure-gradient points (pg_*) around the Dover Strait. Loaded into forecast_extra.
EXTRA_MODELS = ["ecmwf_ifs025", "ecmwf_aifs025_single", "gfs_global"]
EXTRA_VARS = [f"{v}_previous_day{d}" for v in ("pressure_msl", "precipitation", "temperature_2m", "wind_speed_100m")
              for d in range(1, 8)]
PG_POINTS = {"pg_n": (51.7, 0.6), "pg_e": (50.9, 2.3), "pg_sw": (50.4, 0.0)}

# Analysis-only stations (settings.analysis_stations): wind forecasts 0-7 days ahead
# from the long-range models, so they can be compared with their station history. Loaded into
# forecast_archive as source 'previous_runs' with spot = the station's name.
POINT_MODELS = ["ecmwf_ifs025", "ecmwf_aifs025_single", "gfs_global", "icon_global", "ukmo_global_deterministic_10km"]


def months(start, end):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield date(y, m, 1)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def month_end(d):
    nxt = date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)
    return nxt - timedelta(days=1)


def http_json(url, tries=5):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "kitewind-archiver/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode(errors="replace")
            if e.code == 429:
                raise RuntimeError("RATE_LIMIT " + body)
            if e.code >= 500 and attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}")
        except (urllib.error.URLError, TimeoutError):
            if attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            raise


def has_data(resp):
    for loc in resp:
        for k, v in loc.get("hourly", {}).items():
            if k != "time" and any(x is not None for x in v):
                return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-calls", type=int, default=150)
    ap.add_argument("--sleep", type=float, default=2.0)
    ap.add_argument("--only", choices=["previous_runs", "historical", "previous_runs_extra", "previous_runs_points"],
                    help="restrict this run to one source")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    spot_locs = {k: (SETTINGS["spots"][k]["lat"], SETTINGS["spots"][k]["lon"]) for k in SETTINGS["spots"]}
    extra_locs = {**spot_locs, **PG_POINTS}
    point_locs = {k: (v["lat"], v["lon"]) for k, v in SETTINGS.get("analysis_stations", {}).items() if isinstance(v, dict)}
    today = datetime.now(timezone.utc).date()
    # A month is "final" once we've fetched it at least 8 days after it ended (previous_day7 settles).
    jobs = []
    for src, models, url, variables, locs in (("previous_runs", PREV_MODELS, PREV_URL, PREV_VARS, spot_locs),
                                              ("historical", HIST_MODELS, HIST_URL, HIST_VARS, spot_locs),
                                              ("previous_runs_extra", EXTRA_MODELS, PREV_URL, EXTRA_VARS, extra_locs),
                                              ("previous_runs_points", POINT_MODELS, PREV_URL, PREV_VARS, point_locs)):
        if not locs:
            continue
        if args.only and src != args.only:
            continue
        for model in models:
            for m in months(START, today):
                key = f"{src}:{model}:{m:%Y-%m}"
                st = state.get(key)
                if st and st.get("final"):
                    continue
                jobs.append((key, src, model, url, variables, m, locs))
    # Newest months first: most useful (overlaps live station data), then work backwards.
    jobs.sort(key=lambda j: j[5], reverse=True)

    calls, fetched, empty, errors = 0, 0, 0, []
    for key, src, model, url, variables, m, locs in jobs:
        if calls >= args.max_calls:
            break
        end = min(month_end(m), today)
        keys = list(locs)
        lats = ",".join(str(locs[k][0]) for k in keys)
        lons = ",".join(str(locs[k][1]) for k in keys)
        q = (f"{url}?latitude={lats}&longitude={lons}&models={model}&hourly={','.join(variables)}"
             f"&wind_speed_unit=kn&timezone=GMT&start_date={m.isoformat()}&end_date={end.isoformat()}")
        try:
            calls += 1
            resp = http_json(q)
            if isinstance(resp, dict):
                if resp.get("error"):
                    raise RuntimeError(resp.get("reason"))
                resp = [resp]
            final = today >= month_end(m) + timedelta(days=8)
            if has_data(resp):
                d = OUT / src / model
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"{m:%Y-%m}.json.gz"
                tmp = p.with_suffix(".tmp")
                with gzip.open(tmp, "wt") as f:
                    json.dump({"source": src, "model": model, "month": f"{m:%Y-%m}", "spots": keys,
                               "fetched_at_utc": datetime.now(timezone.utc).isoformat(), "response": resp}, f)
                tmp.rename(p)
                fetched += 1
            else:
                empty += 1
            state[key] = {"final": final, "has_data": has_data(resp),
                          "fetched_at_utc": datetime.now(timezone.utc).isoformat()}
            STATE_FILE.write_text(json.dumps(state, indent=0))
        except Exception as e:
            errors.append(f"{key}: {e}")
            if "RATE_LIMIT" in str(e):
                break
        time.sleep(args.sleep)

    remaining = len(jobs) - calls
    print(json.dumps({"calls": calls, "saved": fetched, "empty_months": empty,
                      "remaining": max(remaining, 0), "errors": errors[:10]}))


if __name__ == "__main__":
    main()
