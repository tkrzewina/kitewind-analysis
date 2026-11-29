"""Round 2: multivariate, nonlinear, interaction and hierarchical tests of the pattern hypotheses.

Usage: .venv/bin/python -I scripts/analysis/r2_models.py logs/analysis/round2 SECTION [SECTION ...]
Sections: ladder addone combos ml bayes h2 h5 h6
Reads days.parquet / hours_l1.parquet from r2_data.py, writes <section>.json next to them.

Conventions
- Unit of analysis: spot-day (camber, greatstone, minnis), lead L = days ahead the forecast was issued.
- Outer validation: leave-one-month-out (LOMO) over calendar months, all spots of a month held out together.
- Inner tuning (where any): grouped K-fold over the training months only (nested CV).
- Scores: RPS (5 ordinal categories), Brier for kitable+ (>=18 kn) and great+ (>=22 kn), CRPS for continuous.
- Paired comparison vs a reference: per-row loss difference; 95% CI by ISO-week block bootstrap (2000);
  Diebold-Mariano-type p from daily mean differences with Newey-West HAC (lag 7).
- Multiple testing: Benjamini-Hochberg FDR within each family of tests.
"""
import sys, json, math, warnings, itertools, time
from pathlib import Path
import numpy as np, pandas as pd
from scipy import optimize, stats
import statsmodels.api as sm
from statsmodels.stats.multitest import multipletests
from joblib import Parallel, delayed
import mord

warnings.filterwarnings('ignore')
OUT = Path(sys.argv[1]); SECTIONS = sys.argv[2:]
RNG = np.random.default_rng(1)
SPOTS = ['camber', 'greatstone', 'minnis']
THR = np.array([12, 18, 22, 27])

D0 = pd.read_parquet(OUT/'days.parquet')
D0 = D0[D0.L.isin([1, 3, 5])].copy()
D0['date'] = pd.to_datetime(D0.date)

# continuous candidate features (all known in advance from forecasts) -> hypothesis tag
FEATS = {
    'pers_min': 'H1 persistence across runs (min score over runs L..7)',
    'spell': 'H1 multi-day spell (mean forecast score of the days either side)',
    'trend72': 'H3 run trend (score now minus 72 h of runs earlier)',
    'model_sd': 'H6 model disagreement (SD across 5 global models)',
    'dp12_min': 'H7 front: largest 12 h pressure fall in daylight (IFS)',
    'pmin_fc': 'H7 low: minimum daylight MSLP (IFS)',
    'run_sd': 'run-to-run jumpiness (SD over runs L..7)',
    'dur15': 'hours >= 15 kn in range',
    'anydir': 'score in any direction',
    'gustf': 'gust factor',
    'rain_fc': 'forecast daylight rain (IFS)',
    'sea_minus_air_fc': 'forecast stability: SST climatology minus forecast air temp',
    'geo_kn': 'NEW geostrophic wind across the eastern Channel (IFS pressure gradient)',
    'shear100': 'NEW 100 m / 10 m wind ratio (IFS)',
    'springs': 'springs/neaps index',
    'season': 'season (day-of-year, sin+cos)',
}
ORACLE = {'rain_obs': 'day-of rain (analysis, oracle)', 'cloud_obs': 'day-of cloud (oracle)', 'dp24_obs': 'day-of 24 h pressure change (oracle)'}


def prep(D):
    D = D.copy()
    for c in list(FEATS) + list(ORACLE):
        if c in ('season',): continue
        lo, hi = D[c].quantile([.005, .995])
        D[c] = D[c].clip(lo, hi)
    return D


D0 = prep(D0)


# ---------------------------------------------------------------- designs
def feat_cols(f):
    return ['season_sin', 'season_cos'] if f == 'season' else [f]


def base_design(D, level=2):
    X = pd.DataFrame(index=D.index)
    th = np.radians(D.fdir.fillna(0))
    for s in SPOTS:
        k = (D.spot == s).astype(float)
        X[f'is_{s}'] = k
        X[f'base_{s}'] = D.base*k
        if level >= 2:   # direction-aware scaling: 2 Fourier harmonics of forecast direction, per spot
            for j, fn in ((1, np.sin), (1, np.cos), (2, np.sin), (2, np.cos)):
                X[f'base_{s}_{fn.__name__}{j}'] = D.base*k*fn(j*th)
                X[f'{s}_{fn.__name__}{j}'] = k*fn(j*th)
    return X


def spline(x, knots):
    """natural-ish cubic truncated power basis with fixed knots (computed on the full sample)."""
    x = np.asarray(x, float)
    B = [x]
    for kn in knots:
        B.append(np.maximum(x - kn, 0)**3)
    return np.column_stack(B)


def gam_cols(D, f, base_knots):
    """nonlinear + conditional terms for a feature: spline(z) + z*base + z*spot."""
    out = {}
    for c in feat_cols(f):
        z = D[c].fillna(D[c].median()).values
        kn = np.quantile(z, [.25, .5, .75])
        S = spline(z, kn)
        for i in range(S.shape[1]): out[f'{c}_s{i}'] = S[:, i]
        out[f'{c}_xbase'] = z*D.base.values
        for s in SPOTS: out[f'{c}_x{s}'] = z*(D.spot == s).values
    return pd.DataFrame(out, index=D.index)


def add_feats(X, D, feats, how='linear'):
    X = X.copy()
    for f in feats:
        if how == 'linear':
            for c in feat_cols(f): X[c] = D[c].fillna(D[c].median())
        else:
            X = pd.concat([X, gam_cols(D, f, None)], axis=1)
    return X


# ---------------------------------------------------------------- models
class Ord:
    """penalised cumulative-logit (all-threshold) ordinal regression, mord.LogisticAT on z-scored inputs."""
    def __init__(self, alpha=1.0): self.alpha = alpha

    def fit(self, X, y):
        X = np.asarray(X, float); self.mu = X.mean(0); self.sd = X.std(0); self.sd[self.sd == 0] = 1
        self.m = mord.LogisticAT(alpha=self.alpha, max_iter=3000).fit((X - self.mu)/self.sd, np.asarray(y, int))
        return self

    def proba(self, X):
        P = self.m.predict_proba((np.asarray(X, float) - self.mu)/self.sd)
        full = np.zeros((len(P), 5)); full[:, self.m.classes_] = P
        return full


def rps(P, y):
    C = np.cumsum(P, 1)[:, :4]; O = (np.asarray(y)[:, None] <= np.arange(4)).astype(float)
    return ((C - O)**2).sum(1)/4


def briers(P, D):
    p18 = P[:, 2:].sum(1); p22 = P[:, 3:].sum(1)
    return (p18 - D.y18.values)**2, (p22 - D.y22.values)**2


def lomo(D):
    for mo in sorted(D.month.unique()):
        yield mo, np.where(D.month.values != mo)[0], np.where(D.month.values == mo)[0]


def inner_groups(months, k=4):
    u = sorted(set(months)); g = {m: i % k for i, m in enumerate(u)}
    return np.array([g[m] for m in months])


def cv_ord(D, X, alphas=(1.0,), tune=False):
    X = np.asarray(X, float); y = D.cat.values; P = np.zeros((len(D), 5))
    for mo, tr, te in lomo(D):
        a = alphas[0]
        if tune and len(alphas) > 1:
            g = inner_groups(D.month.values[tr]); best = None
            for al in alphas:
                l = []
                for k in range(g.max() + 1):
                    itr, ite = tr[g != k], tr[g == k]
                    l.append(rps(Ord(al).fit(X[itr], y[itr]).proba(X[ite]), y[ite]).mean())
                if best is None or np.mean(l) < best[0]: best = (np.mean(l), al)
            a = best[1]
        P[te] = Ord(a).fit(X[tr], y[tr]).proba(X[te])
    return P


def climatology(D):
    P = np.zeros((len(D), 5))
    for mo, tr, te in lomo(D):
        for s in SPOTS:
            ts = tr[D.spot.values[tr] == s]; es = te[D.spot.values[te] == s]
            f = np.bincount(D.cat.values[ts], minlength=5)/len(ts)
            P[es] = f
    return P


def compare(loss_new, loss_ref, D, reps=2000):
    d = loss_new - loss_ref
    wk = D.week.values; u = np.unique(wk); idx = {w: np.where(wk == w)[0] for w in u}
    sums = np.array([d[idx[w]].sum() for w in u]); cnt = np.array([len(idx[w]) for w in u])
    bs = []
    for _ in range(reps):
        s = RNG.integers(0, len(u), len(u)); bs.append(sums[s].sum()/cnt[s].sum())
    bs = np.sort(bs)
    daily = pd.Series(d).groupby(D.date.values).mean()
    r = sm.OLS(daily.values, np.ones(len(daily))).fit(cov_type='HAC', cov_kwds={'maxlags': 7})
    return dict(mean_diff=float(d.mean()), ci=[float(bs[int(.025*reps)]), float(bs[int(.975*reps) - 1])], p_dm=float(r.pvalues[0]))


def skill(loss, ref): return float(1 - loss.mean()/ref.mean())


def scores(P, D):
    b18, b22 = briers(P, D)
    return dict(rps=rps(P, D.cat.values), b18=b18, b22=b22)


# ---------------------------------------------------------------- EMOS (censored normal at 0)
def emos_design(D, level=2):
    Xm = base_design(D, level)
    Xs = pd.DataFrame({f'is_{s}': (D.spot == s).astype(float) for s in SPOTS}, index=D.index)
    Xs['base'] = D.base
    return Xm, Xs


class EMOS:
    def __init__(self, l2=1e-2): self.l2 = l2

    def fit(self, Xm, Xs, y):
        Xm, Xs = np.asarray(Xm, float), np.asarray(Xs, float)
        self.mm, self.sm_ = Xm.mean(0), Xm.std(0); self.sm_[self.sm_ == 0] = 1
        self.ms, self.ss = Xs.mean(0), Xs.std(0); self.ss[self.ss == 0] = 1
        # keep indicator columns un-centred so the intercept structure stays identifiable
        A = np.column_stack([np.ones(len(Xm)), (Xm - self.mm)/self.sm_]); B = np.column_stack([np.ones(len(Xs)), (Xs - self.ms)/self.ss])
        y = np.asarray(y, float); z0 = y <= 0.05; pa, pb = A.shape[1], B.shape[1]

        def nll(w):
            mu = A@w[:pa]; ls = np.clip(B@w[pa:], -3, 4); sg = np.exp(ls)
            ll = np.where(z0, stats.norm.logcdf(-mu/sg), stats.norm.logpdf((y - mu)/sg) - ls)
            return -ll.sum() + self.l2*(w[1:pa]**2).sum() + self.l2*(w[pa + 1:]**2).sum()
        w0 = np.zeros(pa + pb); w0[0] = y.mean(); w0[pa] = math.log(y.std() + 1)
        self.w = optimize.minimize(nll, w0, method='L-BFGS-B').x; self.pa = pa
        return self

    def predict(self, Xm, Xs):
        A = np.column_stack([np.ones(len(Xm)), (np.asarray(Xm, float) - self.mm)/self.sm_])
        B = np.column_stack([np.ones(len(Xs)), (np.asarray(Xs, float) - self.ms)/self.ss])
        return A@self.w[:self.pa], np.exp(np.clip(B@self.w[self.pa:], -3, 4))


def emos_probs(mu, sg):
    exc = 1 - stats.norm.cdf((THR[None, :] - mu[:, None])/sg[:, None])   # P(score >= 12, 18, 22, 27)
    exc = np.minimum.accumulate(exc, axis=1)
    cum = np.column_stack([np.ones(len(mu)), exc])
    return np.column_stack([cum[:, :-1] - cum[:, 1:], cum[:, -1]])


def cv_emos(D, Xm, Xs, l2=1e-2):
    mu = np.zeros(len(D)); sg = np.zeros(len(D))
    for mo, tr, te in lomo(D):
        m = EMOS(l2).fit(Xm.values[tr], Xs.values[tr], D.obs.values[tr])
        mu[te], sg[te] = m.predict(Xm.values[te], Xs.values[te])
    return mu, sg


def crps_c(D, mu, sg):
    import scoringrules as sr
    return np.asarray(sr.crps_cnormal(D.obs.values, mu, sg, lower=0.0))


def save(name, obj):
    json.dump(obj, open(OUT/f'{name}.json', 'w'), indent=1, default=lambda o: float(o) if isinstance(o, (np.floating, np.integer)) else str(o))
    print(f'== wrote {name}.json')


def dataset(L):
    D = D0[D0.L == L].reset_index(drop=True)
    return D


# ================================================================= SECTION: ladder
def run_ladder():
    res = {}
    for L in (1, 3, 5):
        D = dataset(L); r = dict(n=len(D), counts=D.cat.value_counts().sort_index().tolist())
        Pc = climatology(D); Sc = scores(Pc, D)
        X1 = base_design(D, 1); X2 = base_design(D, 2)
        P1 = cv_ord(D, X1, (1.0,)); S1 = scores(P1, D)
        P2 = cv_ord(D, X2, (0.3, 1, 3, 10), tune=True); S2 = scores(P2, D)
        # GAM-style: + spline in base per spot + cyclic season
        G = X2.copy()
        for s in SPOTS:
            k = (D.spot == s).values
            S = spline(D.base.values, [6, 10, 14, 18])
            for i in range(1, S.shape[1]): G[f'bs_{s}_{i}'] = S[:, i]*k
        G['season_sin'] = D.season_sin; G['season_cos'] = D.season_cos
        Pg = cv_ord(D, G, (1, 3, 10, 30), tune=True); Sg = scores(Pg, D)
        Xm, Xs = emos_design(D, 2); mu, sg = cv_emos(D, Xm, Xs); Pe = emos_probs(mu, sg); Se = scores(Pe, D)
        crps_e = crps_c(D, mu, sg)
        # raw-threshold rule (what forecast_check.py does today, unscaled multi-model score)
        Pr = np.eye(5)[np.select([D.base >= 27, D.base >= 22, D.base >= 18, D.base >= 12], [4, 3, 2, 1], 0)]
        Sr = scores(Pr, D)
        for name, S in (('raw_threshold_rule', Sr), ('M1_scaled_per_spot', S1), ('M2_direction_aware', S2), ('M3_gam', Sg), ('M4_emos', Se)):
            r[name] = {k: dict(score=float(S[k].mean()), skill_vs_clim=skill(S[k], Sc[k])) for k in S}
            if name != 'M1_scaled_per_spot':
                r[name]['vs_M1_rps'] = compare(S['rps'], S1['rps'], D)
        r['M4_emos']['crps'] = float(crps_e.mean())
        r['per_spot_rpss_M2'] = {s: skill(S2['rps'][D.spot == s], Sc['rps'][D.spot == s]) for s in SPOTS}
        r['per_spot_rpss_M1'] = {s: skill(S1['rps'][D.spot == s], Sc['rps'][D.spot == s]) for s in SPOTS}
        res[L] = r
        np.save(OUT/f'oof_M2_L{L}.npy', P2); np.save(OUT/f'oof_emos_L{L}.npy', np.column_stack([mu, sg]))
        print(L, {k: (round(v['rps']['skill_vs_clim'], 3), round(v['b18']['skill_vs_clim'], 3), round(v['b22']['skill_vs_clim'], 3))
                  for k, v in r.items() if isinstance(v, dict) and 'rps' in v})
    save('ladder', res)


# ================================================================= SECTION: addone
def addone_one(L, f, how, D, X2, ref, alphas):
    X = add_feats(X2, D, [f], how)
    P = cv_ord(D, X, alphas, tune=len(alphas) > 1)
    S = scores(P, D)
    return dict(L=L, feature=f, how=how, rpss_gain=skill(S['rps'], ref['rps']),
                rps=compare(S['rps'], ref['rps'], D), b18=compare(S['b18'], ref['b18'], D), b22=compare(S['b22'], ref['b22'], D))


def run_addone():
    out = []
    for L in (1, 3, 5):
        D = dataset(L); X2 = base_design(D, 2)
        P2 = np.load(OUT/f'oof_M2_L{L}.npy'); ref = scores(P2, D)
        jobs = []
        for f in list(FEATS) + list(ORACLE):
            if D[feat_cols(f)[0]].notna().mean() < .9: continue
            jobs.append((L, f, 'linear', (1.0,)))
            jobs.append((L, f, 'gam', (1, 3, 10)))
        jobs.append((L, 'ALL_FORECASTABLE', 'linear', (1, 3, 10, 30)))
        def run(job):
            L_, f, how, al = job
            if f == 'ALL_FORECASTABLE':
                X = add_feats(X2, D, list(FEATS), 'linear'); P = cv_ord(D, X, al, tune=True); S = scores(P, D)
                return dict(L=L_, feature=f, how=how, rpss_gain=skill(S['rps'], ref['rps']), rps=compare(S['rps'], ref['rps'], D),
                            b18=compare(S['b18'], ref['b18'], D), b22=compare(S['b22'], ref['b22'], D))
            return addone_one(L_, f, how, D, X2, ref, al)
        out += Parallel(n_jobs=14)(delayed(run)(j) for j in jobs)
        print('addone L', L, 'done')
    df = pd.DataFrame([dict(L=o['L'], feature=o['feature'], how=o['how'], gain=o['rpss_gain'], p=o['rps']['p_dm'],
                            lo=o['rps']['ci'][0], hi=o['rps']['ci'][1]) for o in out])
    df['q_bh'] = multipletests(df.p, method='fdr_bh')[1]
    for o, q in zip(out, df.q_bh): o['q_bh'] = float(q)
    save('addone', out)
    print(df.sort_values('p').head(25).round(4).to_string())


# ================================================================= SECTION: combos (conjunctions of patterns)
def flags(D):
    F = pd.DataFrame(index=D.index)
    F['rising3'] = D.trend72 >= 3
    F['falling3'] = D.trend72 <= -3
    F['persistent12'] = D.pers_min >= 12                 # >= 12 kn in every run since 7 days out
    F['late_arrival'] = (D.pers_min < 6) & (D.base >= 12)
    F['spell'] = np.fmin(D.nb_min, 99) >= 10             # windy days either side
    F['spike'] = (D.nb_max <= D.base - 6)                # isolated: both neighbours >= 6 kn lower
    F['models_agree'] = D.model_sd <= 1.5
    F['models_disagree'] = D.model_sd >= 3
    F['front'] = (D.dp12_min <= -4) | (D.pmin_fc <= 1000)   # H7 as defined
    F['wet'] = D.rain_fc >= 2
    F['unstable'] = D.sea_minus_air_fc >= 3
    F['stable'] = D.sea_minus_air_fc <= -3
    F['summer'] = D.date.dt.month.isin([5, 6, 7, 8])
    F['winter'] = D.date.dt.month.isin([11, 12, 1, 2])
    F['springs'] = D.springs >= 0.5
    F['neaps'] = D.springs <= -0.5
    F['strong_gradient'] = D.geo_kn >= D.geo_kn.quantile(.75)
    F['gusty'] = D.gustf >= 1.75
    F['long_duration'] = D.dur15 >= 4
    F['jumpy_runs'] = D.run_sd >= D.run_sd.quantile(.75)
    F['high_shear'] = D.shear100 >= D.shear100.quantile(.75)
    return F.fillna(False).astype(bool)


def cluster_t(r, x, groups):
    X = sm.add_constant(x.astype(float))
    m = sm.OLS(r, X).fit(cov_type='cluster', cov_kwds={'groups': groups})
    return m.params, m.pvalues


def scan(D, resid, F, min_n=20, max_order=3):
    out = []
    g = pd.factorize(D.week)[0]
    names = list(F.columns)
    for order in range(1, max_order + 1):
        for combo in itertools.combinations(names, order):
            m = F[list(combo)].all(axis=1).values
            if m.sum() < min_n or (~m).sum() < min_n: continue
            # skip logically empty / contradictory pairs (handled by min_n) and pure subsets
            p, pv = cluster_t(resid, m, g)
            row = dict(combo=' & '.join(combo), order=order, n=int(m.sum()), mean_resid=float(resid[m].mean()), effect=float(p[1]), p=float(pv[1]))
            if order >= 2:   # is the conjunction more than the sum of its parts? (interaction contrast)
                Xi = pd.DataFrame({c: F[c].values for c in combo}).astype(float)
                Xi['conj'] = m.astype(float)
                try:
                    pp, pvv = cluster_t(resid, Xi.values, g); row['interaction'] = float(pp[-1]); row['p_interaction'] = float(pvv[-1])
                except Exception:
                    pass
            out.append(row)
    return pd.DataFrame(out)


def run_combos():
    res = {}
    for L in (3, 5):
        D = dataset(L)
        mu, sg = np.load(OUT/f'oof_emos_L{L}.npy').T
        P2 = np.load(OUT/f'oof_M2_L{L}.npy')
        rel = (D.base >= 8).values                       # days where the forecast says it could be on
        Dr = D[rel].reset_index(drop=True); F = flags(Dr)
        r_kn = Dr.obs.values - mu[rel]                   # station minus direction-aware EMOS mean, out-of-fold (kn)
        r_p = Dr.y18.values - P2[rel][:, 2:].sum(1)      # kitable+ outcome minus out-of-fold probability
        out = {}
        for nm, r in (('resid_kn', r_kn), ('resid_p18', r_p)):
            T = scan(Dr, r, F)
            for fam in (1, 2, 3):
                k = T.order == fam
                T.loc[k, 'q_bh'] = multipletests(T.loc[k, 'p'], method='fdr_bh')[1]
                if fam >= 2 and 'p_interaction' in T:
                    kk = k & T.p_interaction.notna()
                    T.loc[kk, 'q_interaction'] = multipletests(T.loc[kk, 'p_interaction'], method='fdr_bh')[1]
            T['q_all'] = multipletests(T.p, method='fdr_bh')[1]
            out[nm] = dict(n_tests={int(o): int((T.order == o).sum()) for o in (1, 2, 3)},
                           n_q_lt_0_1=int((T.q_all < .1).sum()), n_p_lt_0_05=int((T.p < .05).sum()),
                           expected_false_pos_at_0_05=float(.05*len(T)),
                           top=T.sort_values('p').head(30).round(4).to_dict('records'),
                           top_interactions=T[T.order >= 2].sort_values('p_interaction').head(15).round(4).to_dict('records'))
            print(L, nm, 'tests', len(T), 'p<.05:', (T.p < .05).sum(), 'q<.1:', (T.q_all < .1).sum())
            print(T.sort_values('p').head(12)[['combo', 'n', 'mean_resid', 'p', 'q_all']].round(4).to_string())
        # honest out-of-sample test of "search for combinations": inside each outer fold, scan the training
        # months only, keep the 5 strongest conjunctions (any order) and add them as features to M2
        D_all = D; X2 = base_design(D_all, 2); y = D_all.cat.values; P = np.zeros((len(D_all), 5)); picked = []
        Fall = flags(D_all); relall = (D_all.base >= 8).values
        for mo, tr, te in lomo(D_all):
            trr = tr[relall[tr]]
            Dt = D_all.iloc[trr].reset_index(drop=True)
            m_ = EMOS().fit(*[x.values[trr] for x in emos_design(D_all, 2)], D_all.obs.values[trr])
            mu_t, _ = m_.predict(*[x.values[trr] for x in emos_design(D_all, 2)])   # in-sample residual for the scan
            T = scan(Dt, Dt.obs.values - mu_t, Fall.iloc[trr].reset_index(drop=True), max_order=2)
            top = T.sort_values('p').head(5).combo.tolist(); picked.append(top)
            X = X2.copy()
            for c in top: X['C_' + c] = Fall[c.split(' & ')].all(axis=1).astype(float)*relall
            P[te] = Ord(1.0).fit(X.values[tr], y[tr]).proba(X.values[te])
        S = scores(P, D_all); ref = scores(P2, D_all)
        from collections import Counter
        out['nested_combo_search'] = dict(rpss_gain_vs_M2=skill(S['rps'], ref['rps']), rps=compare(S['rps'], ref['rps'], D_all),
                                          b18=compare(S['b18'], ref['b18'], D_all), b22=compare(S['b22'], ref['b22'], D_all),
                                          most_picked=Counter(sum(picked, [])).most_common(10))
        print('nested combo search', out['nested_combo_search']['rpss_gain_vs_M2'], out['nested_combo_search']['rps'])
        res[L] = out
    save('combos', res)


# ================================================================= SECTION: ml (elastic net with all pairwise interactions, LightGBM + SHAP)
def ml_matrix(D):
    cols = ['base'] + sum([feat_cols(f) for f in FEATS], []) + ['fdir_sin', 'fdir_cos']
    M = D[cols].copy()
    for c in cols: M[c] = M[c].fillna(M[c].median())
    for s in SPOTS: M[f'is_{s}'] = (D.spot == s).astype(float)
    return M


def run_ml():
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler, PolynomialFeatures
    from sklearn.pipeline import make_pipeline
    import lightgbm as lgb, shap
    res = {}
    for L in (3,):
        D = dataset(L); M = ml_matrix(D); P2 = np.load(OUT/f'oof_M2_L{L}.npy'); ref = scores(P2, D)
        X2 = base_design(D, 2)
        cont = [c for c in M.columns if not c.startswith('is_')]
        # ---- elastic net, cumulative binaries P(Y>=k), all main effects + all pairwise products + direction-aware base design
        poly = PolynomialFeatures(2, interaction_only=True, include_bias=False)
        Zc = poly.fit_transform(StandardScaler().fit_transform(M[cont]))
        names = poly.get_feature_names_out(cont)
        Z = np.column_stack([X2.values, Zc]); zn = list(X2.columns) + list(names)
        grid = [(C, l1) for C in (0.02, 0.1, 0.5) for l1 in (0.5, 1.0)]

        def enet(C, l1):
            return make_pipeline(StandardScaler(), LogisticRegression(penalty='elasticnet', solver='saga', C=C, l1_ratio=l1, max_iter=3000, tol=1e-3))

        def fold(tr, te):
            g = inner_groups(D.month.values[tr], 3); yb = (D.cat.values >= 2).astype(int)
            best = None
            for C, l1 in grid:
                l = []
                for k in range(3):
                    itr, ite = tr[g != k], tr[g == k]
                    p = enet(C, l1).fit(Z[itr], yb[itr]).predict_proba(Z[ite])[:, 1]; l.append(((p - yb[ite])**2).mean())
                if best is None or np.mean(l) < best[0]: best = (np.mean(l), C, l1)
            cum = np.ones((len(te), 5))
            for k in (1, 2, 3, 4):
                yk = (D.cat.values[tr] >= k).astype(int)
                cum[:, k] = enet(best[1], best[2]).fit(Z[tr], yk).predict_proba(Z[te])[:, 1]
            cum = np.minimum.accumulate(cum, axis=1)
            return te, np.column_stack([cum[:, :-1] - cum[:, 1:], cum[:, -1]]), best
        outs = Parallel(n_jobs=14)(delayed(fold)(tr, te) for _, tr, te in lomo(D))
        Pe = np.zeros((len(D), 5))
        for te, p, b in outs: Pe[te] = p
        Se = scores(Pe, D)
        res['enet_pairwise'] = dict(n_terms=Z.shape[1], rpss_gain_vs_M2=skill(Se['rps'], ref['rps']), rps=compare(Se['rps'], ref['rps'], D),
                                    b18=compare(Se['b18'], ref['b18'], D), b22=compare(Se['b22'], ref['b22'], D),
                                    tuned=[b[1:] for _, _, b in outs])
        print('enet', res['enet_pairwise']['rpss_gain_vs_M2'], res['enet_pairwise']['rps'])
        # stability selection (kitable+), half-samples of weeks, fixed modal tuning
        Cs = pd.Series([b[1] for _, _, b in outs]).mode()[0]; l1s = pd.Series([b[2] for _, _, b in outs]).mode()[0]
        yb = (D.cat.values >= 2).astype(int); wk = D.week.values; uw = np.unique(wk)

        def sel(seed):
            r = np.random.default_rng(seed); ws = r.choice(uw, len(uw)//2, replace=False); idx = np.isin(wk, ws)
            m = enet(Cs, l1s).fit(Z[idx], yb[idx]); return (np.abs(m[-1].coef_[0]) > 1e-6)
        sels = np.array(Parallel(n_jobs=14)(delayed(sel)(s) for s in range(200)))
        freq = pd.Series(sels.mean(0), index=zn).sort_values(ascending=False)
        res['stability_selection'] = dict(C=Cs, l1=l1s, top=freq.head(40).round(3).to_dict(),
                                          interactions_selected_ge_0_6=freq[(freq >= .6) & freq.index.str.contains(' ')].round(3).to_dict())
        print(freq.head(30).round(2).to_string())
        # ---- LightGBM cumulative binaries, monotone in base, nested tuning
        cols = list(M.columns); mono = [1 if c == 'base' else 0 for c in cols]
        lg = [(nl, mc) for nl in (4, 8) for mc in (20, 60)]

        def mk(nl, mc):
            return lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=nl, min_child_samples=mc, subsample=0.8, subsample_freq=1,
                                      colsample_bytree=0.8, reg_lambda=1.0, monotone_constraints=mono, verbose=-1, n_jobs=1)

        def lfold(tr, te):
            g = inner_groups(D.month.values[tr], 3); yb = (D.cat.values >= 2).astype(int); best = None
            for nl, mc in lg:
                l = []
                for k in range(3):
                    itr, ite = tr[g != k], tr[g == k]
                    p = mk(nl, mc).fit(M.values[itr], yb[itr]).predict_proba(M.values[ite])[:, 1]; l.append(((p - yb[ite])**2).mean())
                if best is None or np.mean(l) < best[0]: best = (np.mean(l), nl, mc)
            cum = np.ones((len(te), 5))
            for k in (1, 2, 3, 4):
                cum[:, k] = mk(best[1], best[2]).fit(M.values[tr], (D.cat.values[tr] >= k).astype(int)).predict_proba(M.values[te])[:, 1]
            cum = np.minimum.accumulate(cum, axis=1)
            return te, np.column_stack([cum[:, :-1] - cum[:, 1:], cum[:, -1]]), best
        outs = Parallel(n_jobs=14)(delayed(lfold)(tr, te) for _, tr, te in lomo(D))
        Pl = np.zeros((len(D), 5))
        for te, p, b in outs: Pl[te] = p
        Sl = scores(Pl, D)
        # same LightGBM with only base + direction + spot (to separate "flexible scaling" from "patterns")
        res['lightgbm_all'] = dict(rpss_gain_vs_M2=skill(Sl['rps'], ref['rps']), rps=compare(Sl['rps'], ref['rps'], D),
                                   b18=compare(Sl['b18'], ref['b18'], D), b22=compare(Sl['b22'], ref['b22'], D))
        print('lgbm', res['lightgbm_all'])
        # SHAP interaction values on a full-data fit (kitable+)
        nl, mc = pd.Series([(b[1], b[2]) for _, _, b in outs]).mode()[0]
        mdl = mk(nl, mc).fit(M.values, (D.cat.values >= 2).astype(int))
        ex = shap.TreeExplainer(mdl)
        sv = ex.shap_values(M.values); sv = sv[1] if isinstance(sv, list) else sv
        iv = ex.shap_interaction_values(M.values); iv = iv[1] if isinstance(iv, list) else iv
        main = pd.Series(np.abs(sv).mean(0), index=cols).sort_values(ascending=False)
        A = np.abs(iv).mean(0); pairs = []
        for i, j in itertools.combinations(range(len(cols)), 2): pairs.append((cols[i] + ' x ' + cols[j], 2*A[i, j]))
        pairs = pd.Series(dict(pairs)).sort_values(ascending=False)
        res['shap'] = dict(main_mean_abs=main.round(4).to_dict(), top_interactions=pairs.head(20).round(4).to_dict())
        print(main.head(12).round(3).to_string()); print(pairs.head(12).round(4).to_string())
    save('ml', res)


# ================================================================= SECTION: bayes (hierarchical ordinal, partial pooling across spots)
def run_bayes():
    import os
    os.environ['PYTENSOR_FLAGS'] = 'mode=NUMBA,cxx='   # no Python headers on this machine -> numba backend
    import bambi as bmb, arviz as az
    L = 3; D = dataset(L).copy()
    zf = ['base', 'pers_min', 'spell', 'trend72', 'model_sd', 'dp12_min', 'pmin_fc', 'run_sd', 'dur15', 'gustf', 'rain_fc',
          'sea_minus_air_fc', 'geo_kn', 'shear100', 'springs']
    for c in zf:
        x = D[c].fillna(D[c].median()); D[c + '_z'] = (x - x.mean())/x.std()
    D['ds'] = D.fdir_sin.fillna(0); D['dc'] = D.fdir_cos.fillna(0)
    D['cat_o'] = pd.Categorical(D.cat, categories=[0, 1, 2, 3, 4], ordered=True)
    hyp = ['pers_min_z', 'spell_z', 'trend72_z', 'model_sd_z', 'dp12_min_z', 'pmin_fc_z', 'run_sd_z', 'dur15_z', 'gustf_z',
           'rain_fc_z', 'sea_minus_air_fc_z', 'geo_kn_z', 'shear100_z', 'springs_z', 'season_sin', 'season_cos']
    # spot-specific scaling + direction as FIXED effects (well identified: 450-640 days per spot);
    # partial pooling (random slopes by spot) only for the hypothesis effects
    base = 'spot + spot:base_z + spot:base_z:ds + spot:base_z:dc + spot:ds + spot:dc'
    pooled = 'trend72_z + spell_z + pers_min_z + model_sd_z + dp12_min_z + rain_fc_z + sea_minus_air_fc_z + geo_kn_z'
    forms = {
        'baseline': f'cat_o ~ {base}',
        'main_effects': f'cat_o ~ {base} + {" + ".join(hyp)} + (0 + {pooled} | spot)',
        'interactions': (f'cat_o ~ {base} + {" + ".join(hyp)} + trend72_z:pers_min_z + trend72_z:model_sd_z + trend72_z:spell_z + '
                         f'spell_z:pers_min_z + model_sd_z:sea_minus_air_fc_z + dp12_min_z:rain_fc_z + dp12_min_z:ds + dp12_min_z:dc + '
                         f'sea_minus_air_fc_z:season_sin + sea_minus_air_fc_z:season_cos + trend72_z:season_sin + trend72_z:season_cos + '
                         f'pers_min_z:season_cos + spell_z:season_cos + geo_kn_z:ds + geo_kn_z:dc + geo_kn_z:base_z + model_sd_z:base_z + '
                         f'sea_minus_air_fc_z:base_z + trend72_z:base_z + pers_min_z:base_z + (0 + trend72_z + spell_z + model_sd_z + sea_minus_air_fc_z + geo_kn_z | spot)'),
    }
    res = {}; idata = {}
    for nm, fm in forms.items():
        t = time.time()
        m = bmb.Model(fm, D, family='cumulative', priors={'common': bmb.Prior('Normal', mu=0, sigma=1), 'group_specific': bmb.Prior('Normal', mu=0, sigma=bmb.Prior('HalfNormal', sigma=0.5))})
        idata[nm] = m.fit(draws=1000, tune=1000, chains=4, cores=4, target_accept=0.95, max_treedepth=12, init='adapt_diag', idata_kwargs={'log_likelihood': True}, random_seed=1, progressbar=False)
        post = idata[nm].posterior
        pg = {}
        for v in post.data_vars:
            if '|' in v or 'threshold' in v or v.endswith('_sigma'): continue
            x = post[v].values.ravel(); pg[v] = dict(mean=float(x.mean()), eti94=[float(np.quantile(x, .03)), float(np.quantile(x, .97))], p_gt0=float((x > 0).mean()))
        # spot-specific slopes (fixed + spot offset) for the slope terms with random effects
        spot_eff = {}
        for v in post.data_vars:
            if v.endswith('|spot') and not v.startswith('1|'):
                term = v.split('|')[0]
                if term in post:
                    fx = post[term].values[..., None]; rnd = post[v].values
                    tot = fx + rnd
                    spot_eff[term] = {str(s): dict(mean=float(tot[..., i].mean()), p_gt0=float((tot[..., i] > 0).mean()))
                                      for i, s in enumerate(post[v].coords[list(post[v].coords)[-1]].values)}
        try:
            sm2 = az.summary(idata[nm]); rh = float(pd.to_numeric(sm2['r_hat'], errors='coerce').max()); ess = float(pd.to_numeric(sm2['ess_bulk'], errors='coerce').min())
        except Exception as e:
            rh = ess = float('nan'); print('diag failed', e)
        try:
            idata[nm].to_netcdf(str(OUT/f'bayes_{nm}.nc'))
        except Exception as e:
            print('save failed', e)
        res[nm] = dict(formula=fm, seconds=round(time.time() - t), rhat_max=rh, ess_min=ess, pooled=pg, by_spot=spot_eff)
        print(nm, 'done', round(time.time() - t), 's  rhat', round(rh, 3), 'ess', round(ess))
    try:
        cmp = az.compare(idata)
        res['loo_compare'] = cmp.round(2).astype(str).to_dict('index')
        print(cmp)
    except Exception as e:
        res['loo_compare'] = f'failed: {e}'
    save('bayes', res)


# ================================================================= SECTION: h2 (event verification, +-2 day window)
def run_h2():
    res = {}
    D = D0.copy()
    obs = D[D.L == 3].set_index(['spot', 'date']).cat               # truth per spot-day
    for L in (4, 5, 6, 7) if False else (5,):
        pass
    full = pd.read_parquet(OUT/'days.parquet'); full['date'] = pd.to_datetime(full.date)
    truth = full[full.L == 1].set_index(['spot', 'date']).cat
    for thr in (15, 18, 20):
        for L in (4, 5, 6, 7):
            x = full[full.L == L][['spot', 'date', 'ifs']].dropna()
            rows = []
            for _, r in x.iterrows():
                win = [truth.get((r.spot, r.date + pd.Timedelta(days=k))) for k in range(-2, 3)]
                win1 = win[1:4]
                if any(w is None for w in win): continue
                rows.append(dict(spot=r.spot, date=r.date, ev=r.ifs >= thr, same=win[2] >= 2, pm1=max(win1) >= 2, pm2=max(win) >= 2))
            T = pd.DataFrame(rows)
            if T.empty: continue
            T['week'] = T.date.dt.strftime('%G-%V')
            e = T[T.ev]; ne = T[~T.ev]

            def bci(sub, col):
                if len(sub) == 0: return None
                u = sub.week.unique(); g = {w: sub[sub.week == w][col].values for w in u}; bs = []
                for _ in range(1000):
                    s = RNG.choice(u, len(u)); v = np.concatenate([g[w] for w in s]); bs.append(v.mean())
                return [float(np.quantile(bs, .025)), float(np.quantile(bs, .975))]
            res[f'thr{thr}_L{L}'] = dict(n_events=int(len(e)), n_days=int(len(T)),
                                         hit_same_day=float(e.same.mean()) if len(e) else None, hit_pm1=float(e.pm1.mean()) if len(e) else None,
                                         hit_pm2=float(e.pm2.mean()) if len(e) else None, hit_pm2_ci=bci(e, 'pm2'),
                                         ref_pm2_all_days=float(T.pm2.mean()), ref_pm2_non_events=float(ne.pm2.mean()),
                                         ref_same_all_days=float(T.same.mean()))
            print(thr, L, res[f'thr{thr}_L{L}'])
    save('h2', res)


# ================================================================= SECTION: h5 (live nowcast: morning error predicts afternoon error)
def run_h5():
    H = pd.read_parquet(OUT/'hours_l1.parquet'); H['vt'] = pd.to_datetime(H.vt)
    hires = ['ukmo_uk_deterministic_2km', 'icon_d2', 'dmi_harmonie_arome_europe', 'knmi_harmonie_arome_europe']
    res = {}
    for label, models in (('hires_mean', hires), ('arome_hd', ['meteofrance_arome_france_hd']), ('ifs', ['ecmwf_ifs025'])):
        x = H[H.model.isin(models)].groupby(['spot', 'vt']).agg(f=('ws', 'mean'), o=('o', 'first'), dl=('dl', 'first')).reset_index()
        x['date'] = x.vt.dt.normalize(); x['hr'] = x.vt.dt.hour; x['e'] = x.o - x.f
        am = x[(x.hr >= 3) & (x.hr <= 7)].groupby(['spot', 'date']).agg(e_am=('e', 'mean'), n_am=('e', 'size'), f_am=('f', 'mean'))
        pm = x[(x.hr >= 9) & x.dl].groupby(['spot', 'date']).agg(e_pm=('e', 'mean'), n_pm=('e', 'size'), f_pm=('f', 'mean'), o_pm=('o', 'mean'))
        T = am.join(pm, how='inner').reset_index()
        T = T[(T.n_am >= 4) & (T.n_pm >= 4)]
        T['week'] = T.date.dt.strftime('%G-%V'); T['month'] = T.date.dt.strftime('%Y-%m')
        out = {}
        for sub_nm, sub in (('all_days', T), ('windy_fc_pm_ge_10', T[T.f_pm >= 10])):
            if len(sub) < 40: continue
            X = pd.get_dummies(sub.spot, drop_first=False).astype(float); X['e_am'] = sub.e_am
            m = sm.OLS(sub.e_pm, X).fit(cov_type='cluster', cov_kwds={'groups': pd.factorize(sub.week)[0]})
            fl = sub.e_am >= 2
            # out-of-sample: afternoon forecast f + spot bias (from training) vs f + spot bias + beta*e_am
            mae0, mae1 = [], []
            for mo in sub.month.unique():
                tr, te = sub[sub.month != mo], sub[sub.month == mo]
                Xt = pd.get_dummies(tr.spot).astype(float).reindex(columns=SPOTS, fill_value=0); Xe = pd.get_dummies(te.spot).astype(float).reindex(columns=SPOTS, fill_value=0)
                b0 = sm.OLS(tr.e_pm, Xt).fit(); b1 = sm.OLS(tr.e_pm, Xt.assign(e_am=tr.e_am)).fit()
                mae0 += list(np.abs(te.e_pm - b0.predict(Xe))); mae1 += list(np.abs(te.e_pm - b1.predict(Xe.assign(e_am=te.e_am))))
            out[sub_nm] = dict(n=int(len(sub)), slope_e_am=float(m.params['e_am']), slope_ci=[float(v) for v in m.conf_int().loc['e_am']],
                               p=float(m.pvalues['e_am']), r=float(np.corrcoef(sub.e_am, sub.e_pm)[0, 1]),
                               p_pm_above_if_am_ge2=float((sub[fl].e_pm > 0).mean()) if fl.sum() else None, n_am_ge2=int(fl.sum()),
                               p_pm_above_otherwise=float((sub[~fl].e_pm > 0).mean()),
                               cv_mae_pm_bias_only=float(np.mean(mae0)), cv_mae_pm_with_morning_error=float(np.mean(mae1)))
        res[label] = out
        print(label, out)
    save('h5', res)


# ================================================================= SECTION: h6 (disagreement -> uncertainty, EMOS scale)
def run_h6():
    res = {}
    for L in (1, 3, 5):
        D = dataset(L); Xm, Xs = emos_design(D, 2)
        mu0, sg0 = cv_emos(D, Xm, Xs); c0 = crps_c(D, mu0, sg0); P0 = emos_probs(mu0, sg0)
        r = {}
        for extra in (['model_sd'], ['run_sd'], ['model_sd', 'run_sd'], ['trend72'], ['dp12_min'], ['rain_fc'], ['geo_kn']):
            Xs2 = Xs.copy()
            for c in extra: Xs2[c] = D[c].fillna(D[c].median())
            mu, sg = cv_emos(D, Xm, Xs2); c1 = crps_c(D, mu, sg); P1 = emos_probs(mu, sg)
            full = EMOS().fit(Xm.values, Xs2.values, D.obs.values)
            r['+'.join(extra) + '_in_sigma'] = dict(crps=float(c1.mean()), crps_ref=float(c0.mean()), crps_cmp=compare(c1, c0, D),
                                                   rps_cmp=compare(rps(P1, D.cat.values), rps(P0, D.cat.values), D),
                                                   sigma_coefs_std=[float(v) for v in full.w[full.pa + 1 + Xs.shape[1]:]])
        # same features in the mean as well as the scale
        for extra in (['model_sd'], ['trend72'], ['spell'], ['pers_min'], ['dp12_min']):
            Xm2 = Xm.copy(); Xs2 = Xs.copy()
            for c in extra:
                Xm2[c] = D[c].fillna(D[c].median()); Xs2[c] = D[c].fillna(D[c].median())
            mu, sg = cv_emos(D, Xm2, Xs2); c1 = crps_c(D, mu, sg)
            r['+'.join(extra) + '_in_mu_and_sigma'] = dict(crps=float(c1.mean()), crps_cmp=compare(c1, c0, D))
        # does the baseline do worse on high-spread days? (the hypothesis as stated)
        hi = (D.model_sd >= 3).values
        P2 = np.load(OUT/f'oof_M2_L{L}.npy'); rr = rps(P2, D.cat.values)
        r['rps_M2_high_spread_days'] = float(rr[hi].mean()); r['rps_M2_other_days'] = float(rr[~hi].mean()); r['n_high_spread'] = int(hi.sum())
        rel = (D.base >= 8).values
        r['rps_M2_high_spread_days_base_ge8'] = float(rr[hi & rel].mean()); r['rps_M2_other_days_base_ge8'] = float(rr[~hi & rel].mean())
        r['n_high_spread_base_ge8'] = int((hi & rel).sum())
        res[L] = r
        print(L, {k: (round(v['crps_cmp']['mean_diff'], 4), v['crps_cmp']['ci'], round(v['crps_cmp']['p_dm'], 4)) for k, v in r.items() if isinstance(v, dict)})
    save('h6', res)


for s in SECTIONS:
    t = time.time(); print('#####', s)
    globals()[f'run_{s}']()
    print('#####', s, round(time.time() - t), 's')
