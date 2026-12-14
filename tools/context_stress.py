#!/usr/bin/env python3
"""Stress test of the CONTEXT figures: reported incidents (crime), rents, and listing counts. Audit only.

    python3 tools/context_stress.py                         # all three cities, fetches what is not cached yet
    python3 tools/context_stress.py --city chicago --sims 200
    python3 tools/context_stress.py --offline               # cached API answers only (no network)

Reads store/ through the engine's own loader (lookup writes are blocked), the built preview data in
web/public/data/<city>/. Extra
crime history (three earlier 12-month windows, monthly totals per offence, reporting lags) and Chicago's community-area
outlines are fetched from the same public APIs the engine uses, with the engine's HTTP client, and cached under
--out/cache. Writes only to --out (default /home/node/.devstate/realist-training/analysis/context):
context_stress.json (every number) and context_stress.txt (the readable report). Nothing is written to the repository.
Standard library only. The report holds area names and counts, never addresses, links or descriptions.

A. Incidents: denominators (2020 Census residents, nearest-centre catchments, visitor-heavy areas, rates per km2,
   Chicago residents outside the city), catchments against official outlines (Philadelphia, Chicago), boundary
   sensitivity (each ~500 m cell split in four), counting (offence lists, records with no location, reclassification
   across five years, NYC reporting lag and dataset overlap), noise (counts behind each rate, likely ranges, grades and
   1-year changes under chance, year-to-year grade churn, regression to the mean, one year against multi-year
   averages), association with prices (out-of-sample, by city), the tier's incident weight and the card line, wording.
B. Rents: sources, coverage, staleness, asking vs paid vs HUD, areas whose rent is mostly other areas' ZIPs, bedroom mix.
C. Listing counts: Zillow ZIP figures apportioned to areas (coverage, co-ops, month-to-month noise, price-cut share
   noise, overlap with sales in the tier) and the harvested live feed (coverage, duplicates, staleness, gaps).
"""
import argparse
import datetime as dt
import glob
import gzip
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import analytics as A  # noqa: E402
from engine import stats as S      # noqa: E402
from engine import context as C    # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/context"
DATA = ROOT / "web" / "public" / "data"
CITIES = ("philadelphia", "nyc", "chicago")
CHICAGO_AREAS = "https://data.cityofchicago.org/resource/igwz-8jzy.geojson"
YEARS = 5                 # 12-month windows Y0 (the published one) .. Y4
KINDS = ("violent", "property")
VIOLENT_X = 3             # Find areas and listing cards weigh violent incidents three times
CARD_RATIO = 0.2          # listing_cards.INCIDENT_ITEM_RATIO
FAR = re.compile(r"\b(safe|safer|safest|unsafe|dangerous|danger|crime-ridden|sketchy|"
                 r"good (area|neighbou?rhood|part)|bad (area|neighbou?rhood|part)|desirable|undesirable|"
                 r"high-crime|low-crime|crime-free)\b", re.I)


# ---- small statistics (standard library only) ---------------------------------------------------------------------

def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def median(v):
    v = sorted(x for x in v if x is not None)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def quant(v, q):
    v = sorted(x for x in v if x is not None)
    return A.quantile(v, q) if v else None


def r1(x, d=1):
    return None if x is None else round(x, d)


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    out = [0.0] * len(v)
    i = 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def pearson(x, y, w=None):
    pts = [(a, b, 1.0 if w is None else w[i]) for i, (a, b) in enumerate(zip(x, y)) if a is not None and b is not None]
    if len(pts) < 3:
        return None
    sw = sum(c for _, _, c in pts)
    mx = sum(a * c for a, _, c in pts) / sw
    my = sum(b * c for _, b, c in pts) / sw
    sxy = sum(c * (a - mx) * (b - my) for a, b, c in pts)
    sxx = sum(c * (a - mx) ** 2 for a, _, c in pts)
    syy = sum(c * (b - my) ** 2 for _, b, c in pts)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def spearman(x, y):
    pts = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pts) < 3:
        return None
    return pearson(ranks([a for a, _ in pts]), ranks([b for _, b in pts]))


def norm_ppf(p):
    """Inverse standard normal (Acklam's rational approximation, |error| < 1.2e-9)."""
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    if p < 0.02425:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > 1 - 0.02425:
        return -norm_ppf(1 - p)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def chi2_ppf(p, df):
    """Wilson-Hilferty approximation to a chi-square quantile (good to a few % from df = 2)."""
    if df <= 0:
        return 0.0
    z = norm_ppf(p)
    k = 2 / (9 * df)
    return max(0.0, df * (1 - k + z * math.sqrt(k)) ** 3)


def poisson_range(k, conf=0.9):
    """Likely range of a Poisson mean given an observed count k (the chi-square form of Garwood's interval)."""
    a = (1 - conf) / 2
    lo = 0.0 if k == 0 else chi2_ppf(a, 2 * k) / 2
    return lo, chi2_ppf(1 - a, 2 * k + 2) / 2


def poisson(rnd, lam):
    if lam <= 0:
        return 0
    if lam > 50:
        return max(0, int(round(rnd.gauss(lam, math.sqrt(lam)))))
    lim, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= lim:
            return k
        k += 1


def solve(m, v):
    """Gaussian elimination with partial pivoting; m is a list of rows (copied)."""
    n = len(v)
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(a[r][i]))
        if abs(a[p][i]) < 1e-12:
            return None
        a[i], a[p] = a[p], a[i]
        for r in range(i + 1, n):
            f = a[r][i] / a[i][i]
            if f:
                for c in range(i, n + 1):
                    a[r][c] -= f * a[i][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (a[i][n] - sum(a[i][c] * x[c] for c in range(i + 1, n))) / a[i][i]
    return x


def wls(X, y, w=None, ridge=1e-6):
    """Weighted least squares; X rows already include an intercept column. Returns coefficients or None."""
    p = len(X[0])
    w = w or [1.0] * len(y)
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for row, t, c in zip(X, y, w):
        for i in range(p):
            xty[i] += c * row[i] * t
            ri = c * row[i]
            for j in range(i, p):
                xtx[i][j] += ri * row[j]
    for i in range(p):
        for j in range(i):
            xtx[i][j] = xtx[j][i]
        if i:
            xtx[i][i] += ridge
    return solve(xtx, xty)


# ---- the site's grading (grades.ts ported as at the 2026-11-26 run) -------------------------------------------------

def js_round(x):
    return math.floor(x + 0.5)


def percentiles(values):
    """{key: value (higher is better)} -> {key: percentile}, grades.ts percentiles()."""
    vals = sorted(((k, v) for k, v in values.items() if v is not None and math.isfinite(v)), key=lambda x: x[1])
    n, out, i = len(vals), {}, 0
    while i < n:
        j = i
        while j + 1 < n and vals[j + 1][1] == vals[i][1]:
            j += 1
        p = js_round(((i + 1 + j + 1) / 2 - 0.5) / n * 1000) / 10
        for k in range(i, j + 1):
            out[vals[k][0]] = p
        i = j + 1
    return out


def grade_of(p):
    return None if p is None else "A" if p >= 80 else "B" if p >= 60 else "C" if p >= 40 else "D" if p >= 20 else "E"


def grades_fewer(rates):
    """Grades for incident rates (fewer is higher)."""
    return {k: grade_of(p) for k, p in percentiles({k: (-v if v is not None else None) for k, v in rates.items()}).items()}


# The earlier five groups the published tier figures were measured on (web/src/lib/methodsFacts.ts CONTEXT
# tierMovedWithoutIncidents): S the top 10%, A the next 20%, B 30%, C 25%, D the last 15%. The site has since replaced
# them with fifths (grades.ts fifthOf, 2026-12-14); they are kept here as this tool's own constants, no longer read from
# or matched to grades.ts, so the published figures stay reproducible.
EARLIER_TIER_ENDS = (0.1, 0.3, 0.6, 0.85)


def tier_of(rank, n):
    ends = [js_round(n * q) for q in EARLIER_TIER_ENDS]
    ends[0] = max(ends[0], min(1, n))
    for i in range(1, 4):
        ends[i] = max(ends[i], ends[i - 1])
    for t, e in enumerate(ends):
        if rank < e:
            return "SABCD"[t]
    return "D"


def area_tiers(areas, parts=("change5y", "activity", "yield", "violentRate", "propertyRate")):
    """grades.ts areaStandings() as at the 2026-11-26 run (since removed from the site): tiers in the earlier five
    groups from the even-weight geometric mean of the parts' percentiles."""
    def gy(a):
        return None if (a.get("under50kShare") or 0) > 20 else a.get("yield")
    getters = {"change5y": lambda a: a.get("change5y"), "yield": gy,
               "violentRate": lambda a: -a["violentRate"] if a.get("violentRate") is not None else None,
               "propertyRate": lambda a: -a["propertyRate"] if a.get("propertyRate") is not None else None,
               "index": lambda a: -(VIOLENT_X * a["violentRate"] + a["propertyRate"]) if a.get("violentRate") is not None and a.get("propertyRate") is not None else None}
    keyed = {a["key"]: a for a in areas}
    pct = {}
    for p in parts:
        if p == "activity":
            sold = percentiles({k: a.get("sales12") for k, a in keyed.items()})
            ls = [percentiles({k: (a.get("listings") or {}).get(f) for k, a in keyed.items()}) for f in ("active", "newListings")]
            raw = {}
            for k in keyed:
                if k not in sold:
                    continue
                extra = [m[k] for m in ls if k in m]
                raw[k] = 0.75 * sold[k] + 0.25 * sum(extra) / len(extra) if extra else sold[k]
            pct[p] = percentiles(raw)
        elif p == "sales_only":
            pct[p] = percentiles({k: a.get("sales12") for k, a in keyed.items()})
        else:
            pct[p] = percentiles({k: getters[p](a) for k, a in keyed.items()})
    blends = {}
    for k in keyed:
        ps = [pct[p][k] for p in parts if k in pct[p]]
        if len(ps) * 2 < len(parts):
            continue
        blends[k] = math.exp(sum(math.log(max(x, 0.1)) for x in ps) / len(ps))
    order = sorted(blends, key=lambda k: -blends[k])
    return {k: tier_of(i, len(order)) for i, k in enumerate(order)}


# ---- data ----------------------------------------------------------------------------------------------------------

class ReadOnlyStore:
    def __init__(self, root):
        from engine.store import Store
        self._s = Store(str(root))

    def __getattr__(self, name):
        return getattr(self._s, name)

    def write_lookup(self, *a, **k):      # never touch the store
        return None


def jload(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def published(city):
    areas = jload(DATA / city / "areas.json", {})
    index = jload(DATA / "index.json", {})
    ctx = next((c.get("context") for c in index.get("cities", []) if c.get("id") == city), {}) or {}
    return areas, ctx


def through_month(rows):
    rows.sort(key=lambda r: r["date"])
    months = A.month_range(rows[0]["month"], rows[-1]["date"][:7])
    idx = {m: i for i, m in enumerate(months)}
    counts = [0] * len(months)
    for r in rows:
        counts[idx[r["month"]]] += 1
    return months[A.last_complete_month(months, counts)]


def build_geo(rows, through):
    """Each listed area's centre, reach and ZIP mix exactly as analytics.build_city computes them."""
    cur12 = (A.shift(through, -11), through)
    by = defaultdict(list)
    for r in rows:
        if r["key"]:
            by[r["key"]].append(r)
    geo = {}
    for key, group in by.items():
        last12 = [r for r in group if cur12[0] <= r["month"] <= cur12[1]]
        if len(last12) < A.AREA_MIN_SALES:
            continue
        located = [r for r in group if r["lat"] is not None and r["month"] >= A.shift(through, -35)]
        centre = (A.median([r["lat"] for r in located]), A.median([r["lon"] for r in located])) if located else None
        spread = sorted(A.km(centre, (r["lat"], r["lon"])) for r in located) if located else []
        geo[key] = {"centre": centre, "radius": max(0.6, A.quantile(spread, 0.9) or 0),
                    "zips": Counter(r["zip"] for r in last12 if r["zip"]), "sales12": len(last12)}
    return geo


def make_nearest(geo):
    centres = [(k, g) for k, g in geo.items() if g["centre"]]

    def nearest(point):
        best, best_d = None, 1e9
        for key, g in centres:
            d = A.km(point, g["centre"])
            if d < best_d:
                best, best_d = key, d
        return best if best and best_d <= max(1.0, 1.6 * geo[best]["radius"]) else None
    return nearest


def cell_key(lat, lon):
    return f"{round(lat * C.CELL) / C.CELL:.3f},{round(lon * C.CELL) / C.CELL:.3f}"


# ---- polygons ------------------------------------------------------------------------------------------------------

def _rings(geom):
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPolygon":
        return geom["coordinates"]
    return []


def point_in_poly(lon, lat, poly):
    """poly: [outer ring, hole, ...] of [lon, lat] points (ray casting; holes subtract)."""
    def inside(ring):
        c, n = False, len(ring)
        j = n - 1
        for i in range(n):
            xi, yi = ring[i][0], ring[i][1]
            xj, yj = ring[j][0], ring[j][1]
            if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-15) + xi:
                c = not c
            j = i
        return c
    return inside(poly[0]) and not any(inside(h) for h in poly[1:])


class Polygons:
    def __init__(self, features, name_of):
        self.items = []
        for f in features:
            polys = _rings(f.get("geometry") or {})
            if not polys:
                continue
            xs = [p[0] for poly in polys for p in poly[0]]
            ys = [p[1] for poly in polys for p in poly[0]]
            self.items.append((name_of(f["properties"]), polys, (min(xs), min(ys), max(xs), max(ys))))

    def find(self, lat, lon):
        for name, polys, (x0, y0, x1, y1) in self.items:
            if x0 <= lon <= x1 and y0 <= lat <= y1 and any(point_in_poly(lon, lat, p) for p in polys):
                return name
        return None


def load_polygons(city, store_dir, fetcher):
    if city == "philadelphia":
        path = Path(store_dir) / "_lookups" / "philadelphia_boundaries.geojson"
        d = jload(path)
        return Polygons(d["features"], lambda p: p.get("MAPNAME")) if d else None
    if city == "chicago":
        d = fetcher.cached("chicago_community_areas", lambda: fetcher.client.get_json(CHICAGO_AREAS, {}))
        return Polygons(d["features"], lambda p: (p.get("community") or "").title()) if d else None
    return None


def polygon_key(city, name, keys):
    """Map a polygon name to an area key (case-insensitive on the part before '|')."""
    low = {k.split("|")[0].lower(): k for k in keys}
    return low.get((name or "").lower())


# ---- fetching extra crime history (cached) ------------------------------------------------------------------------

class Fetcher:
    def __init__(self, cache_dir, offline, log):
        from engine.http import Client
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self.log = log
        self.client = Client(min_interval=0.6, log=lambda *a: None)

    def cached(self, name, fn):
        path = self.dir / f"{name}.json.gz"
        if path.exists():
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        if self.offline:
            return None
        t = time.time()
        try:
            val = fn()
        except Exception as e:      # an extra; the rest of the report still runs
            self.log(f"    fetch {name} failed: {type(e).__name__}: {str(e)[:160]}")
            return None
        with gzip.open(str(path) + ".tmp", "wt", encoding="utf-8") as f:
            json.dump(val, f)
        os.replace(str(path) + ".tmp", path)
        self.log(f"    fetched {name} ({time.time() - t:.0f}s)")
        return val


def window(through, k):
    """The k-th 12-month window back from the published one, as [start, end) ISO dates."""
    end = A.shift(through, -12 * k)
    start = A.shift(end, -11)
    nxt = A.shift(end, 1)
    return f"{start}-01", f"{nxt}-01"


def fetch_cells(fetcher, city, through, k):
    """{cell: {"violent": n, "property": n}} for window k, counted by the source's own server (engine query)."""
    spec = C.CRIME[city]
    s, e = window(through, k)

    def go():
        out = {}
        for row in C._crime_cells(fetcher.client, spec, s, e):
            la, lo, n = C.to_float(row.get("la")), C.to_float(row.get("lo")), C.to_int(row.get("n")) or 0
            if la is None or lo is None or not (24 < la < 50 and -125 < lo < -66):
                continue
            kind = "violent" if row.get("o") in spec["violent"] else "property"
            cell = out.setdefault(C.cell_key(la, lo, C.cell_of(spec)), {"violent": 0, "property": 0, "change": 0})
            cell[kind] += n
            # what the 1-year change counts: all of it, less any kind the city's change leaves out (change_without)
            cell["change"] += 0 if C.property_kind(spec, row) in spec.get("change_without", ()) else n
        return out
    # a city whose change leaves kinds out keeps its own cache entries (older entries hold no "change" count)
    return fetcher.cached(f"{city}_cells_{s}_{e}" + ("_change" if spec.get("change_without") else ""), go)


def _socrata(fetcher, spec, dataset, q):
    rows = fetcher.client.get_json(f"{spec['base']}/resource/{dataset}.json", {"$query": q})
    if not isinstance(rows, list):
        raise C.FetchError(str(rows)[:200])
    return rows


def fetch_monthly(fetcher, city, through):
    """Citywide incident counts per month and offence (all offences, to see what is left out) over YEARS windows,
    with the number lacking a location."""
    spec = C.CRIME[city]
    s, _ = window(through, YEARS - 1)
    _, e = window(through, 0)

    def go():
        out = []
        if spec["kind"] == "carto":
            q = (f"select substr({spec['date']}::text, 1, 7) m, {spec['offence']} o, count(*) n, "
                 f"count(*) - count({spec['lat']}) nl from {spec['table']} where {spec['date']} >= '{s}' and {spec['date']} < '{e}' group by 1, 2")
            for r in fetcher.client.get_json(spec["url"], {"q": q})["rows"]:
                out.append([r["m"], r["o"], int(r["n"]), int(r["nl"])])
            return out
        for ds in spec["datasets"]:
            base = f"where {spec['date']} >= '{s}' and {spec['date']} < '{e}'"
            a = _socrata(fetcher, spec, ds, f"select date_trunc_ym({spec['date']}) as m, {spec['offence']} as o, count(*) as n {base} group by m, o limit 50000")
            b = _socrata(fetcher, spec, ds, f"select date_trunc_ym({spec['date']}) as m, {spec['offence']} as o, count(*) as n {base} and {spec['lat']} is null group by m, o limit 50000")
            nl = {(r.get("m"), r.get("o")): int(r["n"]) for r in b}
            for r in a:
                out.append([(r.get("m") or "")[:7], r.get("o"), int(r["n"]), nl.get((r.get("m"), r.get("o")), 0)])
        return out
    return fetcher.cached(f"{city}_monthly_{s}_{e}", go)


def fetch_nyc_lag(fetcher):
    """NYC: complaints of the counted offences by month of occurrence and month reported, for occurrences in 2024
    (reports through 2025 are all in the historic file, so every lag up to 12+ months is visible)."""
    spec = C.CRIME["nyc"]
    offs = C._quoted(spec["violent"] + spec["property"])

    def go():
        return _socrata(fetcher, spec, "qgea-i56i",
                        f"select date_trunc_ym(cmplnt_fr_dt) as m, date_trunc_ym(rpt_dt) as r, ofns_desc as o, count(*) as n "
                        f"where cmplnt_fr_dt >= '2024-01-01' and cmplnt_fr_dt < '2025-01-01' and ofns_desc in ({offs}) group by m, r, o limit 50000")
    return fetcher.cached("nyc_lag_2024", go)


def fetch_nyc_years(fetcher):
    spec = C.CRIME["nyc"]

    def go():
        return {ds: _socrata(fetcher, spec, ds, "select date_trunc_y(rpt_dt) as y, count(*) as n, min(rpt_dt) as a, max(rpt_dt) as b group by y order by y")
                for ds in spec["datasets"]}
    return fetcher.cached("nyc_report_years", go)


# ---- A. incidents --------------------------------------------------------------------------------------------------

def tally(nearest, groups, cells_by_year, keys):
    """Residents and incidents per catchment; cells_by_year: [{cell: {"violent", "property"}}] for Y0..Yk."""
    t = {k: {"pop": 0, "years": [{"violent": 0, "property": 0} for _ in cells_by_year]} for k in keys}
    lost = {"pop": 0, "inc": 0}
    for g in groups.values():
        k = nearest((float(g["lat"]), float(g["lon"])))
        if k in t:
            t[k]["pop"] += int(g["pop"])
        else:
            lost["pop"] += int(g["pop"])
    for y, cells in enumerate(cells_by_year):
        for cell, c in cells.items():
            la, lo = cell.split(",")
            k = nearest((float(la), float(lo)))
            if k in t:
                for kind in KINDS:
                    t[k]["years"][y][kind] += c[kind]
            elif y == 0:
                lost["inc"] += c["violent"] + c["property"]
    return t, lost


def rates_from(t, year=0, kind="violent", min_pop=A.MIN_RESIDENTS, shrink=True):
    keys = [k for k, v in t.items() if v["pop"] >= min_pop]
    counts = [t[k]["years"][year][kind] for k in keys]
    pops = [t[k]["pop"] for k in keys]
    if shrink:
        est, _, _, _ = S.eb_rates(counts, pops)
    else:
        est = [c / p for c, p in zip(counts, pops)]
    return {k: e * 1000 for k, e in zip(keys, est)}


def grade_changes(a, b):
    ga, gb = grades_fewer(a), grades_fewer(b)
    both = [k for k in ga if k in gb]
    if not both:
        return {"n": 0}
    steps = [abs(ord(ga[k]) - ord(gb[k])) for k in both]
    return {"n": len(both), "same": round(sum(s == 0 for s in steps) / len(both) * 100, 1),
            "twoPlus": sum(s >= 2 for s in steps), "spearman": r1(spearman([a[k] for k in both], [b[k] for k in both]), 3)}


def catchment_km2(nearest, groups, keys, step=0.005):
    """Rough land+water area of each catchment: a lattice over the block groups' extent, each point assigned."""
    lats = [float(g["lat"]) for g in groups.values()]
    lons = [float(g["lon"]) for g in groups.values()]
    out = Counter()
    lat = min(lats)
    while lat <= max(lats):
        cell = (step * 111.2) * (step * 111.2 * math.cos(math.radians(lat)))
        lon = min(lons)
        while lon <= max(lons):
            k = nearest((lat, lon))
            if k in keys:
                out[k] += cell
            lon += step
        lat += step
    return out


def counting(monthly, city, through):
    """Offences counted and left out, records with no location, five-year totals per counted offence."""
    if not monthly:
        return None
    spec = C.CRIME[city]
    counted = set(spec["violent"]) | set(spec["property"])
    wins = [window(through, k) for k in range(YEARS)]

    def which(m):
        for k, (s, e) in enumerate(wins):
            if s[:7] <= m < e[:7]:
                return k
        return None
    by_off = defaultdict(lambda: [0] * YEARS)
    noloc = defaultdict(lambda: [0, 0])
    months = defaultdict(lambda: defaultdict(int))
    for m, o, n, nl in monthly:
        k = which(m)
        if k is None:
            continue
        by_off[o][k] += n
        if k == 0:
            noloc[o][0] += n
            noloc[o][1] += nl
        if o in counted:
            months[m]["violent" if o in spec["violent"] else "property"] += n
    excluded = sorted(((o, v[0]) for o, v in by_off.items() if o not in counted), key=lambda x: -x[1])[:12]
    counted_rows = []
    for o in spec["violent"] + spec["property"]:
        v = by_off.get(o, [0] * YEARS)
        nt, nl = noloc.get(o, [0, 0])
        counted_rows.append({"offence": o, "kind": "violent" if o in spec["violent"] else "property",
                             "byYear": v, "noLocationPct": r1(nl / nt * 100) if nt else None})
    tot = {kind: [sum(r["byYear"][k] for r in counted_rows if r["kind"] == kind) for k in range(YEARS)] for kind in KINDS}
    # a category whose share of its kind moves by more than a third between adjacent years: possible reclassification
    jumps = []
    for r in counted_rows:
        for k in range(YEARS - 1):
            a, b = r["byYear"][k + 1], r["byYear"][k]
            ta, tb = tot[r["kind"]][k + 1], tot[r["kind"]][k]
            if a >= 50 and ta and tb and abs((b / tb) / (a / ta) - 1) > 0.33:
                jumps.append({"offence": r["offence"], "from": a, "to": b, "windows": f"Y{k + 1}->Y{k}"})
    last = sorted(months)[-3:] if months else []
    year_before = [A.shift(m, -12) for m in last]
    recent = {m: dict(months[m]) for m in last}
    recent_prev = {m: dict(months.get(m, {})) for m in year_before}
    no_loc_counted = sum(noloc[o][1] for o in counted)
    all_counted = sum(noloc[o][0] for o in counted)
    return {"counted": counted_rows, "excludedLargest": excluded, "totals": tot, "possibleReclass": jumps,
            "noLocationShareCounted": r1(no_loc_counted / all_counted * 100, 2) if all_counted else None,
            "lastMonths": recent, "sameMonthsYearBefore": recent_prev}


def nyc_lag(lag_rows, through):
    """Share of a month's eventual complaints already reported by the end of the same month, +1, +2 ... months,
    and the resulting shortfall of the published 12-month window ending at `through` against a complete year."""
    if not lag_rows:
        return None
    by_lag = Counter()
    total = 0
    for r in lag_rows:
        if not r.get("m") or not r.get("r"):
            continue
        m, rp = r["m"][:7], r["r"][:7]
        lag = (int(rp[:4]) * 12 + int(rp[5:7])) - (int(m[:4]) * 12 + int(m[5:7]))
        n = int(r["n"])
        total += n
        by_lag[max(lag, 0)] += n
    cum, acc = [], 0
    for lag in range(0, 13):
        acc += by_lag.get(lag, 0)
        cum.append(acc / total)
    # window months: through-11 .. through; a month j months before `through` has had j months to arrive
    seen = sum(cum[min(j, 12)] for j in range(12)) / 12
    return {"reportedSameMonth": r1(cum[0] * 100), "within1": r1(cum[1] * 100), "within3": r1(cum[3] * 100),
            "within12": r1(cum[12] * 100), "windowShortfallPct": r1((1 - seen) * 100, 2),
            "comparedYearShortfallPct": r1((1 - cum[12]) * 100, 2)}


def yoy_noise(t, years):
    """Dispersion of area 1-year changes against pure chance, from earlier year pairs; the published test re-judged."""
    phis, pairs = [], []
    for y in range(1, years - 1):         # (Y_{y+1} -> Y_y) pairs not involving the published change
        cur = {k: sum(v["years"][y].values()) for k, v in t.items() if v["pop"] >= A.MIN_RESIDENTS}
        prev = {k: sum(v["years"][y + 1].values()) for k, v in t.items() if v["pop"] >= A.MIN_RESIDENTS}
        ks = [k for k in cur if cur[k] >= 10 and prev[k] >= 10]
        if len(ks) < 10:
            continue
        city = math.log(sum(cur[k] for k in ks) / sum(prev[k] for k in ks))
        z2 = [((math.log(cur[k] / prev[k]) - city) ** 2) / (1 / cur[k] + 1 / prev[k]) for k in ks]
        phis.append(mean(z2))
    phi = median(phis) if phis else None
    # published change Y1 -> Y0
    keys = [k for k, v in t.items() if v["pop"] >= A.MIN_RESIDENTS]
    pub, beyond, beyond_city = 0, 0, 0
    for k in keys:
        c, p = sum(t[k]["years"][0].values()), sum(t[k]["years"][1].values())
        trend, _ = S.count_trend(c, p)
        if trend == "flat" or not c or not p:
            continue
        pub += 1
        if phi:
            z = abs(math.log(c / p)) / math.sqrt(phi * (1 / c + 1 / p))
            beyond += z > 1.96
    # consecutive changes (city-adjusted): negative correlation = what went up tends to come back
    chg = []
    for y in range(0, years - 1):
        d = {}
        ks = [k for k in keys if sum(t[k]["years"][y].values()) >= 10 and sum(t[k]["years"][y + 1].values()) >= 10]
        if not ks:
            chg.append({})
            continue
        city = math.log(sum(sum(t[k]["years"][y].values()) for k in ks) / sum(sum(t[k]["years"][y + 1].values()) for k in ks))
        for k in ks:
            d[k] = math.log(sum(t[k]["years"][y].values()) / sum(t[k]["years"][y + 1].values())) - city
        chg.append(d)
    rtm = []
    for y in range(1, years - 1):
        a, b = chg[y], chg[y - 1]        # earlier change, then the next one
        ks = [k for k in a if k in b]
        if len(ks) < 10:
            continue
        top = sorted(ks, key=lambda k: -a[k])[:max(1, len(ks) // 5)]
        rtm.append({"first": f"Y{y + 1}->Y{y}", "corr": r1(pearson([a[k] for k in ks], [b[k] for k in ks]), 2),
                    "topFifthFirstPct": r1((math.exp(median([a[k] for k in top])) - 1) * 100),
                    "topFifthNextPct": r1((math.exp(median([b[k] for k in top])) - 1) * 100)})
    return {"phi": r1(phi, 2), "phiByPair": [r1(x, 2) for x in phis], "publishedUpDown": pub, "beyondUsualWobble": beyond,
            "rated": len(keys), "regressionToMean": rtm}


def multi_year(t, years):
    """Does last year alone, or an average of several, better predict the next year's rate (and grade)?"""
    keys = [k for k, v in t.items() if v["pop"] >= A.MIN_RESIDENTS]
    out = {}
    for kind in KINDS:
        res = {}
        for target in range(0, years - 3):
            truth = {k: t[k]["years"][target][kind] / t[k]["pop"] * 1000 for k in keys}
            for span in (1, 2, 3):
                pred = {k: sum(t[k]["years"][target + 1 + j][kind] for j in range(span)) / span / t[k]["pop"] * 1000 for k in keys}
                ok = [k for k in keys if truth[k] > 0 and pred[k] > 0]
                err = median([abs(math.log(pred[k] / truth[k])) for k in ok])
                g = grade_changes(truth, pred)
                res.setdefault(span, []).append({"target": f"Y{target}", "medianErrPct": r1((math.exp(err) - 1) * 100) if err is not None else None,
                                                 "sameGrade": g.get("same")})
        out[kind] = {f"{span} yr": v for span, v in res.items()}
    return out


def grade_noise(t, sims, rnd, kind):
    """Share of areas keeping their published grade when each count is redrawn by chance alone (same expected
    count), and areas whose likely range spans more than one grade."""
    keys = [k for k, v in t.items() if v["pop"] >= A.MIN_RESIDENTS]
    counts = [t[k]["years"][0][kind] for k in keys]
    pops = [t[k]["pop"] for k in keys]
    est, _, _, _ = S.eb_rates(counts, pops)
    base = grades_fewer({k: e for k, e in zip(keys, est)})
    keep = Counter()
    for _ in range(sims):
        sim = [poisson(rnd, c) for c in counts]
        e2, _, _, _ = S.eb_rates(sim, pops)
        g = grades_fewer({k: e for k, e in zip(keys, e2)})
        for k in keys:
            keep[k] += g[k] == base[k]
    share = [keep[k] / sims for k in keys]
    # cut points between grades as rates, then likely ranges
    rates = sorted(e * 1000 for e in est)
    cuts = [A.quantile(rates, q) for q in (0.2, 0.4, 0.6, 0.8)]
    span = 0
    for c, p in zip(counts, pops):
        lo, hi = poisson_range(c)
        a = sum(lo / p * 1000 > x for x in cuts)
        b = sum(hi / p * 1000 > x for x in cuts)
        span += a != b
    return {"meanKeepPct": r1(mean(share) * 100), "under80Pct": sum(s < 0.8 for s in share), "areas": len(keys),
            "rangeSpansGrades": span, "medianCount": median(counts), "under50Count": sum(c < 50 for c in counts),
            "under20Count": sum(c < 20 for c in counts)}


def polygon_compare(city, polys, groups, cells, nearest, keys, t_pub):
    """Rates with catchments = official outlines, against the nearest-centre catchments."""
    if not polys:
        return None
    pt = {k: {"pop": 0, "violent": 0, "property": 0} for k in keys}
    moved_pop, total_pop, outside_pop = 0, 0, Counter()
    for g in groups.values():
        lat, lon, pop = float(g["lat"]), float(g["lon"]), int(g["pop"])
        name = polys.find(lat, lon)
        pk = polygon_key(city, name, keys) if name else None
        nk = nearest((lat, lon))
        if nk is not None:
            total_pop += pop
            if pk != nk:
                moved_pop += pop
            if name is None:
                outside_pop[nk] += pop
        if pk:
            pt[pk]["pop"] += pop
    for cell, c in cells.items():
        la, lo = map(float, cell.split(","))
        name = polys.find(la, lo)
        pk = polygon_key(city, name, keys) if name else None
        if pk:
            for kind in KINDS:
                pt[pk][kind] += c[kind]
    out = {"residentsInOtherOutlinePct": r1(moved_pop / total_pop * 100) if total_pop else None}
    for kind in KINDS:
        a = {k: t_pub[k]["years"][0][kind] / t_pub[k]["pop"] * 1000 for k in keys if t_pub[k]["pop"] >= A.MIN_RESIDENTS}
        b = {k: pt[k][kind] / pt[k]["pop"] * 1000 for k in keys if pt[k]["pop"] >= A.MIN_RESIDENTS}
        g = grade_changes(a, b)
        diffs = sorted(((k, a[k], b[k]) for k in a if k in b), key=lambda x: -abs(math.log((x[2] + 0.1) / (x[1] + 0.1))))[:8]
        out[kind] = {**g, "largest": [{"area": k.split("|")[0], "catchment": r1(x), "outline": r1(y)} for k, x, y in diffs]}
    if city == "chicago":
        shares = []
        for k in keys:
            if t_pub[k]["pop"]:
                shares.append((k, outside_pop[k] / t_pub[k]["pop"]))
        out["residentsOutsideCity"] = sum(outside_pop.values())
        out["areasOver10PctOutside"] = [{"area": k.split("|")[0], "outsidePct": r1(s * 100)} for k, s in sorted(shares, key=lambda x: -x[1]) if s > 0.1]
    return out


def boundary_split(cells, nearest, keys, t):
    """Each ~500 m cell's count split in four quarters placed at the cell's quarter points, then re-assigned."""
    q = 0.25 / C.CELL
    pt = {k: {"violent": 0.0, "property": 0.0} for k in keys}
    for cell, c in cells.items():
        la, lo = map(float, cell.split(","))
        for dy in (-q, q):
            for dx in (-q, q):
                k = nearest((la + dy, lo + dx))
                if k in pt:
                    for kind in KINDS:
                        pt[k][kind] += c[kind] / 4
    out = {}
    for kind in KINDS:
        a = {k: t[k]["years"][0][kind] / t[k]["pop"] * 1000 for k in keys if t[k]["pop"] >= A.MIN_RESIDENTS}
        b = {k: pt[k][kind] / t[k]["pop"] * 1000 for k in keys if t[k]["pop"] >= A.MIN_RESIDENTS}
        moved = sorted(((k, a[k], b[k]) for k in a), key=lambda x: -abs(x[2] / x[1] - 1) if x[1] else 0)[:5]
        out[kind] = {**grade_changes(a, b), "largest": [{"area": k.split("|")[0], "now": r1(x), "split": r1(y)} for k, x, y in moved]}
    return out


def price_association(city, pub_areas, rnd, folds=5, reps=40):
    """Area-level association of incident rates with price: Philadelphia uses the price model's neighbourhood
    premium (home features already held fixed); the others the area's median price per sq ft or median price."""
    target, basis = {}, None
    if city == "philadelphia":
        m = jload(DATA / city / "model.json", {})
        for n in m.get("neighbourhoods") or []:
            if n.get("premium") is not None:
                target[n["key"]] = math.log(1 + n["premium"] / 100)
        basis = "model neighbourhood premium (home features held fixed)"
    if not target:
        for a in pub_areas:
            v = a.get("ppsf12") or a.get("median12")
            if v:
                target[a["key"]] = math.log(v)
        basis = "area median price per sq ft (else median price); home features NOT held fixed"
    out = {"basis": basis}
    for kind in ("violentRate", "propertyRate"):
        pts = [(math.log(a[kind]), target[a["key"]]) for a in pub_areas if a.get(kind) and a["key"] in target]
        if len(pts) < 20:
            continue
        x, y = [p[0] for p in pts], [p[1] for p in pts]
        b = wls([[1, xi] for xi in x], y)
        r2s = []
        idx = list(range(len(pts)))
        for _ in range(reps):
            rnd.shuffle(idx)
            sse = sst = 0.0
            for f in range(folds):
                test = set(idx[f::folds])
                tr = [i for i in idx if i not in test]
                bb = wls([[1, x[i]] for i in tr], [y[i] for i in tr])
                my = mean([y[i] for i in tr])
                for i in test:
                    sse += (y[i] - bb[0] - bb[1] * x[i]) ** 2
                    sst += (y[i] - my) ** 2
            r2s.append(1 - sse / sst)
        out[kind] = {"n": len(pts), "spearman": r1(spearman(x, y), 2),
                     "pctPerDoubling": r1((math.exp(b[1] * math.log(2)) - 1) * 100), "oosR2": r1(median(r2s), 2)}
    return out


def tier_weight(pub_areas):
    """How much the two incident parts (2 of the tier's 5 equal parts) decide tiers."""
    base = area_tiers(pub_areas)
    alt = {"withoutIncidents": area_tiers(pub_areas, ("change5y", "activity", "yield")),
           "incidentsAsOnePart": area_tiers(pub_areas, ("change5y", "activity", "yield", "index")),
           "withoutListings": area_tiers(pub_areas, ("change5y", "sales_only", "yield", "violentRate", "propertyRate"))}
    out = {"areas": len(base)}
    for name, tiers in alt.items():
        ks = [k for k in base if k in tiers]
        out[name] = {"changed": sum(base[k] != tiers[k] for k in ks), "twoPlus": sum(abs("SABCD".index(base[k]) - "SABCD".index(tiers[k])) >= 2 for k in ks), "of": len(ks)}
    vp = [(a["violentRate"], a["propertyRate"]) for a in pub_areas if a.get("violentRate") is not None and a.get("propertyRate") is not None]
    out["violentPropertySpearman"] = r1(spearman([v for v, _ in vp], [p for _, p in vp]), 2)
    return out


def card_line(pub_areas, ctx, t, keys):
    """listing_cards.area_items: the 3V+P index against the city's, +-20% -> 'More/Fewer incidents than the city figure'.
    How many areas get each, and how many sit so close to the threshold that chance alone could flip the line."""
    cv, cp = ctx.get("violentRate"), ctx.get("propertyRate")
    if cv is None or cp is None:
        return None
    cidx = VIOLENT_X * cv + cp
    more = fewer = near = 0
    for a in pub_areas:
        if a.get("violentRate") is None or a.get("propertyRate") is None or a["key"] not in t:
            continue
        idx = VIOLENT_X * a["violentRate"] + a["propertyRate"]
        ratio = idx / cidx - 1
        more += ratio >= CARD_RATIO
        fewer += ratio <= -CARD_RATIO
        v, p, pop = t[a["key"]]["years"][0]["violent"], t[a["key"]]["years"][0]["property"], t[a["key"]]["pop"]
        if pop:
            lo = (VIOLENT_X * poisson_range(v)[0] + poisson_range(p)[0]) / pop * 1000 / cidx - 1
            hi = (VIOLENT_X * poisson_range(v)[1] + poisson_range(p)[1]) / pop * 1000 / cidx - 1
            near += any(lo < th < hi for th in (CARD_RATIO, -CARD_RATIO))
    cards = jload(DATA / ctx.get("_city", "") / "listing-cards.json", {}) if ctx.get("_city") else {}
    shown = Counter()
    for c in (cards.get("cards") or []):
        for side in ("plus", "minus"):
            for it in c.get(side) or []:
                if "incidents than the city figure" in (it.get("text") or ""):
                    shown[side] += 1
    return {"cityIndex": r1(cidx), "areasMore": more, "areasFewer": fewer, "areasNearThreshold": near,
            "cardsWithLine": dict(shown), "cards": len(cards.get("cards") or [])}


def wording_scan():
    hits = []
    for path in list((ROOT / "web" / "src").rglob("*.ts*")) + list((ROOT / "engine").glob("*.py")):
        if "test" in path.name:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if re.search(r"re\.compile|_SENSITIVE|safe-mode|URL-safe|Say nothing that characterises", line) or line.lstrip().startswith(("#", "//", "*", "/**")):
                continue
            for m in FAR.finditer(line):
                hits.append({"file": str(path.relative_to(ROOT)), "line": i, "word": m.group(0), "text": line.strip()[:160]})
    return hits


def incidents(city, rows, through, store, fetcher, sims, rnd, log):
    pub, ctx = published(city)
    pub_areas = pub.get("areas") or []
    ctx = dict(ctx, _city=city)
    geo = build_geo(rows, pub.get("through") or through)
    nearest = make_nearest(geo)
    keys = set(geo)
    groups = store.read_lookup(f"{city}_population")
    raw = store.read_lookup(f"{city}_crime")
    y0 = {k: {"violent": int(c["violent_cur"]), "property": int(c["property_cur"])} for k, c in raw.items()}
    y1 = {k: {"violent": int(c["violent_prev"]), "property": int(c["property_prev"])} for k, c in raw.items()}
    cthrough = store.read_state().get(city, {}).get("crime_through")
    extra = [fetch_cells(fetcher, city, cthrough, k) for k in range(2, YEARS)]
    years = [y0, y1] + [e for e in extra if e]
    if len(years) < YEARS:
        years = years[:2]
    t, lost = tally(nearest, groups, years, keys)
    res = {"crimeThrough": cthrough, "years": len(years), "windows": [window(cthrough, k) for k in range(len(years))]}

    # rebuild check against the published file
    pubk = {a["key"]: a for a in pub_areas}
    mism = 0
    for k, a in pubk.items():
        if k in t and a.get("residents") != (t[k]["pop"] or None):
            mism += 1
        elif k in t and a.get("violentRaw") is not None and t[k]["pop"]:
            mism += abs(a["violentRaw"] - round(t[k]["years"][0]["violent"] / t[k]["pop"] * 1000, 1)) > 0.05
    res["rebuild"] = {"areas": len(pubk), "rebuilt": len(t), "mismatches": mism}
    tot_pop = sum(int(g["pop"]) for g in groups.values())
    tot_inc = sum(c["violent"] + c["property"] for c in y0.values())
    res["denominator"] = {"source": "2020 Census block-group head counts (POP100), placed at each block group's internal point",
                          "residentsInLookup": tot_pop, "residentsAssigned": sum(v["pop"] for v in t.values()),
                          "residentsUnassignedPct": r1(lost["pop"] / tot_pop * 100) if tot_pop else None,
                          "incidentsUnassignedPct": r1(lost["inc"] / tot_inc * 100) if tot_inc else None,
                          "areasUnrated": sorted(k.split("|")[0] for k, v in t.items() if v["pop"] < A.MIN_RESIDENTS)}
    # visitor-heavy areas: few residents, many incidents
    km2 = catchment_km2(nearest, groups, keys)
    rated = [k for k in t if t[k]["pop"] >= A.MIN_RESIDENTS]
    city_p = sum(t[k]["years"][0]["property"] for k in rated) / sum(t[k]["pop"] for k in rated) * 1000
    dens = {k: t[k]["pop"] / km2[k] if km2.get(k) else None for k in rated}
    rows_ = []
    for k in rated:
        v, p, pop = t[k]["years"][0]["violent"], t[k]["years"][0]["property"], t[k]["pop"]
        rows_.append({"area": k.split("|")[0], "residents": pop, "residentsPerKm2": r1(dens[k], 0), "violent": v, "property": p,
                      "propertyPer1k": r1(p / pop * 1000), "xCity": r1(p / pop * 1000 / city_p, 2)})
    rows_.sort(key=lambda r: -r["xCity"])
    res["visitorHeavy"] = [r for r in rows_ if r["xCity"] >= 2][:15]
    res["smallDenominator"] = sorted([r for r in rows_ if r["residents"] < 5000], key=lambda r: r["residents"])[:15]
    for kind in KINDS:
        per_res = {k: t[k]["years"][0][kind] / t[k]["pop"] for k in rated}
        per_km2 = {k: t[k]["years"][0][kind] / km2[k] for k in rated if km2.get(k)}
        res.setdefault("perKm2VsPerResident", {})[kind] = grade_changes(per_res, per_km2)
    # EB shrinkage actually applied
    shr = []
    for a in pub_areas:
        if a.get("violentRate") and a.get("violentRaw"):
            shr.append(abs(a["violentRate"] / a["violentRaw"] - 1))
    res["shrinkage"] = {"medianViolentPct": r1((median(shr) or 0) * 100, 2), "maxViolentPct": r1(max(shr or [0]) * 100, 1)}
    # catchments against outlines; boundary sensitivity
    polys = load_polygons(city, store.root, fetcher)
    res["outlines"] = polygon_compare(city, polys, groups, y0, nearest, keys, t)
    res["boundarySplit"] = boundary_split(y0, nearest, keys, t)
    # counting
    res["counting"] = counting(fetch_monthly(fetcher, city, cthrough), city, cthrough)
    if city == "nyc":
        res["nycLag"] = nyc_lag(fetch_nyc_lag(fetcher), cthrough)
        yrs = fetch_nyc_years(fetcher)
        res["nycDatasets"] = {ds: [(r.get("y", "")[:4], r.get("n"), (r.get("a") or "")[:10], (r.get("b") or "")[:10]) for r in v][-3:] for ds, v in (yrs or {}).items()}
    # noise
    res["noise"] = {kind: grade_noise(t, sims, rnd, kind) for kind in KINDS}
    counts = sorted(((k, t[k]["years"][0]["violent"], t[k]["pop"]) for k in rated), key=lambda x: x[1])[:8]
    res["fewestViolent"] = [{"area": k.split("|")[0], "violent": v, "residents": p,
                             "per1k": r1(v / p * 1000), "likely": [r1(poisson_range(v)[0] / p * 1000), r1(poisson_range(v)[1] / p * 1000)]}
                            for k, v, p in counts]
    if len(years) >= 3:
        res["yearToYear"] = {kind: [grade_changes(rates_from(t, y, kind, shrink=False), rates_from(t, y + 1, kind, shrink=False))
                                    for y in range(len(years) - 1)] for kind in KINDS}
        res["yoy"] = yoy_noise(t, len(years))
        if len(years) >= 4:
            res["multiYear"] = multi_year(t, len(years))
    pubyoy = Counter(a.get("crimeTrend") for a in pub_areas if a.get("violentRate") is not None)
    res["publishedTrend"] = dict(pubyoy)
    sh = []
    for k in rated:
        tv = sum(t[k]["years"][0].values())
        sh.append(t[k]["years"][0]["property"] / tv if tv else None)
    res["propertyShareOfAllIncidents"] = r1(median(sh) * 100) if sh else None
    res["price"] = price_association(city, pub_areas, rnd)
    res["tier"] = tier_weight(pub_areas)
    res["card"] = card_line(pub_areas, ctx, t, keys)
    return res, t, geo


# ---- B. rents ------------------------------------------------------------------------------------------------------

def rents(city, rows, through, store, geo):
    pub, ctx = published(city)
    areas = pub.get("areas") or []
    zori = store.read_lookup(f"{city}_rents")
    acs = store.read_lookup(f"{city}_census_rents")
    hud = store.read_lookup(f"{city}_safmr")
    cur12 = (A.shift(pub.get("through") or through, -11), pub.get("through") or through)
    last12 = [r for r in rows if cur12[0] <= r["month"] <= cur12[1]]
    zip_sales = Counter(r["zip"] for r in last12 if r["zip"])
    sales_zips = {z for z in zip_sales}
    out = {"zoriMonth": next(iter(zori.values()))["month"] if zori else None,
           "zoriZips": len(zori), "salesZips": len(sales_zips), "salesZipsWithZori": len(sales_zips & set(zori)),
           "salesInZoriZipsPct": r1(sum(n for z, n in zip_sales.items() if z in zori) / sum(zip_sales.values()) * 100) if zip_sales else None,
           "acsYear": next((r.get("year") for r in acs.values()), None), "acsTracts": len(acs),
           "acsTractsNoMedian": sum(1 for r in acs.values() if r.get("rent") in ("", None)),
           "hudYear": next((r.get("year") for r in hud.values()), None), "hudZips": len([z for z in hud if z != "metro"])}
    out["basis"] = dict(Counter(a.get("rentBasis") for a in areas))
    out["disagree"] = sum(1 for a in areas if a.get("rentDisagree"))
    ratio = [a["rentAsking"] / a["rentPaid"]["today"] for a in areas if a.get("rentAsking") and (a.get("rentPaid") or {}).get("today")]
    out["askingOverPaidToday"] = {"n": len(ratio), "median": r1(median(ratio), 2), "p10": r1(quant(ratio, 0.1), 2), "p90": r1(quant(ratio, 0.9), 2)}
    pairs = [(a["rentAsking"], a["rentPaid"]["today"]) for a in areas if a.get("rentAsking") and (a.get("rentPaid") or {}).get("today")]
    out["askingVsPaidSpearman"] = r1(spearman([x for x, _ in pairs], [y for _, y in pairs]), 2)
    h = [(a["rent"], int(a["rentHud"]["beds"]["2"])) for a in areas if a.get("rent") and (a.get("rentHud") or {}).get("beds", {}).get("2")]
    out["hud2bed"] = {"n": len(h), "spearmanWithHeadline": r1(spearman([x for x, _ in h], [y for _, y in h]), 2),
                      "headlineOverHud2bedMedian": r1(median([x / y for x, y in h]), 2)} if h else None
    # areas whose rent comes mostly from other areas' homes: own share of each ZIP's sales, weighted as rent_for does
    by_zip_area = defaultdict(Counter)
    for r in last12:
        if r["zip"] and r["key"]:
            by_zip_area[r["zip"]][r["key"]] += 1
    borrowed, same = [], defaultdict(list)
    for a in areas:
        z = geo.get(a["key"], {}).get("zips") or Counter()
        have = {zz: n for zz, n in z.items() if zz in zori}
        w = sum(have.values())
        if not w or not a.get("rentAsking"):
            continue
        own = sum(n / w * (by_zip_area[zz][a["key"]] / sum(by_zip_area[zz].values())) for zz, n in have.items())
        borrowed.append((a["key"], own, a.get("rentAsking"), len(have)))
        same[a.get("rentAsking")].append(a["key"])
    out["ownShareOfZipSales"] = {"median": r1(median([b[1] for b in borrowed]) * 100) if borrowed else None,
                                 "under25pct": sum(1 for b in borrowed if b[1] < 0.25), "of": len(borrowed),
                                 "lowest": [{"area": k.split("|")[0], "ownSharePct": r1(s * 100), "zips": nz}
                                            for k, s, _, nz in sorted(borrowed, key=lambda b: b[1])[:10]]}
    out["areasSharingOneAskingRent"] = sum(len(v) for v in same.values() if len(v) > 1)
    # what kind of unit: sold homes' bedrooms vs the survey's rent for that bedroom count
    beds = defaultdict(list)
    for r in last12:
        if r.get("beds") and r["key"]:
            beds[r["key"]].append(r["beds"])
    gaps = []
    for a in areas:
        b = median(beds.get(a["key"], []))
        rp = a.get("rentPaid") or {}
        if b is None or not rp.get("beds") or not rp.get("value"):
            continue
        bk = str(min(int(round(b)), 5))
        if bk in rp["beds"]:
            gaps.append(rp["beds"][bk] / rp["value"] - 1)
    out["bedMatchedSurveyOverAllUnits"] = {"n": len(gaps), "medianPct": r1(median(gaps) * 100) if gaps else None,
                                           "p90Pct": r1(quant(gaps, 0.9) * 100) if gaps else None}
    out["singleFamilyTopType"] = sum(1 for a in areas if a.get("topType") == "Single family" and (a.get("topTypeShare") or 0) >= 70)
    # year-to-year stability of the asking index per ZIP
    yoy = [int(r["rent"]) / int(r["rent_prev"]) - 1 for r in zori.values() if r.get("rent") and r.get("rent_prev")]
    out["zoriZipYoY"] = {"n": len(yoy), "medianPct": r1(median(yoy) * 100), "p10Pct": r1(quant(yoy, 0.1) * 100), "p90Pct": r1(quant(yoy, 0.9) * 100)}
    short = sum(1 for r in zori.values() if len((r.get("annual") or "").split(";")) < 4)
    out["zoriZipsUnder4Years"] = short
    unrel = [a for a in areas if (a.get("rentPaid") or {}) and not (a.get("rentPaid") or {}).get("reliable")]
    out["surveyUnreliableAreas"] = len(unrel)
    return out


# ---- C. listing counts ---------------------------------------------------------------------------------------------

def listing_counts(city, rows, through, store):
    pub, ctx = published(city)
    areas = pub.get("areas") or []
    lk = store.read_lookup(f"{city}_listings")
    ov = jload(DATA / city / "overview.json", {})
    citylist = ov.get("listings") or {}
    out = {"month": next(iter(lk.values()))["month"] if lk else None, "zips": len(lk),
           "cityActive": citylist.get("active"), "cityNew": citylist.get("newListings"), "cityCut": citylist.get("priceCutShare")}
    with_l = [a for a in areas if a.get("listings")]
    out["areasWithFigures"] = f"{len(with_l)} of {len(areas)}"
    out["sumAreaActive"] = sum((a["listings"].get("active") or 0) for a in with_l)
    out["sumAreaActiveOverCityPct"] = r1(out["sumAreaActive"] / out["cityActive"] * 100) if out["cityActive"] else None
    out["coverageUnder100"] = sum(1 for a in with_l if (a["listings"].get("coverage") or 0) < 100)
    # month-to-month noise per ZIP
    jumps, newj = [], []
    for r in lk.values():
        s = [float(x) if x else None for x in (r.get("active_s") or "").split(";")]
        for a_, b_ in zip(s, s[1:]):
            if a_ and b_ and a_ >= 10:
                jumps.append(abs(b_ / a_ - 1))
        s = [float(x) if x else None for x in (r.get("new_s") or "").split(";")]
        for a_, b_ in zip(s, s[1:]):
            if a_ and b_ and a_ >= 5:
                newj.append(abs(b_ / a_ - 1))
    out["zipMonthToMonth"] = {"activeMedianPct": r1(median(jumps) * 100) if jumps else None,
                              "newMedianPct": r1(median(newj) * 100) if newj else None}
    # price-cut share noise from the number of listings behind it
    wide = 0
    ranges = []
    for a in with_l:
        n, p = a["listings"].get("active"), a["listings"].get("priceCutShare")
        if n and p is not None:
            half = 1.645 * math.sqrt(max(p / 100 * (1 - p / 100), 0.01) / n) * 100
            ranges.append(half)
            wide += half > 10
    out["priceCutRangeHalfWidthPts"] = {"median": r1(median(ranges)), "over10pts": wide, "of": len(ranges)}
    yo = [a["listings"]["priceCutShareYoY"] for a in with_l if a["listings"].get("priceCutShareYoY") is not None]
    out["priceCutYoYPts"] = {"n": len(yo), "medianAbs": r1(median([abs(x) for x in yo]))}
    # how the listing part overlaps with sales in the tier's activity factor
    sa = [(a["sales12"], a["listings"].get("active"), a["listings"].get("newListings")) for a in with_l if a["listings"].get("active") is not None]
    out["spearmanActiveSales"] = r1(spearman([x[0] for x in sa], [x[1] for x in sa]), 2)
    out["spearmanNewSales"] = r1(spearman([x[0] for x in sa if x[2] is not None], [x[2] for x in sa if x[2] is not None]), 2)
    # NYC: Zillow's counts are houses and condos; co-op sales still apportion them
    if city == "nyc":
        cur12 = (A.shift(pub.get("through") or through, -11), pub.get("through") or through)
        co = defaultdict(Counter)
        for r in rows:
            if cur12[0] <= r["month"] <= cur12[1] and r["key"]:
                co[r["key"]][r["type"] == "Co-op"] += 1
        heavy = [(k, c[True] / (c[True] + c[False])) for k, c in co.items() if c[True] + c[False] >= 12]
        out["areasCoopOver50"] = sum(1 for _, s in heavy if s > 0.5)
        zco = defaultdict(Counter)
        for r in rows:
            if cur12[0] <= r["month"] <= cur12[1] and r["zip"]:
                zco[r["zip"]][r["type"] == "Co-op"] += 1
        out["coopShareOfSalesPct"] = r1(sum(c[True] for c in zco.values()) / sum(sum(c.values()) for c in zco.values()) * 100)
    # the harvested live feed
    lj = jload(DATA / city / "listings.json", {})
    cards = jload(DATA / city / "listing-cards.json", {})
    hs = jload(DATA / city / "harvest-state.json", {})
    feed = {"homes": lj.get("homes"), "entries": lj.get("entries"), "from": lj.get("from"), "through": lj.get("through"),
            "keepDays": lj.get("keepDays"), "publishers": {k: v.get("rows") for k, v in (lj.get("publishers") or {}).items()},
            "partial": sum(1 for v in (lj.get("publishers") or {}).values() if v.get("partial"))}
    if feed["homes"] and out["cityActive"]:
        feed["shareOfZillowActivePct"] = r1(feed["homes"] / out["cityActive"] * 100)
    as_of = (lj.get("asOf") or "")[:10]
    if as_of and cards.get("cards"):
        cs = cards["cards"]
        d0 = dt.date.fromisoformat(as_of)
        stale = [c for c in cs if c.get("lastSeen") and (d0 - dt.date.fromisoformat(c["lastSeen"][:10])).days > 14]
        listed = [(d0 - dt.date.fromisoformat(c["date"][:10])).days for c in cs if c.get("date")]
        cheap = sum(1 for c in cs if (c.get("price") or 0) < 30000)
        land = sum(1 for c in cs if re.search(r"land|lot|rent", str((c.get("facts") or {}).get("homeType") or ""), re.I))
        dup = Counter((round(c["lat"], 4), round(c["lon"], 4), c.get("price")) for c in cs if c.get("lat") is not None)
        feed.update({"cards": len(cs), "lastSeenOver14Days": len(stale), "daysSinceListedMedian": median(listed),
                     "under30k": cheap, "landOrRentalType": land, "samePinAndPrice": sum(n - 1 for n in dup.values() if n > 1),
                     "multiSource": sum(1 for c in cs if len(c.get("links") or []) > 1)})
    att = hs.get("attention") or []
    feed["paused"] = [a.get("provider") for a in att if a.get("paused")]
    if as_of:
        d0 = dt.date.fromisoformat(as_of)
        feed["daysSinceSuccess"] = {k: (d0 - dt.date.fromisoformat(v["lastSuccessAt"][:10])).days
                                    for k, v in (hs.get("publishers") or {}).items() if v.get("lastSuccessAt")}
    out["feed"] = feed
    return out


# ---- report --------------------------------------------------------------------------------------------------------

def fmt(obj):
    return json.dumps(obj, ensure_ascii=False)


def render(rep):
    L = [f"Context stress test — run {rep['run']}", ""]
    for city, r in rep["cities"].items():
        a = r.get("incidents") or {}
        L.append(f"=== {city} ===")
        L.append(f"A. incidents, 12 months to {a.get('crimeThrough')}; {a.get('years')} yearly windows; rebuild {fmt(a.get('rebuild'))}")
        for k in ("denominator", "shrinkage", "perKm2VsPerResident", "outlines", "boundarySplit", "noise", "publishedTrend",
                  "propertyShareOfAllIncidents", "yoy", "yearToYear", "multiYear", "price", "tier", "card", "nycLag", "nycDatasets"):
            if a.get(k) is not None:
                L.append(f"  {k}: {fmt(a[k])}")
        for k in ("visitorHeavy", "smallDenominator", "fewestViolent"):
            if a.get(k):
                L.append(f"  {k}:")
                for row in a[k]:
                    L.append(f"     {fmt(row)}")
        cnt = a.get("counting")
        if cnt:
            L.append(f"  counting: no location (counted offences) {cnt['noLocationShareCounted']}%; totals Y0..Y4 {fmt(cnt['totals'])}")
            for row in cnt["counted"]:
                L.append(f"     {row['kind']:8s} {row['offence'][:40]:40s} {row['byYear']} no-location {row['noLocationPct']}%")
            L.append(f"     largest left out: {fmt(cnt['excludedLargest'])}")
            L.append(f"     possible reclassification: {fmt(cnt['possibleReclass'])}")
            L.append(f"     last months {fmt(cnt['lastMonths'])} | same months a year before {fmt(cnt['sameMonthsYearBefore'])}")
        L.append(f"B. rents: {fmt(r.get('rents'))}")
        L.append(f"C. listing counts: {fmt(r.get('listings'))}")
        L.append("")
    L.append("")
    L.append("Wording scan (web/src, engine): " + (fmt(rep["wording"]) if rep["wording"] else "no hits"))
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES)
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--sims", type=int, default=300)
    ap.add_argument("--seed", type=int, default=20261126)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    log = lambda *a: print(*a, flush=True)  # noqa: E731
    rnd = random.Random(args.seed)
    store = ReadOnlyStore(args.store)
    fetcher = Fetcher(Path(args.out) / "cache", args.offline, log)
    rep = {"run": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "seed": args.seed, "sims": args.sims, "cities": {}}
    for city in ([args.city] if args.city else CITIES):
        t0 = time.time()
        log(f"{city}: loading")
        rows = A.load(store, city)
        through = through_month(rows)
        inc, t, geo = incidents(city, rows, through, store, fetcher, args.sims, rnd, log)
        rep["cities"][city] = {"incidents": inc, "rents": rents(city, rows, through, store, geo),
                               "listings": listing_counts(city, rows, through, store)}
        log(f"{city}: done in {time.time() - t0:.0f}s")
    rep["wording"] = wording_scan()
    with open(os.path.join(args.out, "context_stress.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, ensure_ascii=False)
    with open(os.path.join(args.out, "context_stress.txt"), "w", encoding="utf-8") as f:
        f.write(render(rep))
    log(f"wrote {args.out}/context_stress.txt and .json")


if __name__ == "__main__":
    main()
