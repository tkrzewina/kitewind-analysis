import json, math, sys
sys.path.insert(0, sys.argv[1]); from exposure import load, exposure
ways = load(sys.argv[2])
def snap(lat0, lon0, inland_m=60):
    kx = 111.320*math.cos(math.radians(lat0)); ky = 110.574
    best = None
    for w in ways:
        for (la1, lo1), (la2, lo2) in zip(w, w[1:]):
            x1, y1, x2, y2 = (lo1-lon0)*kx, (la1-lat0)*ky, (lo2-lon0)*kx, (la2-lat0)*ky
            dx, dy = x2-x1, y2-y1; L2 = dx*dx+dy*dy
            if L2 == 0: continue
            u = max(0, min(1, -(x1*dx+y1*dy)/L2)); px, py = x1+u*dx, y1+u*dy
            dd = math.hypot(px, py)
            if best is None or dd < best[0]: best = (dd, px, py, dx, dy)
    dd, px, py, dx, dy = best; L = math.hypot(dx, dy)
    nx, ny = -dy/L, dx/L          # left normal = land side
    px += nx*inland_m/1000; py += ny*inland_m/1000
    return lat0+py/ky, lon0+px/kx, dd
def land5(v): return v['l5'] - min(v['shore'], 0.5)      # ignore up to 500 m of beach/dune setback
def arcs(r, thr5=0.3, _unused=None):
    good = [b for b in range(360) if land5(r[b]) <= thr5]
    # contiguous arcs (wrap)
    s = set(good); out = []
    for b in range(360):
        if b in s and (b-1) % 360 not in s:
            e = b
            while (e+1) % 360 in s and (e+1) % 360 != b: e = (e+1) % 360
            out.append((b, e))
    return out
sites = json.loads(sys.argv[3])
for name, (lat, lon) in sites.items():
    sl, so, dd = snap(lat, lon)
    ex = exposure(ways, sl, so)['rays']; r = {int(k): v for k, v in ex.items()}
    a_strict = arcs(r, 0.1); a_mid = arcs(r, 0.5); a_loose = arcs(r, 1.5)
    print(f'{name:22s} snapped {sl:.4f},{so:.4f} ({dd*1000:.0f} m off)  land<0.1km/5km: {a_strict}  <0.5km: {a_mid}  <1.5km: {a_loose}')
    print('     land km in first 5 km by bearing: ' + ' '.join(f'{b}:{land5(r[b]):.1f}' for b in range(0, 360, 10)))
