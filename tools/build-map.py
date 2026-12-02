#!/usr/bin/env python3
"""Build the world map files (public/geo/world-lo.json, world-hi.json) from Natural Earth.

No dependencies. Input is Natural Earth's 1:10m "admin 0 map units" GeoJSON (public domain):
  curl -LO https://cdn.jsdelivr.net/gh/nvkelso/natural-earth-vector@v5.1.2/geojson/ne_10m_admin_0_map_units.geojson
  python3 tools/build-map.py ne_10m_admin_0_map_units.geojson

Each map unit gets the place key the app uses (ISO 3166 alpha-2, GB-ENG/SCT/WLS/NIR for the UK,
UM-xx for the US minor islands). Units that share a key are merged into one shape. Borders are
turned into shared arcs before simplifying, so neighbours still line up exactly afterwards.
Output is TopoJSON with one object, "world"; each geometry has id = place key and properties.name.
"""
import json, math, os, sys

# map unit (SU_A3) -> place key, where it isn't simply ISO_A2_EH. None = leave out.
UNIT = {
    "ENG": "GB-ENG", "SCT": "GB-SCT", "WLS": "GB-WLS", "NIR": "GB-NIR",
    "GAZ": "IL", "WEB": "IL",
    "CYN": "CY", "CNM": "CY", "ESB": "CY", "WSB": "CY",
    "SOL": "XS",
    "KAS": "IN", "SPI": "AR", "USG": "CU", "BRT": "EG", "KNX": "KR", "KNZ": "KP", "SYU": "SY",
    "BRI": "BR", "KAB": "KZ", "ATC": "AU", "CSI": "AU", "CLP": "FR",
    "BJN": None, "SER": None, "PFA": None, "PGA": None, "SCR": None,
    "BQI": "UM-BQ", "DQI": "UM-DQ", "FQI": "UM-FQ", "HQI": "UM-HQ", "JQI": "UM-JQ",
    "KQI": "UM-KQ", "LQI": "UM-LQ", "MQI": "UM-MQ", "WQI": "UM-WQ",
}
# display names (otherwise NAME_LONG of the unit)
NAME = {
    "AG": "Antigua and Barbuda", "AU": "Australia", "BA": "Bosnia and Herzegovina", "BE": "Belgium",
    "CN": "China", "CY": "Cyprus", "CZ": "Czechia", "EG": "Egypt", "FK": "Falkland Islands",
    "FO": "Faroe Islands", "FR": "France", "GB-NIR": "Northern Ireland", "GE": "Georgia",
    "GS": "South Georgia and the South Sandwich Islands", "HM": "Heard Island and McDonald Islands",
    "IL": "Israel", "IN": "India", "IQ": "Iraq", "KP": "North Korea", "KR": "South Korea",
    "KZ": "Kazakhstan", "MO": "Macau", "NL": "Netherlands", "NO": "Norway", "PG": "Papua New Guinea",
    "PT": "Portugal", "RS": "Serbia", "SO": "Somalia", "SY": "Syria", "SZ": "Eswatini",
    "TZ": "Tanzania", "US": "United States", "VA": "Vatican City", "CV": "Cabo Verde",
    "AR": "Argentina", "BR": "Brazil", "CU": "Cuba", "SJ": "Svalbard", "UM-WQ": "Wake Island",
    "UM-MQ": "Midway Atoll", "CI": "Côte d'Ivoire", "CC": "Cocos (Keeling) Islands",
    "ST": "São Tomé and Príncipe", "BL": "Saint Barthélemy", "MF": "Saint Martin",
    "VI": "U.S. Virgin Islands", "CG": "Republic of the Congo", "CD": "DR Congo", "GM": "Gambia",
    "XS": "Somaliland", "LA": "Laos", "RU": "Russia", "SX": "Sint Maarten", "TL": "Timor-Leste",
}
# simplify tolerance (degrees), smallest island kept (degrees across), quantization
LEVELS = {"lo": (0.08, 0.4, 1e5), "hi": (0.01, 0.03, 2e5)}


def area(r):
    return sum(r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1] for i in range(len(r) - 1)) / 2


def orient(poly):
    """outer ring counter-clockwise, holes clockwise (planar lon/lat)"""
    out = []
    for i, r in enumerate(poly):
        a = area(r)
        out.append(r[::-1] if (i == 0) == (a < 0) else r)
    return out


def inside(pt, r):
    x, y, c = pt[0], pt[1], False
    for i in range(len(r) - 1):
        (x1, y1), (x2, y2) = r[i], r[i + 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def dissolve(polys):
    """merge touching polygons: drop edges walked both ways, then rebuild rings"""
    cnt, nxt = {}, {}
    for poly in polys:
        for r in orient(poly):
            for i in range(len(r) - 1):
                a, b = r[i], r[i + 1]
                if a == b:
                    continue
                if cnt.get((b, a), 0) > 0:
                    cnt[(b, a)] -= 1
                else:
                    cnt[(a, b)] = cnt.get((a, b), 0) + 1
    for (a, b), n in cnt.items():
        for _ in range(n):
            nxt.setdefault(a, []).append(b)
    rings = []
    for s in list(nxt):
        while nxt.get(s):
            ring, c = [s], s
            while True:
                c = nxt[c].pop()
                ring.append(c)
                if c == s:
                    break
            if len(ring) >= 4:
                rings.append(ring)
    outer = [r for r in rings if area(r) > 0]
    holes = [r for r in rings if area(r) <= 0]
    polys = [[r] for r in outer]
    for h in holes:
        for p in sorted(polys, key=lambda p: abs(area(p[0]))):
            if inside(h[0], p[0]) or inside(h[len(h) // 2], p[0]):
                p.append(h)
                break
    return polys


def dp(pts, tol):
    """Douglas-Peucker, endpoints kept"""
    n = len(pts)
    if n < 3:
        return pts
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    t2 = tol * tol
    while stack:
        i, j = stack.pop()
        (ax, ay), (bx, by) = pts[i], pts[j]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        best, bk = -1, -1
        for k in range(i + 1, j):
            px, py = pts[k]
            if L == 0:
                d = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
                d = (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2
            if d > best:
                best, bk = d, k
        if best > t2:
            keep[bk] = True
            stack += [(i, bk), (bk, j)]
    return [p for p, k in zip(pts, keep) if k]


def simplify(arc, tol):
    if arc[0] == arc[-1]:  # a whole ring: split at the farthest point so it keeps a shape
        n = len(arc) - 1
        f = max(range(n), key=lambda k: (arc[k][0] - arc[0][0]) ** 2 + (arc[k][1] - arc[0][1]) ** 2)
        a, b = dp(arc[: f + 1], tol), dp(arc[f:], tol)
        out = a + b[1:]
        if len(out) < 5:  # tiny island: keep a quadrilateral
            idx = sorted({0, n // 4, n // 2, 3 * n // 4, n})
            out = [arc[k] for k in idx]
        return out
    return dp(arc, tol)


def main(src):
    feats = json.load(open(src))["features"]
    groups, names = {}, {}
    for f in feats:
        p = f["properties"]
        su = p["SU_A3"]
        key = UNIT[su] if su in UNIT else p["ISO_A2_EH"]
        if not key or key == "-99":
            if su not in UNIT:
                print("skipped unit", su, p["NAME"], file=sys.stderr)
            continue
        g = f["geometry"]
        ps = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        ps = [[[tuple(c[:2]) for c in r] for r in poly] for poly in ps]
        groups.setdefault(key, []).append((su, ps))
        if key not in names or su == p["ADM0_A3"]:
            names[key] = p["NAME_LONG"]
    names.update({k: v for k, v in NAME.items() if k in groups})

    shapes = {}
    for key, units in groups.items():
        polys = [poly for _, ps in units for poly in ps]
        shapes[key] = dissolve(polys) if len(units) > 1 else [orient(p) for p in polys]

    # junctions: points whose neighbours differ between the rings that use them
    nb, junc = {}, set()
    for polys in shapes.values():
        for poly in polys:
            for r in poly:
                m = len(r) - 1
                for i in range(m):
                    pr = frozenset((r[i - 1], r[i + 1]))
                    q = nb.get(r[i])
                    if q is None:
                        nb[r[i]] = pr
                    elif q != pr:
                        junc.add(r[i])

    arcs, index = [], {}

    def arc_id(a):
        t = tuple(a)
        if t in index:
            return index[t]
        rt = t[::-1]
        if rt in index:
            return ~index[rt]
        index[t] = len(arcs)
        arcs.append(list(t))
        return index[t]

    geo = {}
    for key, polys in shapes.items():
        out = []
        for poly in polys:
            rr = []
            for r in poly:
                r = r[:-1]
                js = [i for i, p in enumerate(r) if p in junc]
                if not js:  # free ring: start at its smallest point so twins match
                    s = min(range(len(r)), key=lambda i: r[i])
                    r = r[s:] + r[:s]
                    rr.append([arc_id(r + [r[0]])])
                    continue
                r = r[js[0]:] + r[: js[0]]
                js = [i - js[0] for i in js] + [len(r)]
                r = r + [r[0]]
                rr.append([arc_id(r[js[k]: js[k + 1] + 1]) for k in range(len(js) - 1)])
            out.append(rr)
        geo[key] = out

    x0 = min(p[0] for a in arcs for p in a); x1 = max(p[0] for a in arcs for p in a)
    y0 = min(p[1] for a in arcs for p in a); y1 = max(p[1] for a in arcs for p in a)
    here = os.path.dirname(os.path.abspath(__file__))
    def span(a):
        xs, ys = [p[0] for p in a], [p[1] for p in a]
        return max(max(xs) - min(xs), max(ys) - min(ys))

    for lvl, (tol, small, Q) in LEVELS.items():
        sx, sy = (x1 - x0) / (Q - 1), (y1 - y0) / (Q - 1)
        # leave out islets (rings that are a single arc) below the size limit, but never a place's biggest ring
        gl = {}
        for k, polys in geo.items():
            big = max(range(len(polys)), key=lambda i: span(arcs[polys[i][0][0] if polys[i][0][0] >= 0 else ~polys[i][0][0]]) if len(polys[i][0]) == 1 else 1e9)
            gl[k] = [p for i, p in enumerate(polys)
                     if i == big or len(p[0]) > 1 or span(arcs[p[0][0] if p[0][0] >= 0 else ~p[0][0]]) >= small]
        used = sorted({a if a >= 0 else ~a for ps in gl.values() for p in ps for r in p for a in r})
        remap = {a: i for i, a in enumerate(used)}
        qa = []
        for a in (arcs[i] for i in used):
            s = simplify(a, tol)
            q = [(round((x - x0) / sx), round((y - y0) / sy)) for x, y in s]
            d = [q[0]] + [q[i] for i in range(1, len(q)) if q[i] != q[i - 1]]
            if len(d) < 2:
                d = [q[0], q[-1]]
            enc = [list(d[0])] + [[d[i][0] - d[i - 1][0], d[i][1] - d[i - 1][1]] for i in range(1, len(d))]
            qa.append(enc)
        rm = lambda a: remap[a] if a >= 0 else ~remap[~a]
        gs = [{"type": "MultiPolygon", "id": k, "properties": {"name": names[k]},
               "arcs": [[[rm(a) for a in r] for r in p] for p in gl[k]]} for k in sorted(gl)]
        topo = {"type": "Topology", "transform": {"scale": [sx, sy], "translate": [x0, y0]},
                "objects": {"world": {"type": "GeometryCollection", "geometries": gs}}, "arcs": qa}
        dst = os.path.join(here, "..", "public", "geo", "world-%s.json" % lvl)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w") as fh:
            json.dump(topo, fh, separators=(",", ":"), ensure_ascii=False)
        print(lvl, len(gs), "places,", sum(len(a) for a in qa), "points,", os.path.getsize(dst) // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "ne_10m_admin_0_map_units.geojson")
