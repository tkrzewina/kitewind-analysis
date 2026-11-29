"""Round 2: do the conjunctions flagged by the scan replicate in both years (2025 vs 2026)?
Usage: .venv/bin/python -I scripts/analysis/r2_replicate.py logs/analysis/round2"""
import sys, json
from pathlib import Path
OUT = Path(sys.argv[1]); sys.argv = [sys.argv[0], str(OUT)]
sys.path.insert(0, str(Path(__file__).parent))
import numpy as np, pandas as pd, statsmodels.api as sm
import r2_models as R

C = json.load(open(OUT/'combos.json')); res = {}
for L in ('3', '5'):
    D = R.dataset(int(L)); mu, sg = np.load(OUT/f'oof_emos_L{L}.npy').T; P2 = np.load(OUT/f'oof_M2_L{L}.npy')
    rel = (D.base >= 8).values; Dr = D[rel].reset_index(drop=True); F = R.flags(Dr)
    resid = {'resid_kn': Dr.obs.values - mu[rel], 'resid_p18': Dr.y18.values - P2[rel][:, 2:].sum(1)}
    yr = Dr.date.dt.year.values; rows = []
    for nm in resid:
        for t in C[L][nm]['top']:
            if t['q_all'] >= 0.1: continue
            m = F[t['combo'].split(' & ')].all(axis=1).values; r = resid[nm]; row = dict(L=L, resid=nm, combo=t['combo'], n=t['n'], effect_all=t['effect'], q=t['q_all'])
            for y in (2025, 2026):
                k = yr == y
                if m[k].sum() < 5: row[f'n_{y}'] = int(m[k].sum()); continue
                X = sm.add_constant(m[k].astype(float)); g = pd.factorize(Dr.week.values[k])[0]
                f = sm.OLS(r[k], X).fit(cov_type='cluster', cov_kwds={'groups': g})
                row.update({f'n_{y}': int(m[k].sum()), f'eff_{y}': float(f.params[1]), f'p_{y}': float(f.pvalues[1])})
            row['replicates'] = bool(all(row.get(f'p_{y}', 1) < 0.05 for y in (2025, 2026)) and np.sign(row.get('eff_2025', 0)) == np.sign(row.get('eff_2026', 1)))
            row['same_sign'] = bool(np.sign(row.get('eff_2025', 0)) == np.sign(row.get('eff_2026', 0)) != 0)
            rows.append(row)
    res[L] = rows
    T = pd.DataFrame(rows); print('L', L); print(T[['resid', 'combo', 'n', 'effect_all', 'q', 'n_2025', 'eff_2025', 'p_2025', 'n_2026', 'eff_2026', 'p_2026', 'replicates']].round(3).to_string())
json.dump(res, open(OUT/'replicate.json', 'w'), indent=1)

# ---- strict version: discover on 2025 only (FDR), confirm on 2026 (one-sided in the discovered direction)
from statsmodels.stats.multitest import multipletests
strict = {}
for L in ('3', '5'):
    D = R.dataset(int(L)); mu, sg = np.load(OUT/f'oof_emos_L{L}.npy').T; P2 = np.load(OUT/f'oof_M2_L{L}.npy')
    rel = (D.base >= 8).values; Dr = D[rel].reset_index(drop=True); F = R.flags(Dr)
    yr = Dr.date.dt.year.values
    for nm, r in (('resid_kn', Dr.obs.values - mu[rel]), ('resid_p18', Dr.y18.values - P2[rel][:, 2:].sum(1))):
        k = yr == 2025
        T = R.scan(Dr[k].reset_index(drop=True), r[k], F[k].reset_index(drop=True), min_n=12)
        T['q'] = multipletests(T.p, method='fdr_bh')[1]
        disc = T[T.q < 0.1].sort_values('p')
        rows = []
        for _, t in disc.iterrows():
            m = F[t.combo.split(' & ')].all(axis=1).values; kk = yr == 2026
            if m[kk].sum() < 5:
                rows.append(dict(combo=t.combo, n25=int(t.n), eff25=float(t.effect), n26=int(m[kk].sum()), confirmed=None)); continue
            X = sm.add_constant(m[kk].astype(float)); g = pd.factorize(Dr.week.values[kk])[0]
            f = sm.OLS(r[kk], X).fit(cov_type='cluster', cov_kwds={'groups': g})
            p1 = f.pvalues[1]/2 if np.sign(f.params[1]) == np.sign(t.effect) else 1 - f.pvalues[1]/2
            rows.append(dict(combo=t.combo, n25=int(t.n), eff25=float(t.effect), q25=float(t.q), n26=int(m[kk].sum()), eff26=float(f.params[1]), p26_one_sided=float(p1)))
        R2 = pd.DataFrame(rows)
        if len(R2) and 'p26_one_sided' in R2:
            ok = R2.p26_one_sided.notna()
            R2.loc[ok, 'q26'] = multipletests(R2.loc[ok, 'p26_one_sided'], method='fdr_bh')[1]
            R2['confirmed'] = R2.get('q26', pd.Series(np.nan, index=R2.index)) < 0.1
        strict[f'L{L}_{nm}'] = dict(n_tests_2025=int(len(T)), n_discovered=int(len(disc)), results=R2.round(4).to_dict('records'))
        print(f'\nSTRICT L{L} {nm}: {len(T)} tests on 2025, {len(disc)} discovered (q<0.1)')
        if len(R2): print(R2.round(3).to_string())
json.dump(strict, open(OUT/'replicate_strict.json', 'w'), indent=1)
