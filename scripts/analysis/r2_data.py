"""Round 2: build the spot-day analysis table (pandas).

One row per spot x day x lead (L = 1..7). Ground truth from Windguru station history,
forecast features from Open-Meteo previous runs (forecast issued L days ahead) and
forecast_extra (pressure, rain, temperature, 100 m wind at the spots + Channel gradient points).

Usage: .venv/bin/python -I scripts/analysis/r2_data.py kitewind.db settings.json OUT_DIR
Writes OUT_DIR/days.parquet (day level) and OUT_DIR/hours_l1.parquet (hourly, lead 1, for H5).
"""
import sys, json, sqlite3, math
from pathlib import Path
import numpy as np, pandas as pd

DB, SETP, OUT = sys.argv[1], sys.argv[2], Path(sys.argv[3])
OUT.mkdir(parents=True, exist_ok=True)
S = json.load(open(SETP))
con = sqlite3.connect(DB)

SPOTS = {k: S['spots'][k] for k in ('camber', 'greatstone', 'minnis')}
CORE = ['ecmwf_ifs025', 'ecmwf_aifs025_single', 'gfs_global']
GLOB = CORE + ['icon_global', 'ukmo_global_deterministic_10km']
GUSTM = ['gfs_global', 'icon_global', 'ukmo_global_deterministic_10km']
HIRES_L1 = ['ukmo_uk_deterministic_2km', 'icon_d2', 'dmi_harmonie_arome_europe', 'knmi_harmonie_arome_europe',
            'meteofrance_arome_france_hd', 'meteofrance_arome_france']
SSTM = [9.0, 8.0, 8.0, 9.5, 12.0, 15.0, 17.0, 18.0, 17.5, 15.5, 12.5, 10.5]  # eastern Channel monthly SST, approx
PG = {'pg_n': (51.7, 0.6), 'pg_e': (50.9, 2.3), 'pg_sw': (50.4, 0.0)}
SYN, NM = 29.530588853, pd.Timestamp('2000-01-06 18:14', tz='UTC')


def cat(v):
    return np.select([v >= 27, v >= 22, v >= 18, v >= 12], [4, 3, 2, 1], 0)


def in_range(d, rng):
    d = np.asarray(d, float)
    m = np.zeros(d.shape, bool)
    for a, b in rng:
        m |= (d >= a) & (d <= b)
    return m & ~np.isnan(d)


def sun_hours(dates, lat, lon):
    """sunrise, sunset in UTC hours (NOAA approximation, as in round 1)."""
    n = pd.DatetimeIndex(dates).day_of_year.values
    g = 2 * np.pi / 365 * (n - 1)
    decl = (0.006918 - 0.399912*np.cos(g) + 0.070257*np.sin(g) - 0.006758*np.cos(2*g) + 0.000907*np.sin(2*g)
            - 0.002697*np.cos(3*g) + 0.00148*np.sin(3*g))
    eq = 229.18*(0.000075 + 0.001868*np.cos(g) - 0.032077*np.sin(g) - 0.014615*np.cos(2*g) - 0.040849*np.sin(2*g))
    la = np.radians(lat)
    ha = np.degrees(np.arccos(np.cos(np.radians(90.833))/(np.cos(la)*np.cos(decl)) - np.tan(la)*np.tan(decl)))
    noon = 720 - 4*lon - eq
    return (noon - 4*ha)/60, (noon + 4*ha)/60


def add_daylight(df, tcol, lat, lon):
    df['date'] = df[tcol].dt.normalize().dt.tz_localize(None)
    u = df['date'].drop_duplicates()
    sr, ss = sun_hours(u, lat, lon)
    tab = pd.DataFrame({'date': u.values, 'sr': sr, 'ss': ss})
    tab['n_dl'] = [sum(1 for h in range(24) if a <= h <= b) for a, b in zip(sr, ss)]
    df = df.merge(tab, on='date', how='left')
    h = df[tcol].dt.hour
    df['dl'] = (h >= df['sr']) & (h <= df['ss'])
    return df


def second_highest(df, keys, val):
    """second-highest val within groups (0 if fewer than 2 values), as round 1."""
    s = df[keys + [val]].sort_values(val, ascending=False)
    s['rk'] = s.groupby(keys).cumcount()
    r = s[s.rk == 1].set_index(keys)[val]
    return r


def vmean(deg, w):
    x = (w*np.sin(np.radians(deg))).sum(); y = (w*np.cos(np.radians(deg))).sum()
    return np.degrees(np.arctan2(x, y)) % 360


days_all, hours_all = [], []
for spot, cfg in SPOTS.items():
    lat, lon, rng = cfg['lat'], cfg['lon'], cfg['good_dirs_deg']
    # ---------------- station: hourly means ----------------
    st = pd.read_sql("select obs_unixtime t, wind_avg_kn w, wind_direction_deg d from station_history "
                     "where spot=? and wind_avg_kn is not null", con, params=(spot,))
    st['H'] = pd.to_datetime(((st.t - 300)/3600).round()*3600, unit='s', utc=True)
    st['sx'] = np.sin(np.radians(st.d)); st['cx'] = np.cos(np.radians(st.d))
    h = st.groupby('H').agg(o=('w', 'mean'), n=('w', 'size'), sx=('sx', 'mean'), cx=('cx', 'mean')).reset_index()
    h = h[h.n >= 4]
    h['od'] = np.degrees(np.arctan2(h.sx, h.cx)) % 360
    h = add_daylight(h, 'H', lat, lon)
    dmax = h.groupby('date').o.transform('max')
    h = h[dmax >= 0.5]                                  # dead-sensor days (all zero) dropped
    hd = h[h.dl].copy()
    hd['ok'] = in_range(hd.od, rng)
    cov = hd.groupby('date').agg(nh=('o', 'size'), n_dl=('n_dl', 'first'))
    good_days = cov.index[cov.nh >= 0.75*cov.n_dl]       # gaps = missing, never calm
    hd = hd[hd.date.isin(good_days)]
    obs = second_highest(hd[hd.ok], ['date'], 'o').reindex(good_days).fillna(0.0).rename('obs')
    truth = obs.to_frame()
    truth['cat'] = cat(truth.obs.values)
    truth['obs_max_any'] = hd.groupby('date').o.max()
    # ---------------- forecasts: hourly previous runs ----------------
    fc = pd.read_sql(f"select model, lead_day L, valid_time_utc vt, wind_speed_10m ws, wind_direction_10m wd, wind_gusts_10m gu "
                     f"from forecast_archive where source='previous_runs' and spot=? and wind_speed_10m is not null", con, params=(spot,))
    fc['vt'] = pd.to_datetime(fc.vt, utc=True)
    fc = add_daylight(fc, 'vt', lat, lon)
    # hourly table for H5 (lead 1 hi-res + core, all hours of good days)
    hl = fc[(fc.L == 1) & fc.model.isin(HIRES_L1 + CORE)][['model', 'vt', 'ws', 'wd', 'dl', 'date']]
    hl = hl.merge(h[['H', 'o', 'od']], left_on='vt', right_on='H', how='inner').drop(columns='H')
    hl['spot'] = spot
    hours_all.append(hl)
    f = fc[fc.dl & fc.model.isin(GLOB)].copy()
    f['ok'] = in_range(f.wd, rng)
    keys = ['model', 'L', 'date']
    g = f.groupby(keys)
    d = g.agg(nh=('ws', 'size'), n_dl=('n_dl', 'first'))
    d = d[d.nh >= 0.75*d.n_dl].drop(columns=['nh', 'n_dl'])
    d['score'] = second_highest(f[f.ok], keys, 'ws').reindex(d.index).fillna(0.0)
    d['anydir'] = second_highest(f, keys, 'ws').reindex(d.index)
    d['dur15'] = f[f.ok & (f.ws >= 15)].groupby(keys).size().reindex(d.index).fillna(0)
    gg = f[(f.ws >= 8) & f.gu.notna()].assign(gf=lambda x: x.gu/x.ws).groupby(keys).gf.mean()
    d['gustf'] = gg.reindex(d.index)
    f['w2'] = f.ws**2
    f['sx'] = f.w2*np.sin(np.radians(f.wd)); f['cx'] = f.w2*np.cos(np.radians(f.wd))
    dd = f.groupby(keys)[['sx', 'cx']].sum()
    d['fdir'] = (np.degrees(np.arctan2(dd.sx, dd.cx)) % 360).reindex(d.index)
    d = d.reset_index()
    W = d.pivot_table(index=['date', 'L'], columns='model', values=['score', 'anydir', 'dur15', 'gustf', 'fdir'])
    # ---------------- day features per lead ----------------
    core_score = W['score'][CORE]
    base = core_score.mean(axis=1).where(core_score.notna().sum(axis=1) == 3)  # require all 3, as round 1
    B = base.unstack('L')                                                      # date x L
    rows = []
    for L in range(1, 8):
        r = pd.DataFrame(index=B.index)
        r['L'] = L
        r['base'] = B[L]
        r['ifs'] = W['score']['ecmwf_ifs025'].xs(L, level='L').reindex(B.index)
        r['anydir'] = W['anydir'][CORE].xs(L, level='L').mean(axis=1).reindex(B.index)
        r['dur15'] = W['dur15'][CORE].xs(L, level='L').mean(axis=1).reindex(B.index)
        gl = W['score'][[m for m in GLOB if m in W['score']]].xs(L, level='L').reindex(B.index)
        r['model_sd'] = gl.std(axis=1, ddof=0).where(gl.notna().sum(axis=1) >= 3)
        r['gustf'] = W['gustf'][GUSTM].xs(L, level='L').mean(axis=1).reindex(B.index)
        # forecast direction: vector mean of the three core models' daily directions
        fd = W['fdir'][CORE].xs(L, level='L').reindex(B.index)
        r['fdir'] = np.degrees(np.arctan2(np.sin(np.radians(fd)).mean(axis=1), np.cos(np.radians(fd)).mean(axis=1))) % 360
        if L < 7:
            seq = B.loc[:, L:7]
            okseq = seq.notna().all(axis=1)
            r['pers_min'] = seq.min(axis=1).where(okseq)
            r['trend'] = (B[L] - seq.loc[:, L+1:7].mean(axis=1)).where(okseq)
            r['run_sd'] = seq.std(axis=1, ddof=0).where(okseq)
        Lb = min(L + 3, 7)
        r['trend72'] = (B[L] - B[Lb]) if Lb > L else np.nan     # H3: change over the previous 72 h of runs
        nb_prev = B[L].shift(1, freq='D').reindex(B.index); nb_next = B[L].shift(-1, freq='D').reindex(B.index)
        r['spell'] = (nb_prev + nb_next)/2
        r['nb_min'] = np.fmin(nb_prev, nb_next); r['nb_max'] = np.fmax(nb_prev, nb_next)
        rows.append(r)
    D = pd.concat(rows).reset_index().rename(columns={'index': 'date'})
    # ---------------- forecast_extra: pressure, rain, temperature, 100 m wind ----------------
    ex = pd.read_sql("select lead_day L, valid_time_utc vt, pressure_msl p, precipitation pr, temperature_2m t2, wind_speed_100m w100 "
                     "from forecast_extra where model='ecmwf_ifs025' and point=?", con, params=(spot,))
    ex['vt'] = pd.to_datetime(ex.vt, utc=True)
    ex = ex.sort_values(['L', 'vt'])
    ex['dp12'] = ex.groupby('L').p.diff(12)              # 12 h pressure tendency along the run's valid times
    ex = add_daylight(ex, 'vt', lat, lon)
    exd = ex[ex.dl].groupby(['date', 'L']).agg(rain_fc=('pr', 'sum'), wet_h_fc=('pr', lambda x: (x >= 0.2).sum()),
                                                t2_fc=('t2', 'mean'), pmin_fc=('p', 'min'), dp12_min=('dp12', 'min'))
    ifs10 = fc[(fc.model == 'ecmwf_ifs025') & fc.dl][['L', 'vt', 'ws']]
    w = ex[ex.dl][['L', 'vt', 'w100', 'date']].merge(ifs10, on=['L', 'vt'])
    w = w[w.ws >= 5]
    exd['shear100'] = (w.groupby(['date', 'L']).w100.sum()/w.groupby(['date', 'L']).ws.sum()).reindex(exd.index)
    # geostrophic wind from the 3 gradient points (IFS, same lead)
    pg = pd.read_sql("select point, lead_day L, valid_time_utc vt, pressure_msl p from forecast_extra "
                     "where model='ecmwf_ifs025' and point like 'pg_%'", con)
    pg['vt'] = pd.to_datetime(pg.vt, utc=True)
    P = pg.pivot_table(index=['L', 'vt'], columns='point', values='p').dropna()
    lat0, lon0 = 51.0, 1.0
    xy = {k: ((lo - lon0)*111320*math.cos(math.radians(lat0)), (la - lat0)*110570) for k, (la, lo) in PG.items()}
    A = np.array([[1, *xy[k]] for k in ['pg_n', 'pg_e', 'pg_sw']])
    coef = np.linalg.solve(A, (P[['pg_n', 'pg_e', 'pg_sw']].values*100).T)   # Pa
    dpdx, dpdy = coef[1], coef[2]
    fcor = 2*7.2921e-5*math.sin(math.radians(lat0)); rho = 1.25
    ug, vg = -dpdy/(rho*fcor), dpdx/(rho*fcor)
    P['geo_kn'] = np.hypot(ug, vg)*1.94384
    P['geo_dir'] = (270 - np.degrees(np.arctan2(vg, ug))) % 360
    P = P.reset_index()
    P = add_daylight(P, 'vt', lat, lon)
    P = P[P.dl]
    geo = P.groupby(['date', 'L']).agg(geo_kn=('geo_kn', 'mean'))
    geo['geo_dir'] = P.groupby(['date', 'L']).apply(lambda x: vmean(x.geo_dir, x.geo_kn), include_groups=False)
    D = D.merge(exd.reset_index(), on=['date', 'L'], how='left').merge(geo.reset_index(), on=['date', 'L'], how='left')
    # oracle day-of weather (IFS historical = analysis), as in round 1
    hi = pd.read_sql("select valid_time_utc vt, precipitation pr, cloud_cover cc, pressure_msl p from forecast_archive "
                     "where source='historical' and model='ecmwf_ifs025' and spot=?", con, params=(spot,))
    hi['vt'] = pd.to_datetime(hi.vt, utc=True)
    hi = add_daylight(hi, 'vt', lat, lon)
    hid = hi[hi.dl].groupby('date').agg(rain_obs=('pr', 'sum'), cloud_obs=('cc', 'mean'))
    p12 = hi[hi.vt.dt.hour == 12].set_index('date').p
    hid['dp24_obs'] = (p12 - p12.shift(1, freq='D')).reindex(hid.index)
    D = D.merge(hid.reset_index(), on='date', how='left')
    D = D.merge(truth.reset_index().rename(columns={'index': 'date'}), on='date', how='inner')
    D['spot'] = spot
    days_all.append(D)

D = pd.concat(days_all, ignore_index=True)
doy = D.date.dt.day_of_year
D['doy'] = doy
D['season_sin'] = np.sin(2*np.pi*doy/365.25); D['season_cos'] = np.cos(2*np.pi*doy/365.25)
mi = (doy - 15)/30.44
D['sst'] = [SSTM[int(math.floor(x)) % 12]*(1 - (x - math.floor(x))) + SSTM[(int(math.floor(x)) + 1) % 12]*(x - math.floor(x)) for x in mi]
D['sea_minus_air_fc'] = D.sst - D.t2_fc
noon = (D.date + pd.Timedelta(hours=12)).dt.tz_localize('UTC')
age = ((noon - NM).dt.total_seconds()/86400) % SYN
D['springs'] = np.cos(4*np.pi*(age - 1.75)/SYN)
D['fdir_sin'] = np.sin(np.radians(D.fdir)); D['fdir_cos'] = np.cos(np.radians(D.fdir))
D['geo_minus_base'] = D.geo_kn - D.base
D['month'] = D.date.dt.strftime('%Y-%m')
D['week'] = D.date.dt.strftime('%G-%V')
D['y18'] = (D.cat >= 2).astype(int); D['y22'] = (D.cat >= 3).astype(int)
D = D[D.base.notna()]
D.to_parquet(OUT/'days.parquet')
H = pd.concat(hours_all, ignore_index=True)
H.to_parquet(OUT/'hours_l1.parquet')
print('rows', len(D)); print(D[D.L == 3].groupby('spot').agg(days=('date', 'size'), first=('date', 'min'), last=('date', 'max'),
      kit=('y18', 'sum'), great=('y22', 'sum')))
print(D[D.L == 3].isna().mean().round(3)[lambda s: s > 0])
