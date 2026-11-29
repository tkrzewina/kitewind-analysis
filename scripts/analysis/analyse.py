import sqlite3, json, math, sys
from datetime import datetime, date, timedelta, timezone
from collections import defaultdict
import statistics as st

DB = sys.argv[1]; SET = json.load(open(sys.argv[2]))
c = sqlite3.connect(DB)
spots = SET['spots']
CATS = [(27, 'awesome'), (22, 'great'), (18, 'kitable'), (12, 'foilable'), (0, 'not_kitable')]
CI = {n: i for i, (_, n) in enumerate(reversed(CATS))}  # not_kitable=0 .. awesome=4

def sun(d, lat, lon):
    n = d.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    decl = 0.006918 - 0.399912*math.cos(g) + 0.070257*math.sin(g) - 0.006758*math.cos(2*g) + 0.000907*math.sin(2*g)
    eq = 229.18*(0.000075 + 0.001868*math.cos(g) - 0.032077*math.sin(g) - 0.014615*math.cos(2*g) - 0.040849*math.sin(2*g))
    la = math.radians(lat)
    ha = math.degrees(math.acos(math.cos(math.radians(90.833))/(math.cos(la)*math.cos(decl)) - math.tan(la)*math.tan(decl)))
    noon = 720 - 4*lon - eq
    return (noon - 4*ha)/60, (noon + 4*ha)/60  # UTC hours

def good(dirv, rngs):
    return dirv is not None and any(a <= dirv <= b for a, b in rngs)

def cat(v):
    for t, n in CATS:
        if v >= t: return n

# station -> hourly (mean of 10-min avgs, vector-mean dir) for hours with >=4 obs
obs = {}
for spot in spots:
    h = defaultdict(list)
    for t, w, d in c.execute("select obs_unixtime, wind_avg_kn, wind_direction_deg from station_history where spot=? and wind_avg_kn is not null", (spot,)):
        dt = datetime.fromtimestamp(t, timezone.utc)
        # 10-min avg labelled at end; assign to hour it falls in (obs at :00 belongs to previous hour)
        key = (dt - timedelta(minutes=1)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)  # hour-ending, matches Open-Meteo convention (value at HH = preceding hour)
        h[key].append((w, d))
    dmax = defaultdict(float)
    for k, v in h.items():
        dmax[k.date()] = max(dmax[k.date()], max(x[0] for x in v))
    out = {}
    for k, v in h.items():
        if dmax[k.date()] < 0.5: continue  # dead sensor day (all zeros)
        if len(v) < 4: continue
        ws = [x[0] for x in v]
        ds = [x[1] for x in v if x[1] is not None]
        dm = None
        if ds:
            sx = sum(math.sin(math.radians(x)) for x in ds); cx = sum(math.cos(math.radians(x)) for x in ds)
            dm = math.degrees(math.atan2(sx, cx)) % 360
        out[k] = (st.mean(ws), dm, max(ws))
    obs[spot] = out

def daylight_hours(spot, dset):
    lat, lon = spots[spot]['lat'], spots[spot]['lon']
    byday = defaultdict(list)
    for k in dset:
        sr, ss = sun(k.date(), lat, lon)
        hr = k.hour + k.minute/60
        if sr + 0.5 <= hr <= ss + 0.5:  # hour-ending inside daylight
            byday[k.date()].append(k)
    return byday

def label_day(vals, rngs):
    # vals: list of (speed, dir). highest cat with >=2 hours >= threshold and good dir
    for t, n in CATS:
        if t == 0: return n
        if sum(1 for s, d in vals if s >= t and good(d, rngs)) >= 2: return n

R = {'coverage': {}, 'hourly': {}, 'daily': {}, 'climatology': {}}

# station day labels
truth = {}
for spot in spots:
    rngs = spots[spot]['good_dirs_deg']
    bd = daylight_hours(spot, obs[spot])
    lab = {}
    for d, ks in bd.items():
        sr, ss = sun(d, spots[spot]['lat'], spots[spot]['lon'])
        if len(ks) < 0.75 * (ss - sr): continue  # need 75% daylight coverage
        lab[d] = label_day([obs[spot][k][:2] for k in ks], rngs)
    truth[spot] = lab
    months = defaultdict(lambda: defaultdict(int))
    for d, l in lab.items(): months[d.strftime('%Y-%m')][l] += 1
    R['climatology'][spot] = {m: dict(v) for m, v in sorted(months.items())}
    R['coverage'][spot] = {'hours': len(obs[spot]), 'labelled_days': len(lab)}

# forecasts
fc = defaultdict(dict)  # (model,lead,spot) -> {dt:(ws,dir)}
for model, lead, spot, vt, ws, wd in c.execute(
        "select model, lead_day, spot, valid_time_utc, wind_speed_10m, wind_direction_10m from forecast_archive where source='previous_runs' and wind_speed_10m is not null"):
    fc[(model, lead, spot)][datetime.fromisoformat(vt).replace(tzinfo=timezone.utc)] = (ws, wd)

for (model, lead, spot), series in fc.items():
    o = obs[spot]; rngs = spots[spot]['good_dirs_deg']
    bd = daylight_hours(spot, o)
    pairs = [(series[k][0], o[k][0]) for ks in bd.values() for k in ks if k in series]
    if len(pairs) < 200: continue
    err = [f - a for f, a in pairs]
    # skill in the range that matters (observed >= 12kn)
    hi = [f - a for f, a in pairs if a >= 12]
    fm, am = st.mean(f for f, _ in pairs), st.mean(a for _, a in pairs)
    # linear fit obs = a*fc + b
    sxx = sum((f-fm)**2 for f, _ in pairs); sxy = sum((f-fm)*(a-am) for f, a in pairs)
    slope = sxy/sxx; icpt = am - slope*fm
    R['hourly'][f'{spot}|{model}|{lead}'] = dict(n=len(pairs), bias=round(st.mean(err), 2), mae=round(st.mean(abs(e) for e in err), 2),
        bias_12plus=round(st.mean(hi), 2) if hi else None, mae_12plus=round(st.mean(abs(e) for e in hi), 2) if hi else None, n_12plus=len(hi),
        corr=round(sxy/math.sqrt(sxx*sum((a-am)**2 for _, a in pairs)), 3), fit_slope=round(slope, 3), fit_icpt=round(icpt, 2))
    # daily category from forecast (raw)
    hits = within1 = n = 0; conf = defaultdict(int); kitable_tp = kitable_fp = kitable_fn = 0
    for d, lab in truth[spot].items():
        ks = [k for k in bd.get(d, []) if k in series]
        if len(ks) < 4: continue
        pl = label_day([series[k] for k in ks], rngs)
        n += 1; hits += pl == lab; within1 += abs(CI[pl] - CI[lab]) <= 1
        conf[f'{lab}->{pl}'] += 1
        pk, ak = CI[pl] >= 2, CI[lab] >= 2
        kitable_tp += pk and ak; kitable_fp += pk and not ak; kitable_fn += ak and not pk
    if n:
        R['daily'][f'{spot}|{model}|{lead}'] = dict(n=n, exact=round(hits/n, 3), within1=round(within1/n, 3),
            kitable_days_obs=kitable_tp+kitable_fn, kitable_tp=kitable_tp, kitable_fp=kitable_fp, kitable_fn=kitable_fn, confusion=dict(conf))

R['corrected'] = {}
for (model, lead, spot), series in fc.items():
    o = obs[spot]; rngs = spots[spot]['good_dirs_deg']; bd = daylight_hours(spot, o)
    days = sorted(d for d in truth[spot] if d in bd)
    if len(days) < 60: continue
    cut = days[len(days)//2]
    tr = [(series[k][0], o[k][0]) for d in days if d < cut for k in bd[d] if k in series]
    if len(tr) < 200: continue
    fm = st.mean(f for f, _ in tr); am = st.mean(a for _, a in tr)
    sl = sum((f-fm)*(a-am) for f, a in tr) / sum((f-fm)**2 for f, _ in tr); ic = am - sl*fm
    res = {}
    for tag, fn in (('raw', lambda x: x), ('corr', lambda x: sl*x+ic)):
        n = ex = w1 = tp = fp = fnn = 0
        for d in days:
            if d < cut: continue
            ks = [k for k in bd[d] if k in series]
            if len(ks) < 4: continue
            pl = label_day([(fn(series[k][0]), series[k][1]) for k in ks], rngs); lab = truth[spot][d]
            n += 1; ex += pl == lab; w1 += abs(CI[pl]-CI[lab]) <= 1
            pk, ak = CI[pl] >= 2, CI[lab] >= 2; tp += pk and ak; fp += pk and not ak; fnn += ak and not pk
        res[tag] = dict(n=n, exact=round(ex/n, 3), within1=round(w1/n, 3), kit_obs=tp+fnn, kit_tp=tp, kit_fp=fp)
    res['fit'] = f'{sl:.2f}x+{ic:.1f}'; res['test_from'] = str(cut)
    R['corrected'][f'{spot}|{model}|{lead}'] = res

json.dump(R, open(sys.argv[3], 'w'), indent=1, default=str)
