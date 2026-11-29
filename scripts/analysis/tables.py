import sys, statistics as st, json
src = open(sys.argv[4]).read().split("R['daily'] = {}")[0]
g = {}; sys.argv = sys.argv[:4]; exec(compile(src, 'p', 'exec'), g)
for L0 in (3, 5, 7):
    data = g['build'](L0)
    print(f'\n== lead {L0}: P(kitable+) / P(great+) by forecast score and forecast direction (IFS dir)')
    for lo, hi in ((6, 10), (10, 14), (14, 18), (18, 99)):
        row = []
        for name, fn in (('SW', lambda r: r['dir_sw']), ('W', lambda r: not r['dir_sw'] and not r['dir_nw']), ('NW', lambda r: r['dir_nw'])):
            gg = [r for r in data if lo <= r['base'] < hi and fn(r)]
            row.append(f"{name}: {st.mean(r['y18'] for r in gg):.0%}/{st.mean(r['y22'] for r in gg):.0%} (n={len(gg)})" if gg else f'{name}: -')
        print(f'  {lo}-{hi} kn  ' + ' | '.join(row))
    if L0 < 7:
        print(f'  persistence (forecast >= 12 kn in ALL runs from 7 days down to {L0}) vs appeared late, among days whose latest score is 12-18 kn:')
        gg = [r for r in data if 12 <= r['base'] < 18]
        for lab, f in (('persistent', lambda r: r['pers_min'] >= 12), ('appeared late', lambda r: r['pers_min'] < 12)):
            x = [r for r in gg if f(r)]
            if x: print(f"     {lab:14s} n={len(x):3d}  kitable+ {st.mean(r['y18'] for r in x):.0%}  great+ {st.mean(r['y22'] for r in x):.0%}")
        for lab, f in (('trending up', lambda r: r['trend'] > 2), ('steady', lambda r: -2 <= r['trend'] <= 2), ('trending down', lambda r: r['trend'] < -2)):
            x = [r for r in gg if f(r)]
            if x: print(f"     {lab:14s} n={len(x):3d}  kitable+ {st.mean(r['y18'] for r in x):.0%}  great+ {st.mean(r['y22'] for r in x):.0%}")
