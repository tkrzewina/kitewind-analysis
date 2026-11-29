"""Upwind land along each bearing from a point, using OSM natural=coastline (land is on the LEFT of way direction).
Usage: python3 -I exposure.py coast.json lat lon [R_max_km]
Prints JSON: per bearing (1 deg) -> shore offset, land km within 2/5/10/20 km, open-water fetch.
"""
import json, math, sys

def load(path):
    els = json.load(open(path))['elements']
    return [[(p['lat'], p['lon']) for p in e['geometry']] for e in els if e.get('type') == 'way' and e.get('geometry')]

def exposure(ways, lat0, lon0, rmax=30.0):
    kx = 111.320*math.cos(math.radians(lat0)); ky = 110.574
    segs = []
    for w in ways:
        pts = [((lo-lon0)*kx, (la-lat0)*ky) for la, lo in w]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if min(math.hypot(x1, y1), math.hypot(x2, y2)) <= rmax+2 or True:
                if max(abs(x1), abs(x2)) < rmax+5 and max(abs(y1), abs(y2)) < rmax+5:
                    segs.append((x1, y1, x2, y2))
    out = {}
    starts = []
    rays = {}
    for b in range(360):
        rx, ry = math.sin(math.radians(b)), math.cos(math.radians(b))
        cr = []
        for x1, y1, x2, y2 in segs:
            dx, dy = x2-x1, y2-y1
            den = rx*dy - ry*dx            # cross(r, d)
            if abs(den) < 1e-12: continue
            # solve origin + t r = P + u d
            t = (x1*dy - y1*dx)/den
            u = (x1*ry - y1*rx)/den
            if 0 <= u <= 1 and 0 < t <= rmax:
                into_land = (dx*ry - dy*rx) > 0  # r to the left of d -> entering land side
                cr.append((t, into_land))
        cr.sort()
        rays[b] = cr
        if cr: starts.append(not cr[0][1])  # first crossing goes sea->land => started at sea (False=land?)
    # starts: True means first crossing was land->sea, i.e. the point is on land
    on_land = sum(1 for s in starts if s) >= len(starts)/2
    for b, cr in rays.items():
        state = on_land; last = 0.0; land = [];
        for t, into_land in cr:
            if into_land == state:   # inconsistent toggle (overlapping ways) -> skip
                continue
            if state: land.append((last, t))
            state = into_land; last = t
        if state: land.append((last, rmax))
        def land_within(R): return sum(max(0, min(b2, R)-a) for a, b2 in land if a < R)
        shore = land[0][1] if land and land[0][0] == 0 else 0.0
        # land beyond the shoreline offset
        rest = [(a, b2) for a, b2 in land if a > 0] if shore else land
        fetch = rest[0][0]-shore if rest else rmax-shore
        out[b] = dict(shore=round(shore, 3), l2=round(land_within(2), 2), l5=round(land_within(5), 2),
                      l10=round(land_within(10), 2), l20=round(land_within(20), 2), fetch=round(fetch, 1))
    return dict(on_land=on_land, rays=out)

if __name__ == '__main__':
    ways = load(sys.argv[1])
    lat, lon = float(sys.argv[2]), float(sys.argv[3])
    print(json.dumps(exposure(ways, lat, lon, float(sys.argv[4]) if len(sys.argv) > 4 else 30.0)))
