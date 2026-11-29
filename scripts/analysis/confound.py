# reuse patterns.py machinery up to section A, then split residuals by sector x condition
import runpy, sys, statistics as st
from collections import defaultdict
src = open(sys.argv[4]).read().split('# ========== A.')[0]
g = {}; sys.argv = sys.argv[:4]; exec(compile(src, 'patterns_head', 'exec'), g)
truth, obs, fc, hist, CORE = g['truth'], g['obs'], g['fc'], g['hist'], g['CORE']
dl_hours, vmean, good, sst, boot_ci, st_ = g['dl_hours'], g['vmean'], g['good'], g['sst'], g['boot_ci'], st
for L in (1, 5):
    pts = []
    for d in truth:
        for h in dl_hours(d):
            if h not in obs: continue
            v = [fc[(m, L)][h] for m in CORE if h in fc.get((m, L), {})]
            if len(v) < 2: continue
            f = st.mean(x[0] for x in v)
            if f < 8: continue
            fd = vmean([x[1] for x in v if x[1] is not None]); hi = hist.get(h)
            if not hi: continue
            sec = 'SW/S (180-247)' if 180 <= fd < 248 else 'W (248-292)' if 248 <= fd < 293 else 'NW (293-338)' if 293 <= fd <= 338 else None
            if not sec: continue
            pts.append(dict(d=d, f=f, o=obs[h][0], sec=sec, rain=('wet' if (hi[0] or 0) >= 0.1 else 'dry'),
                            stab=('air warmer than sea' if sst(d)-hi[1] < 0 else 'air colder than sea'),
                            lh=(h.hour + (1 if 3 < h.month < 11 else 0)), summer=3 < d.month < 10))
    print(f'\n== lead {L}: ratio obs/forecast (95% CI by day-bootstrap), forecast >= 8 kn, good-ish directions')
    for key in ('rain', 'stab', 'aft', 'summer_aft'):
        for sec in ('SW/S (180-247)', 'W (248-292)', 'NW (293-338)'):
            grp = defaultdict(lambda: defaultdict(list))
            for p in pts:
                if p['sec'] != sec: continue
                if key == 'aft': k = 'afternoon 14-18' if 14 <= p['lh'] < 18 else 'morning <12' if p['lh'] < 12 else None
                elif key == 'summer_aft':
                    if not p['summer']: continue
                    k = 'Apr-Sep afternoon' if 14 <= p['lh'] < 18 else 'Apr-Sep morning' if p['lh'] < 12 else None
                else: k = p[key]
                if k: grp[k][p['d']].append(p)
            line = []
            for k, byday in sorted(grp.items()):
                allp = [p for ps in byday.values() for p in ps]
                if len(byday) < 6: line.append(f'{k}: n/a ({len(byday)}d)'); continue
                ratio = lambda ps: sum(p['o'] for p in ps)/sum(p['f'] for p in ps)
                ci = boot_ci({d: ps for d, ps in byday.items()}, ratio)
                line.append(f'{k}: {ratio(allp):.2f} [{ci[0]}-{ci[1]}] ({len(byday)}d)')
            print(f'  {key:10s} {sec:15s} ' + ' | '.join(line))
