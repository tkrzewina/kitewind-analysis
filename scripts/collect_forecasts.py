#!/usr/bin/env python3
"""Archive full hourly model output for every spot, every model run.

Run this hourly. For each model it checks Open-Meteo's metadata for the latest
model run and only downloads when a new run is available, so every run is
captured once. Raw responses are saved gzipped under
logs/forecast_hourly_raw/{deterministic,ensemble,marine}/<model>/<run>.json.gz
(source of truth); db_load.py loads them into kitewind.db.

No Claude/model calls: plain HTTP + files.
"""
import gzip, json, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / "settings.json").read_text())
RAW = ROOT / "logs" / "forecast_hourly_raw"
STATE_FILE = RAW / "_state.json"
META_URL = "https://api.open-meteo.com/data/{id}/static/meta.json"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"

# (Open-Meteo API model id, metadata id or None, fallback interval hours if no usable metadata)
DETERMINISTIC = [
    ("meteofrance_arome_france_hd", "meteofrance_arome_france_hd", 3),
    ("meteofrance_arome_france", "meteofrance_arome_france0025", 3),
    ("meteofrance_arpege_europe", "meteofrance_arpege_europe", 6),
    ("ecmwf_ifs025", "ecmwf_ifs025", 6),
    ("ecmwf_aifs025_single", "ecmwf_aifs025_single", 6),
    ("gfs_global", "ncep_gfs025", 6),
    ("icon_eu", "dwd_icon_eu", 3),
    ("icon_d2", "dwd_icon_d2", 3),
    ("icon_global", "dwd_icon", 6),
    ("ukmo_uk_deterministic_2km", "ukmo_uk_deterministic_2km", 1),
    ("ukmo_global_deterministic_10km", "ukmo_global_deterministic_10km", 6),
    ("knmi_harmonie_arome_europe", "knmi_harmonie_arome_europe", 1),
    ("dmi_harmonie_arome_europe", "dmi_harmonie_arome_europe", 3),
]
DET_VARS = ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m",
            "wind_speed_80m", "wind_direction_80m", "wind_speed_100m", "wind_direction_100m",
            "temperature_2m", "dew_point_2m", "pressure_msl", "cloud_cover", "precipitation",
            "cape", "boundary_layer_height", "visibility", "weather_code"]

ENSEMBLES = [
    ("ecmwf_ifs025", "ecmwf_ifs025_ensemble", 6),
    ("ecmwf_aifs025", "ecmwf_aifs025_ensemble", 6),
    ("gfs025", "ncep_gefs025", 6),
    ("icon_eu", None, 6),
    ("icon_d2", None, 3),
    ("icon_global", None, 12),
    ("ukmo_global_ensemble_20km", "ukmo_global_ensemble_20km", 6),
    ("ukmo_uk_ensemble_2km", "ukmo_uk_ensemble_2km", 3),
    ("gem_global", None, 12),
]
ENS_VARS = ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m"]

MARINE_VARS = ["wave_height", "wave_direction", "wave_period", "wind_wave_height", "wind_wave_direction",
               "swell_wave_height", "swell_wave_direction", "swell_wave_period", "sea_surface_temperature",
               "sea_level_height_msl", "ocean_current_velocity", "ocean_current_direction"]
MARINE_INTERVAL_H = 6

META_STALE_AFTER_H = 48  # metadata older than this is treated as unusable -> interval fallback


def spots():
    keys = list(SETTINGS["spots"])
    return keys, [SETTINGS["spots"][k]["lat"] for k in keys], [SETTINGS["spots"][k]["lon"] for k in keys]


def http_json(url, timeout=90, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "kitewind-archiver/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < tries - 1:
                time.sleep(30 * (attempt + 1))
                continue
            body = e.read()[:300].decode(errors="replace")
            raise RuntimeError(f"HTTP {e.code}: {body}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise


def meta(meta_id, now):
    if not meta_id:
        return None
    try:
        m = http_json(META_URL.format(id=meta_id), timeout=20)
    except Exception:
        return None
    init = m.get("last_run_initialisation_time")
    if not init:
        return None
    init_dt = datetime.fromtimestamp(init, timezone.utc)
    if now - init_dt > timedelta(hours=META_STALE_AFTER_H):
        return None
    return {"init": init_dt, "available": m.get("last_run_availability_time")}


def stamp(dt):
    return dt.strftime("%Y%m%dT%H%MZ")


def save(kind, model, run_key, payload):
    d = RAW / kind / model
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{run_key}.json.gz"
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        json.dump(payload, f)
    tmp.rename(p)
    return p


def due(state_key, state, now, meta_info, interval_h):
    """Return (should_fetch, run_key, model_run_utc or None)."""
    st = state.get(state_key, {})
    if meta_info:
        init = meta_info["init"]
        if st.get("last_init") == init.isoformat():
            return False, None, None
        return True, stamp(init), init
    last = st.get("last_fetch")
    if last and now - datetime.fromisoformat(last) < timedelta(hours=interval_h) - timedelta(minutes=5):
        return False, None, None
    return True, "fetch-" + stamp(now), None


def collect(kind, base_url, models, variables, now, state, results, extra=""):
    keys, lats, lons = spots()
    for api_id, meta_id, interval in models:
        state_key = f"{kind}:{api_id}"
        try:
            mi = meta(meta_id, now)
            go, run_key, run_dt = due(state_key, state, now, mi, interval)
            if not go:
                results["skipped"].append(state_key)
                continue
            url = (f"{base_url}?latitude={','.join(map(str, lats))}&longitude={','.join(map(str, lons))}"
                   f"&models={api_id}&hourly={','.join(variables)}&wind_speed_unit=kn&timezone=GMT"
                   f"&forecast_days=16{extra}")
            resp = http_json(url)
            if isinstance(resp, dict):
                if resp.get("error"):
                    raise RuntimeError(resp.get("reason"))
                resp = [resp]
            payload = {"kind": kind, "model": api_id, "fetched_at_utc": now.isoformat(),
                       "model_run_utc": run_dt.isoformat() if run_dt else None,
                       "spots": keys, "response": resp}
            save(kind, api_id, run_key, payload)
            state[state_key] = {"last_init": run_dt.isoformat() if run_dt else state.get(state_key, {}).get("last_init"),
                                "last_fetch": now.isoformat()}
            results["fetched"].append(f"{state_key}@{run_key}")
            time.sleep(1)
        except Exception as e:
            results["errors"].append(f"{state_key}: {e}")


def collect_marine(now, state, results):
    keys, lats, lons = spots()
    st = state.get("marine", {})
    last = st.get("last_fetch")
    if last and now - datetime.fromisoformat(last) < timedelta(hours=MARINE_INTERVAL_H) - timedelta(minutes=5):
        results["skipped"].append("marine")
        return
    try:
        url = (f"{MARINE_URL}?latitude={','.join(map(str, lats))}&longitude={','.join(map(str, lons))}"
               f"&hourly={','.join(MARINE_VARS)}&timezone=GMT&forecast_days=16")
        resp = http_json(url)
        if isinstance(resp, dict):
            if resp.get("error"):
                raise RuntimeError(resp.get("reason"))
            resp = [resp]
        run_key = "fetch-" + stamp(now)
        save("marine", "marine", run_key, {"kind": "marine", "model": "marine", "fetched_at_utc": now.isoformat(),
                                           "model_run_utc": None, "spots": keys, "response": resp})
        state["marine"] = {"last_fetch": now.isoformat()}
        results["fetched"].append(f"marine@{run_key}")
    except Exception as e:
        results["errors"].append(f"marine: {e}")


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    RAW.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    results = {"run_at_utc": now.isoformat(), "fetched": [], "skipped": [], "errors": []}
    collect("deterministic", FORECAST_URL, DETERMINISTIC, DET_VARS, now, state, results)
    collect("ensemble", ENSEMBLE_URL, ENSEMBLES, ENS_VARS, now, state, results)
    collect_marine(now, state, results)
    STATE_FILE.write_text(json.dumps(state, indent=1))
    print(json.dumps({k: (v if k != "skipped" else len(v)) for k, v in results.items()}))
    # Only fail the job if nothing worked at all (partial model outages are normal).
    sys.exit(1 if results["errors"] and not results["fetched"] and not results["skipped"] else 0)


if __name__ == "__main__":
    main()
