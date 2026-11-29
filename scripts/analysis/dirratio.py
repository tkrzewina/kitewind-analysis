import sqlite3, sys, math, statistics as st
from datetime import datetime, timezone, timedelta
from collections import defaultdict
c = sqlite3.connect(sys.argv[1])
CORE = ['ecmwf_ifs025', 'ecmwf_aifs025_single', 'gfs_global', 'icon_global', 'ukmo_global_deterministic_10km']
for spot in ('camber', 'greatstone', 'minnis'):
    raw = defaultdict(list)
    for t, w, d in c.execute("select obs_unixtime, wind_avg_kn, wind_direction_deg from station_history where spot=? and wind_avg_kn is not null", (spot,)):
        raw[round((t-300)/3600)*3600].append((w, d))
    dmax = defaultdict(float)
    for H, v in raw.items(): dmax[H//86400] = max(dmax[H//86400], max(x[0] for x in v))
    obs = {H: st.mean(x[0] for x in v) for H, v in raw.items() if len(v) >= 4 and dmax[H//86400] >= 0.5}
    fc = defaultdict(list)
    for m, vt, ws, wd in c.execute(f"select model, valid_time_utc, wind_speed_10m, wind_direction_10m from forecast_archive where source='previous_runs' and lead_day=1 and spot=? and model in ({','.join('?'*len(CORE))}) and wind_speed_10m is not null and wind_direction_10m is not null", (spot, *CORE)):
        H = int(datetime.fromisoformat(vt).replace(tzinfo=timezone.utc).timestamp())
        if H in obs: fc[H].append((ws, wd))
    bins = defaultdict(lambda: [0.0, 0.0, 0, set()])
    for H, v in fc.items():
        if len(v) < 3: continue
        f = st.mean(x[0] for x in v)
        if f < 8: continue
        sx = sum(x[0]*math.sin(math.radians(x[1])) for x in v); cx = sum(x[0]*math.cos(math.radians(x[1])) for x in v)
        d = math.degrees(math.atan2(sx, cx)) % 360
        b = int(((d+5) % 360)//10)*10
        bins[b][0] += obs[H]; bins[b][1] += f; bins[b][2] += 1; bins[b][3].add(H//86400)
    print(f'\n{spot}: station / forecast speed by forecast direction (lead-1 multi-model mean >= 8 kn)')
    print('  ' + '  '.join(f'{b:03d}:{bins[b][0]/bins[b][1]:.2f}({len(bins[b][3])}d)' if bins[b][2] >= 6 and len(bins[b][3]) >= 3 else f'{b:03d}: --- ' for b in range(0, 360, 10)))
