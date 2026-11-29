#!/usr/bin/env python3
"""Archive airport METAR history (wind, gust, pressure, temperature) from the
Iowa Environmental Mesonet (IEM) ASOS/METAR archive. Free, public, no key.

Why: an independent, long, reliable ground-truth record next to the spots.
Lydd (EGMD) is ~3 km from Greatstone and ~9 km from Camber, reports every
30 minutes around the clock, and has years of history. It covers the gaps
when Windguru station 53 is dead, and gives far more days to learn from.

One request = one station-year. IEM rate-limits bursts ("Too many requests"),
so runs are paced: --max-calls requests per run, --sleep seconds apart.
  - backfill: each year from START_YEAR to last year, once (final once fetched
    after Jan 3 of the following year, so late reports are included)
  - refresh: the current year, if not fetched in the last 20 h

Saves logs/metar/<ICAO>/<YYYY>.csv.gz; db_load.py loads them into metar_obs.
Add stations to STATIONS (e.g. EGMC Southend, LFAT Le Touquet) as needed.
"""
import argparse, gzip, json, time, urllib.request, urllib.error
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "logs" / "metar"
STATE_FILE = OUT / "_state.json"
START_YEAR = 2015

STATIONS = {
    "EGMD": {"name": "Lydd (London Ashford Airport)", "lat": 50.9561, "lon": 0.9392,
             "near_spots": ["greatstone", "camber"]},
}

URL = ("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station={st}"
       "&data=sknt&data=drct&data=gust&data=alti&data=mslp&data=tmpf&data=dwpf"
       "&year1={y1}&month1={m1}&day1={d1}&year2={y2}&month2={m2}&day2={d2}"
       "&tz=Etc/UTC&format=onlycomma&missing=M&trace=T")


def fetch(st, start, end):
    url = URL.format(st=st, y1=start.year, m1=start.month, d1=start.day, y2=end.year, m2=end.month, d2=end.day)
    req = urllib.request.Request(url, headers={"User-Agent": "kitewind-archiver/1.0 (personal analysis)"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read().decode("utf-8", errors="replace")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-calls", type=int, default=2)
    ap.add_argument("--sleep", type=float, default=60.0)
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    now = datetime.now(timezone.utc)
    today = now.date()

    jobs = []
    for st in STATIONS:
        key = f"{st}:{today.year}"
        last = state.get(key, {}).get("fetched_at_utc")
        if not last or now - datetime.fromisoformat(last) > timedelta(hours=20):
            jobs.append((st, today.year))
        for y in range(today.year - 1, START_YEAR - 1, -1):   # newest first
            if not state.get(f"{st}:{y}", {}).get("final"):
                jobs.append((st, y))

    done, errors = [], []
    for i, (st, y) in enumerate(jobs[:args.max_calls]):
        if i:
            time.sleep(args.sleep)
        start = date(y, 1, 1)
        end = date(y + 1, 1, 1) if y < today.year else today + timedelta(days=1)   # end is exclusive
        try:
            text = fetch(st, start, end)
        except urllib.error.HTTPError as e:
            errors.append(f"{st}:{y}: HTTP {e.code}")
            if e.code == 429:
                break
            continue
        except Exception as e:
            errors.append(f"{st}:{y}: {e}")
            continue
        if not text.startswith("station,valid"):
            errors.append(f"{st}:{y}: unexpected reply {text[:80]!r}")
            if "Too many requests" in text:
                break
            continue
        rows = text.count("\n") - 1
        d = OUT / st
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{y}.csv.gz"
        tmp = p.with_suffix(".tmp")
        with gzip.open(tmp, "wt") as f:
            f.write(text)
        tmp.rename(p)
        final = y < today.year and today >= date(y + 1, 1, 3)
        state[f"{st}:{y}"] = {"final": final, "rows": rows, "fetched_at_utc": datetime.now(timezone.utc).isoformat()}
        STATE_FILE.write_text(json.dumps(state, indent=0))
        done.append({"station": st, "year": y, "rows": rows, "final": final})

    remaining = sum(1 for st, y in jobs[args.max_calls:] if y != today.year)
    print(json.dumps({"fetched": done, "remaining_backfill_years": remaining, "errors": errors}))


if __name__ == "__main__":
    main()
