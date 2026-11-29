#!/usr/bin/env python3
"""Slowly archive Windguru 10-minute station history, ONE request per run.

Personal, non-commercial analysis. Uses the same Windguru
endpoint family the skill already polls for live data. Deliberately gentle:
schedule this hourly, and each run makes at most one HTTP request.

Each run does the first pending task:
  1. refresh: re-fetch the current month for a station if not refreshed in 20h
     (keeps the archive complete; also on the 1st-3rd re-fetch last month once more)
  2. backfill: fetch the newest month not yet archived, walking backwards until
     STOP_AFTER_EMPTY consecutive empty months (= start of that station's history).

Saves logs/station_history/<station_id>/<YYYY-MM>.json.gz; db_load.py loads them.
"""
import gzip, json, sys, urllib.request
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / "settings.json").read_text())
OUT = ROOT / "logs" / "station_history"
STATE_FILE = OUT / "_state.json"
URL = ("https://www.windguru.cz/int/iapi.php?q=station_data&id_station={id}"
       "&from={start}T00:00:00&to={end}T23:59:59&avg_minutes=10")
REFERER = "https://www.windguru.cz/station/{id}"
STOP_AFTER_EMPTY = 4
EARLIEST = date(2010, 1, 1)
BACKFILL_TIE_BREAK = ["greatstone", "minnis", "camber"]


def month_start(d):
    return date(d.year, d.month, 1)


def prev_month(d):
    return date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)


def month_end(d):
    nxt = date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)
    return nxt - timedelta(days=1)


def stations():
    out = {}
    for spot, cfg in SETTINGS["spots"].items():
        if cfg.get("station_id"):
            out[str(cfg["station_id"])] = spot
    # analysis-only stations (archived and analysed, never scored or alerted)
    for name, cfg in SETTINGS.get("analysis_stations", {}).items():
        if isinstance(cfg, dict) and cfg.get("station_id"):
            out[str(cfg["station_id"])] = name
    return out


def fetch(sid, m, today):
    end = min(month_end(m), today)
    req = urllib.request.Request(URL.format(id=sid, start=m.isoformat(), end=end.isoformat()),
                                 headers={"Referer": REFERER.format(id=sid),
                                          "User-Agent": "Mozilla/5.0 (kitewind personal archive)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read())
    n = len(data.get("unixtime", [])) if isinstance(data, dict) else 0
    return data, n


def save(sid, spot, m, data):
    d = OUT / sid
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{m:%Y-%m}.json.gz"
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        json.dump({"station_id": int(sid), "spot": spot, "month": f"{m:%Y-%m}",
                   "fetched_at_utc": datetime.now(timezone.utc).isoformat(), "data": data}, f)
    tmp.rename(p)


def next_task(state, now, today):
    sts = stations()
    # 1. refresh recent months
    for sid in sts:
        st = state.setdefault(sid, {"done": [], "empty_streak": 0, "backfill_complete": False, "next_back": None})
        last = st.get("last_refresh")
        if not last or now - datetime.fromisoformat(last) > timedelta(hours=20):
            return ("refresh", sid, month_start(today))
        if today.day <= 3 and st.get("prev_month_final") != f"{prev_month(month_start(today)):%Y-%m}":
            return ("refresh_prev", sid, prev_month(month_start(today)))
    # 2. backfill: across all stations, the newest missing month goes first, so every station
    #    covers the forecast-archive era (2024+) before any goes further back. Ties go to the
    #    highest-priority spot (BACKFILL_TIE_BREAK). Still one request per run.
    cands = []
    for sid, spot in sts.items():
        st = state[sid]
        if st["backfill_complete"]:
            continue
        m = date.fromisoformat(st["next_back"]) if st.get("next_back") else prev_month(month_start(today))
        if m < EARLIEST:
            st["backfill_complete"] = True
            continue
        rank = BACKFILL_TIE_BREAK.index(spot) if spot in BACKFILL_TIE_BREAK else len(BACKFILL_TIE_BREAK)
        cands.append((-m.toordinal(), rank, sid, m))
    if cands:
        _, _, sid, m = min(cands)
        return ("backfill", sid, m)
    return None


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    now = datetime.now(timezone.utc)
    today = now.date()
    task = next_task(state, now, today)
    if not task:
        print(json.dumps({"task": None, "note": "nothing pending"}))
        STATE_FILE.write_text(json.dumps(state, indent=1))
        return
    kind, sid, m = task
    spot = stations()[sid]
    st = state[sid]
    try:
        data, n = fetch(sid, m, today)
    except Exception as e:
        st["last_error"] = f"{now.isoformat()} {kind} {m:%Y-%m}: {e}"
        STATE_FILE.write_text(json.dumps(state, indent=1))
        print(json.dumps({"task": kind, "station": sid, "month": f"{m:%Y-%m}", "error": str(e)}))
        sys.exit(1)
    if n:
        save(sid, spot, m, data)
    if kind == "refresh":
        st["last_refresh"] = now.isoformat()
    elif kind == "refresh_prev":
        st["prev_month_final"] = f"{m:%Y-%m}"
    else:
        if n:
            st["done"].append(f"{m:%Y-%m}")
            st["empty_streak"] = 0
        else:
            st["empty_streak"] += 1
            if st["empty_streak"] >= STOP_AFTER_EMPTY:
                st["backfill_complete"] = True
        st["next_back"] = prev_month(m).isoformat()
    STATE_FILE.write_text(json.dumps(state, indent=1))
    print(json.dumps({"task": kind, "station": sid, "month": f"{m:%Y-%m}", "rows": n,
                      "backfill_complete": st["backfill_complete"]}))


if __name__ == "__main__":
    main()
