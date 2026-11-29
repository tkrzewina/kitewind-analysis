import sqlite3, sys, math, statistics as st
from collections import defaultdict
c = sqlite3.connect(sys.argv[1])
# Lydd hourly (reports within +-30 min of the hour)
ly = defaultdict(list)
for t, w, d in c.execute("select obs_unixtime, wind_kn, wind_dir_deg from metar_obs where station='EGMD' and wind_kn is not null"):
    ly[round(t/3600)*3600].append((w, d))
per_day = defaultdict(int)
for H in ly: per_day[H//86400] += 1
full = sum(1 for v in per_day.values() if v >= 22)
print(f'Lydd: {len(ly)} hours, {len(per_day)} days, {full} days with >=22 of 24 hours ({full/len(per_day):.0%})')
for spot in ('camber', 'greatstone', 'minnis'):
    raw = defaultdict(list)
    for t, w in c.execute("select obs_unixtime, wind_avg_kn from station_history where spot=? and wind_avg_kn is not null", (spot,)):
        raw[round((t-300)/3600)*3600].append(w)
    dmax = defaultdict(float)
    for H, v in raw.items(): dmax[H//86400] = max(dmax[H//86400], max(v))
    obs = {H: st.mean(v) for H, v in raw.items() if len(v) >= 4 and dmax[H//86400] >= 0.5}
    pairs = []
    for H, o in obs.items():
        v = ly.get(H)
        if not v: continue
        w = st.mean(x[0] for x in v); ds = [x[1] for x in v if x[1] is not None and x[0] > 0]
        if not ds: continue
        d = math.degrees(math.atan2(sum(math.sin(math.radians(x)) for x in ds), sum(math.cos(math.radians(x)) for x in ds))) % 360
        pairs.append((w, o, d))
    hi = [(w, o, d) for w, o, d in pairs if w >= 8]
    r = st.correlation([p[0] for p in pairs], [p[1] for p in pairs])
    print(f'\n{spot}: {len(pairs)} overlapping hours, correlation {r:.2f}; station/Lydd speed ratio by Lydd direction (Lydd >= 8 kn):')
    bins = defaultdict(lambda: [0.0, 0.0, 0])
    for w, o, d in hi:
        b = int(((d+15) % 360)//30)*30; bins[b][0] += o; bins[b][1] += w; bins[b][2] += 1
    print('  ' + '  '.join(f'{b:03d}:{bins[b][0]/bins[b][1]:.2f}(n{bins[b][2]})' if bins[b][2] >= 15 else f'{b:03d}:--' for b in range(0, 360, 30)))
