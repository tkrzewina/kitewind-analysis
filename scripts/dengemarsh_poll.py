#!/usr/bin/env python3
"""Record the Dengemarsh weather station (https://www.thejonesgroup.co.uk), one reading per run.

The site publishes a Weather Display / Cumulus `clientraw.txt` (space-separated) and keeps no
long archive, so history is built by polling. Run every 10 minutes from cron (the site's own page
polls every 5 s, so this is very gentle). See GitHub issue #16.

Appends {"fetched_at_utc", "raw"} to logs/dengemarsh/<YYYY-MM-DD>.jsonl (UTC date);
db_load.py parses it into dengemarsh_obs.
"""
import json, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "logs" / "dengemarsh"
URL = "https://www.thejonesgroup.co.uk/clientraw.txt"


def main():
    now = datetime.now(timezone.utc)
    req = urllib.request.Request(URL, headers={"User-Agent": "kitewind-archiver/1.0 (personal analysis)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode("utf-8", errors="replace").strip()
    if not raw.startswith("12345 "):
        print(json.dumps({"ok": False, "error": f"unexpected reply {raw[:60]!r}"}))
        raise SystemExit(1)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / f"{now:%Y-%m-%d}.jsonl", "a") as f:
        f.write(json.dumps({"fetched_at_utc": now.isoformat(), "raw": raw}) + "\n")
    print(json.dumps({"ok": True}))


if __name__ == "__main__":
    main()
