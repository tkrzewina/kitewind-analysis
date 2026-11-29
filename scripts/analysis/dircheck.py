import sys, statistics as st
from collections import defaultdict
src = open(sys.argv[4]).read().split('# ========== A.')[0]
g = {}; sys.argv = sys.argv[:4]; exec(compile(src, 'p', 'exec'), g)
truth, obs, fc, dl_hours, vmean, good = g['truth'], g['obs'], g['fc'], g['dl_hours'], g['vmean'], g['good']
grp = defaultdict(list)
for d in truth:
    for h in dl_hours(d):
        if h not in obs or obs[h][1] is None: continue
        v = fc.get(('ecmwf_ifs025', 1), {}).get(h)
        if not v or v[0] < 10 or v[1] is None: continue
        sec = int(v[1] // 30) * 30
        diff = (obs[h][1] - v[1] + 180) % 360 - 180
        grp[sec].append((diff, obs[h][0], v[0], good(obs[h][1])))
print('IFS lead-1 dir bin | n hours | median station-minus-forecast dir | station/forecast speed | share of hours station dir in good range')
for sec in sorted(grp):
    x = grp[sec]
    print(f'  {sec:3d}-{sec+30:3d}  n={len(x):4d}  dir diff {st.median(a for a,*_ in x):+6.1f}  speed ratio {sum(b for _,b,_,_ in x)/sum(c for *_,c,_ in x):.2f}  station-good {sum(1 for *_,q in x if q)/len(x):.0%}')
