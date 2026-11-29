"""Camber: do long-range forecast patterns predict the day category beyond simple scaling?
Pure python (no numpy). Usage: python3 -I patterns.py kitewind.db settings.json out.json
"""
import sqlite3, json, math, sys, random
from datetime import datetime, date, timedelta, timezone
from collections import defaultdict
import statistics as st

DB, SETP, OUT = sys.argv[1:4]
SPOT = 'camber'
c = sqlite3.connect(DB); S = json.load(open(SETP)); cfg = S['spots'][SPOT]
LAT, LON, RNG = cfg['lat'], cfg['lon'], cfg['good_dirs_deg']
CORE = ['ecmwf_ifs025', 'ecmwf_aifs025_single', 'gfs_global']           # leads 1-7
GLOB = CORE + ['icon_global', 'ukmo_global_deterministic_10km']          # leads 1-6
GUSTM = ['gfs_global', 'icon_global', 'ukmo_global_deterministic_10km']
random.seed(1)
R = {}

def cat(v): return 4 if v >= 27 else 3 if v >= 22 else 2 if v >= 18 else 1 if v >= 12 else 0
def good(d): return d is not None and any(a <= d <= b for a, b in RNG)
def vmean(ds, ws=None):
    ws = ws or [1]*len(ds)
    sx = sum(w*math.sin(math.radians(d)) for d, w in zip(ds, ws)); cx = sum(w*math.cos(math.radians(d)) for d, w in zip(ds, ws))
    return math.degrees(math.atan2(sx, cx)) % 360
def sun(d):
    g = 2*math.pi/365*(d.timetuple().tm_yday-1)
    decl = 0.006918-0.399912*math.cos(g)+0.070257*math.sin(g)-0.006758*math.cos(2*g)+0.000907*math.sin(2*g)-0.002697*math.cos(3*g)+0.00148*math.sin(3*g)
    eq = 229.18*(0.000075+0.001868*math.cos(g)-0.032077*math.sin(g)-0.014615*math.cos(2*g)-0.040849*math.sin(2*g))
    la = math.radians(LAT)
    ha = math.degrees(math.acos(math.cos(math.radians(90.833))/(math.cos(la)*math.cos(decl))-math.tan(la)*math.tan(decl)))
    noon = 720-4*LON-eq
    return (noon-4*ha)/60, (noon+4*ha)/60
def dl_hours(d):
    sr, ss = sun(d)
    base = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return [base+timedelta(hours=h) for h in range(24) if sr <= h <= ss]
def second(vals): s = sorted(vals, reverse=True); return s[1] if len(s) >= 2 else 0.0
def P(t): return datetime.fromisoformat(t).replace(tzinfo=timezone.utc)

# ---------- station: hourly means centred on the hour ----------
raw = defaultdict(list)
for t, w, d in c.execute("select obs_unixtime, wind_avg_kn, wind_direction_deg from station_history where spot=? and wind_avg_kn is not null", (SPOT,)):
    H = datetime.fromtimestamp(round((t-300)/3600)*3600, timezone.utc)
    raw[H].append((w, d))
dmax = defaultdict(float)
for H, v in raw.items(): dmax[H.date()] = max(dmax[H.date()], max(x[0] for x in v))
obs = {}
for H, v in raw.items():
    if len(v) < 4 or dmax[H.date()] < 0.5: continue          # dead-sensor days dropped
    ds = [x[1] for x in v if x[1] is not None]
    obs[H] = (st.mean(x[0] for x in v), vmean(ds) if ds else None)

truth = {}
for d in sorted({H.date() for H in obs}):
    hs = dl_hours(d); have = [h for h in hs if h in obs]
    if len(have) < 0.75*len(hs): continue
    sc = second([obs[h][0] for h in have if good(obs[h][1])])
    truth[d] = dict(score=sc, cat=cat(sc))
R['n_days'] = len(truth); R['cat_counts'] = {k: sum(1 for v in truth.values() if v['cat'] == k) for k in range(5)}

# ---------- forecasts (previous runs) ----------
fc = defaultdict(dict)  # (model, lead) -> {H: (ws, wd, gust)}
for m, L, vt, ws, wd, gu in c.execute(
        f"select model, lead_day, valid_time_utc, wind_speed_10m, wind_direction_10m, wind_gusts_10m from forecast_archive "
        f"where source='previous_runs' and spot=? and model in ({','.join('?'*len(GLOB))}) and wind_speed_10m is not null", (SPOT, *GLOB)):
    fc[(m, L)][P(vt)] = (ws, wd, gu)

def fday(m, L, d):
    s = fc.get((m, L)); hs = dl_hours(d)
    if not s: return None
    v = [s[h] for h in hs if h in s]
    if len(v) < 0.75*len(hs): return None
    gd = [x[0] for x in v if good(x[1])]
    gf = [x[2]/x[0] for x in v if x[2] is not None and x[0] >= 8]
    return dict(score=second(gd), anydir=second([x[0] for x in v]), dur15=sum(1 for x in gd if x >= 15),
                gustf=st.mean(gf) if gf else None, dir=vmean([x[1] for x in v if x[1] is not None], [x[0]**2 for x in v if x[1] is not None]) if any(x[1] is not None for x in v) else None)

# ---------- day-0 weather (IFS historical = what the weather actually did) ----------
hist = {}
for vt, pr, t2, pm, cc in c.execute("select valid_time_utc, precipitation, temperature_2m, pressure_msl, cloud_cover from forecast_archive "
                                    "where source='historical' and model='ecmwf_ifs025' and spot=?", (SPOT,)):
    hist[P(vt)] = (pr, t2, pm, cc)
SSTM = [9.0, 8.0, 8.0, 9.5, 12.0, 15.0, 17.0, 18.0, 17.5, 15.5, 12.5, 10.5]  # approx eastern Channel monthly mean SST
def sst(d):
    x = (d.timetuple().tm_yday - 15)/30.44; i = math.floor(x) % 12; f = x - math.floor(x)
    return SSTM[i]*(1-f) + SSTM[(i+1) % 12]*f

# ---------- tides: M2 + half-monthly inequality fitted to the 2 weeks of model lows ----------
SYN = 29.530588853; NM = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc); TM2 = 12.4206012
def moon_age(t): return ((t-NM).total_seconds()/86400) % SYN
lows = sorted({P(r[0]) for r in c.execute("select distinct time_local from tide_lows where spot=? and kind='low'", (SPOT,))})
cl = []
for t in lows:
    if cl and (t-cl[-1][-1]).total_seconds() < 3*3600: cl[-1].append(t)
    else: cl.append([t])
lows = [datetime.fromtimestamp(st.mean(x.timestamp() for x in g), timezone.utc) for g in cl]
tref = lows[0]
rows = []
for t in lows:
    hrs = (t-tref).total_seconds()/3600; k = round(hrs/TM2); a = 4*math.pi*moon_age(t)/SYN
    rows.append(([1.0, math.sin(a), math.cos(a)], hrs-k*TM2))
def solve(A, b):
    n = len(b); M = [row[:]+[bb] for row, bb in zip(A, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i])); M[i], M[p] = M[p], M[i]
        for r in range(n):
            if r != i and M[i][i]:
                f = M[r][i]/M[i][i]; M[r] = [x-f*y for x, y in zip(M[r], M[i])]
    return [M[i][n]/M[i][i] for i in range(n)]
AtA = [[sum(r[0][i]*r[0][j] for r in rows) for j in range(3)] for i in range(3)]
Atb = [sum(r[0][i]*r[1] for r in rows) for i in range(3)]
c0, ta, tb = solve(AtA, Atb)
res = [y-(c0+ta*x[1]+tb*x[2]) for x, y in rows]
R['tide_fit'] = dict(n_lows=len(lows), offset_h=round(c0, 2), priming_amp_h=round(math.hypot(ta, tb), 2), rms_h=round(math.sqrt(st.mean(r*r for r in res)), 2))
def tide_phase(t):
    hrs = (t-tref).total_seconds()/3600; k = round((hrs-c0)/TM2)
    best = None
    for kk in (k-1, k, k+1):
        t0 = tref+timedelta(hours=kk*TM2+c0); a = 4*math.pi*moon_age(t0)/SYN
        lt = t0+timedelta(hours=ta*math.sin(a)+tb*math.cos(a))
        ph = (t-lt).total_seconds()/3600
        if best is None or abs(ph) < abs(best): best = ph
    return best      # hours after (+) / before (-) nearest low
def springs(t): return math.cos(4*math.pi*(moon_age(t)-1.75)/SYN)   # +1 springs, -1 neaps
# sanity: low heights should be lower (more negative) at springs
hh = [(springs(P(t)), h) for t, h in c.execute("select time_local, avg(height_m) from tide_lows where spot=? group by time_local", (SPOT,))]
R['tide_fit']['corr_springs_vs_low_height'] = round(st.correlation([a for a, _ in hh], [b for _, b in hh]), 2)

# ---------- helpers ----------
def boot_ci(items, stat, reps=500):
    """items: dict block -> list of values; stat(list)->float. block bootstrap."""
    keys = list(items); out = []
    for _ in range(reps):
        v = []
        for k in random.choices(keys, k=len(keys)): v.extend(items[k])
        if v: out.append(stat(v))
    out.sort(); return round(out[int(.025*len(out))], 2), round(out[int(.975*len(out))-1], 2)

def sector8(d): return ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][int(((d+22.5) % 360)//45)]

# ========== A. hourly residuals: is the station/forecast gap condition-dependent? ==========
R['hourly'] = {}
for L in (1, 3, 5):
    pts = []
    for d in truth:
        for h in dl_hours(d):
            if h not in obs: continue
            v = [fc[(m, L)][h] for m in CORE if h in fc.get((m, L), {})]
            if len(v) < 2: continue
            f = st.mean(x[0] for x in v)
            if f < 8: continue
            fd = vmean([x[1] for x in v if x[1] is not None]); hi = hist.get(h)
            pts.append(dict(d=d, h=h, f=f, o=obs[h][0], fd=fd, pr=hi[0] if hi else None, t2=hi[1] if hi else None))
    fm = st.mean(p['f'] for p in pts); om = st.mean(p['o'] for p in pts)
    a = sum((p['f']-fm)*(p['o']-om) for p in pts)/sum((p['f']-fm)**2 for p in pts); b = om-a*fm
    for p in pts: p['r'] = p['o']-(a*p['f']+b)
    def bins(p):
        out = {}
        out['dir'] = sector8(p['fd']) + ('*' if good(p['fd']) else '')
        out['fc_speed'] = '8-12' if p['f'] < 12 else '12-16' if p['f'] < 16 else '16-20' if p['f'] < 20 else '20+'
        if p['pr'] is not None: out['rain_that_hour'] = 'dry' if p['pr'] < 0.1 else 'light <1mm' if p['pr'] < 1 else 'heavy >=1mm'
        if p['t2'] is not None:
            s = sst(p['d'])-p['t2']; out['sea_minus_air'] = '<0 (stable)' if s < 0 else '0-3' if s < 3 else '3-6' if s < 6 else '>6 (unstable)'
        tp = tide_phase(p['h']); out['tide'] = 'low +-1.5h' if abs(tp) <= 1.5 else 'rising' if 1.5 < tp <= 4.6 else 'falling' if -4.6 <= tp < -1.5 else 'high +-1.6h'
        sp = springs(p['h']); out['springs_neaps'] = 'springs' if sp > 0.5 else 'neaps' if sp < -0.5 else 'middle'
        lh = (p['h']+timedelta(hours=1 if 3 < p['h'].month < 11 else 0)).hour
        out['local_hour'] = '<11' if lh < 11 else '11-14' if lh < 14 else '14-17' if lh < 17 else '17+'
        out['season'] = {12: 'DJF', 1: 'DJF', 2: 'DJF', 3: 'MAM', 4: 'MAM', 5: 'MAM', 6: 'JJA', 7: 'JJA', 8: 'JJA'}.get(p['d'].month, 'SON')
        return out
    grp = defaultdict(lambda: defaultdict(list))
    for p in pts:
        for k, v in bins(p).items(): grp[(k, v)][p['d']].append(p)
    tab = {}
    for (k, v), byday in sorted(grp.items()):
        allp = [p for ps in byday.values() for p in ps]
        if len(byday) < 8: continue
        tab[f'{k}={v}'] = dict(hours=len(allp), days=len(byday), resid=round(st.mean(p['r'] for p in allp), 2),
                               ci=boot_ci({d: [p['r'] for p in ps] for d, ps in byday.items()}, st.mean),
                               ratio=round(sum(p['o'] for p in allp)/sum(p['f'] for p in allp), 2))
    R['hourly'][L] = dict(n_hours=len(pts), fit=f'obs = {a:.2f} x fc + {b:.1f}', overall_ratio=round(om/fm, 2), bins=tab)

# ========== B. day-level: do long-range patterns add skill beyond scaling? ==========
def core_mean(L, d, key='score'):
    v = [fday(m, L, d) for m in CORE]; v = [x[key] for x in v if x and x[key] is not None]
    return st.mean(v) if len(v) >= 2 else None

def build(L0):
    data = []
    for d in sorted(truth):
        base = core_mean(L0, d)
        if base is None: continue
        fr = dict(d=d, base=base, y18=int(truth[d]['cat'] >= 2), y22=int(truth[d]['cat'] >= 3), y27=int(truth[d]['cat'] >= 4), cat=truth[d]['cat'], obs=truth[d]['score'])
        fr['anydir'] = core_mean(L0, d, 'anydir')
        fr['dur15'] = core_mean(L0, d, 'dur15')
        if L0 < 7:
            seq = [core_mean(L, d) for L in range(L0, 8)]
            if any(x is None for x in seq): continue
            fr['pers_min'] = min(seq); fr['trend'] = base-st.mean(seq[1:]); fr['run_sd'] = st.pstdev(seq)
        g = [fday(m, L0, d) for m in GLOB if (m, L0) in fc]; g = [x['score'] for x in g if x]
        fr['model_sd'] = st.pstdev(g) if len(g) >= 3 else None
        nb = [core_mean(L0, d+timedelta(days=k)) for k in (-1, 1)]
        fr['spell'] = st.mean(nb) if None not in nb else None
        gf = [fday(m, L0, d) for m in GUSTM]; gf = [x['gustf'] for x in gf if x and x['gustf']]
        fr['gustf'] = st.mean(gf) if gf else None
        ifs = fday('ecmwf_ifs025', L0, d); dr = ifs['dir'] if ifs else None
        fr['dir_sw'] = int(dr is not None and 202 <= dr < 248); fr['dir_nw'] = int(dr is not None and 293 <= dr <= 338)
        doy = 2*math.pi*d.timetuple().tm_yday/365.25; fr['season_sin'] = math.sin(doy); fr['season_cos'] = math.cos(doy)
        noon = datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc); fr['springs'] = springs(noon)
        hs = dl_hours(d); hv = [hist[h] for h in hs if h in hist]
        if len(hv) >= 0.75*len(hs):
            fr['rain_mm'] = sum(x[0] or 0 for x in hv); fr['wet_hours'] = sum(1 for x in hv if (x[0] or 0) >= 0.2)
            fr['sea_minus_air'] = sst(d)-st.mean(x[1] for x in hv); fr['cloud'] = st.mean(x[3] for x in hv)
            p0, p1 = hist.get(noon), hist.get(noon-timedelta(days=1))
            fr['dp24'] = (p0[2]-p1[2]) if p0 and p1 else None
        data.append(fr)
    return data

def fit_logit(X, y, lam=1.0):
    p = len(X[0]); w = [0.0]*(p+1)
    for _ in range(30):
        g = [0.0]*(p+1); H = [[0.0]*(p+1) for _ in range(p+1)]
        for xi, yi in zip(X, y):
            xa = [1.0]+xi; z = sum(a*b for a, b in zip(w, xa)); z = max(-30, min(30, z))
            mu = 1/(1+math.exp(-z)); r = mu-yi; s = mu*(1-mu)
            for j in range(p+1):
                g[j] += r*xa[j]; Hj = H[j]; sx = s*xa[j]
                for k in range(j, p+1): Hj[k] += sx*xa[k]
        for j in range(p+1):
            for k in range(j): H[j][k] = H[k][j]
        for j in range(1, p+1): g[j] += lam*w[j]; H[j][j] += lam
        step = solve(H, g); w = [a-b for a, b in zip(w, step)]
        if max(abs(s) for s in step) < 1e-7: break
    return w
def pred(w, x): z = w[0]+sum(a*b for a, b in zip(w[1:], x)); return 1/(1+math.exp(-max(-30, min(30, z))))

def cv(data, feats, target):
    """leave-one-month-out; returns per-day (date, prob) and the full-data standardised coefs"""
    months = sorted({r['d'].strftime('%Y-%m') for r in data}); out = {}
    for mo in months:
        tr = [r for r in data if r['d'].strftime('%Y-%m') != mo]; te = [r for r in data if r['d'].strftime('%Y-%m') == mo]
        mu = {f: st.mean(r[f] for r in tr) for f in feats}; sd = {f: (st.pstdev([r[f] for r in tr]) or 1) for f in feats}
        X = [[(r[f]-mu[f])/sd[f] for f in feats] for r in tr]
        w = fit_logit(X, [r[target] for r in tr])
        for r in te: out[r['d']] = pred(w, [(r[f]-mu[f])/sd[f] for f in feats])
    mu = {f: st.mean(r[f] for r in data) for f in feats}; sd = {f: (st.pstdev([r[f] for r in data]) or 1) for f in feats}
    w = fit_logit([[(r[f]-mu[f])/sd[f] for f in feats] for r in data], [r[target] for r in data])
    return out, dict(zip(['intercept']+feats, [round(x, 2) for x in w]))

R['daily'] = {}
LONG = ['pers_min', 'trend', 'run_sd', 'model_sd', 'spell', 'dur15', 'anydir', 'gustf', 'dir_sw', 'dir_nw', 'season_sin', 'season_cos', 'springs']
DAY0 = ['rain_mm', 'wet_hours', 'sea_minus_air', 'cloud', 'dp24']
for L0 in (3, 5, 7):
    data = build(L0)
    # fill occasional gaps (gust factor on calm days, missing neighbour day, etc.) with the mean
    for f in ['gustf', 'model_sd', 'spell', 'dp24']:
        vals = [r[f] for r in data if r.get(f) is not None]
        for r in data:
            if r.get(f) is None and ('rain_mm' in r or f != 'dp24'): r[f] = st.mean(vals) if vals else 0.0
    data = [r for r in data if all(r.get(f) is not None for f in DAY0)]
    longf = [f for f in LONG if f in data[0]]
    clim = {}
    res = dict(n=len(data), counts=dict(kitable_plus=sum(r['y18'] for r in data), great_plus=sum(r['y22'] for r in data), awesome=sum(r['y27'] for r in data)), models={})
    weeks = lambda d: d.isocalendar()[:2]
    for target in ('y18', 'y22'):
        base_p, coef0 = cv(data, ['base'], target)
        # climatology (leave-one-month-out base rate)
        cl = {}
        for r in data:
            tr = [x[target] for x in data if x['d'].strftime('%Y-%m') != r['d'].strftime('%Y-%m')]; cl[r['d']] = st.mean(tr)
        bs = lambda pp: st.mean((pp[r['d']]-r[target])**2 for r in data)
        bclim, bbase = bs(cl), bs(base_p)
        tres = dict(brier_clim=round(bclim, 4), brier_scaling=round(bbase, 4), bss_scaling=round(1-bbase/bclim, 3), add={})
        cand = {f: ['base', f] for f in longf+DAY0}
        if L0 < 7: cand['ALL_LONG_RANGE'] = ['base']+longf
        cand['ALL_LONG+DAY0'] = ['base']+longf+DAY0
        for name, feats in cand.items():
            pp, coef = cv(data, feats, target)
            b = bs(pp)
            blocks = defaultdict(list)
            for r in data: blocks[weeks(r['d'])].append((pp[r['d']]-r[target])**2-(base_p[r['d']]-r[target])**2)
            ci = boot_ci(blocks, st.mean, 1000)
            tres['add'][name] = dict(brier=round(b, 4), bss=round(1-b/bclim, 3), delta_vs_scaling=round(b-bbase, 4),
                                     delta_ci=ci, coef=coef if len(feats) <= 2 or name.startswith('ALL') else None)
        res['models'][target] = tres
    # readable conditional tables for long-range features among days with base >= 10 kn
    tabs = {}
    for f in longf+DAY0:
        sub = [r for r in data if r['base'] >= 10]
        if len(sub) < 20: continue
        med = st.median(r[f] for r in sub)
        t = {}
        for lo, hi in ((10, 14), (14, 18), (18, 99)):
            for side in ('low', 'high'):
                g = [r for r in sub if lo <= r['base'] < hi and ((r[f] <= med) if side == 'low' else (r[f] > med))]
                if g: t[f'{lo}-{hi}kn|{f}_{side}'] = dict(n=len(g), p_kitable=round(st.mean(r['y18'] for r in g), 2), p_great=round(st.mean(r['y22'] for r in g), 2))
        tabs[f] = dict(median=round(med, 2), cells=t)
    res['cond_tables'] = tabs
    # base-only reliability: forecast bin -> outcome distribution
    rel = {}
    for lo, hi in ((0, 6), (6, 10), (10, 14), (14, 18), (18, 22), (22, 99)):
        g = [r for r in data if lo <= r['base'] < hi]
        if g: rel[f'{lo}-{hi}'] = dict(n=len(g), mean_obs=round(st.mean(r['obs'] for r in g), 1), p_kitable=round(st.mean(r['y18'] for r in g), 2),
                                        p_great=round(st.mean(r['y22'] for r in g), 2), p_awesome=round(st.mean(r['y27'] for r in g), 2))
    res['reliability'] = rel
    R['daily'][L0] = res

json.dump(R, open(OUT, 'w'), indent=1, default=str)
print('ok')
