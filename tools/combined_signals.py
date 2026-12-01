#!/usr/bin/env python3
"""Combined short-term area signals, tested on Zillow ZIP indexes (analysis only; changes nothing in the engine or site).

Pre-registration: /home/node/.devstate/realist-training/analysis/combined-signals/preregistration.md

  python3 tools/combined_signals.py prep --city philadelphia   # per-city facts from the store (sales, areas, same-home)
  python3 tools/combined_signals.py run                        # all tests, needs the three prep files

Candidates (fixed rules, no fitted weights): C0 momentum (12-month % change in the price index), C1 rent change minus
price change, C2 count of agreeing signs (price and rent change above the city's median ZIP), C3 next-door gap (price
level against the neighbours' geometric mean). Outcome: the ZIP's price-index change over the following 12 months
(after a 3-month gap), relative to the city's median ZIP. Statistic: pooled within-city-origin percentile-rank
correlation, block bootstrap over origins.
"""
import argparse
import csv
import gzip
import json
import math
import os
import random
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from engine import stats  # noqa: E402
from engine.analytics import km, last_complete_month  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/combined-signals"
RAW = os.path.join(OUT, "raw")
STORE = os.path.join(ROOT, "store")
SEED = 20261130
CITIES = ("philadelphia", "nyc", "chicago")
ZCITY = {("PA", "Philadelphia"): "philadelphia", ("IL", "Chicago"): "chicago", ("NY", "New York"): "nyc"}
BOOT, PLACEBO_RUNS, PLACEBO_BOOT = 2000, 200, 500
POWER_RUNS, POWER_BOOT = 400, 300
BAR_RHO, ALPHA = 0.15, 0.05
GAP, WIN, HORIZON = 3, 12, 12
DISC_YEARS = range(2001, 2017)
CONF_YEARS = range(2017, 2025)
SUBPERIODS = (("2017-2019", range(2017, 2020)), ("2020-2022", range(2020, 2023)), ("2023-2024", range(2023, 2025)))
SHORT_START = "2005-01"
K_NEAR, RADIUS_KM, RADIUS_MIN = 5, 4.0, 2
MIN_CENTROID_SALES = 20
AREA_MIN_SALES = 12
MIN_POINTS = 10        # an origin with fewer usable ZIPs (areas) is skipped
CANDS = ("C1", "C2", "C3")   # the Holm family; C0 is the baseline


# ---------------------------------------------------------------- small helpers
def mi(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def mname(i):
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def dec(y):
    return y * 12 + 11


def median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def pct_ranks(xs):
    """Percentile ranks (rank - 0.5) / n, ties averaged."""
    n = len(xs)
    order = sorted(range(n), key=lambda i: xs[i])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            r[order[k]] = (avg - 0.5) / n
        i = j + 1
    return r


def r3(v):
    return None if v is None else round(v, 3)


def quantile(sorted_xs, q):
    if not sorted_xs:
        return None
    pos = q * (len(sorted_xs) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086}


def holm(ps):
    """Holm-adjusted p-values, same order as given (None stays None)."""
    idx = sorted((i for i, p in enumerate(ps) if p is not None), key=lambda i: ps[i])
    m = len(idx)
    out = [None] * len(ps)
    running = 0.0
    for rank, i in enumerate(idx):
        running = max(running, min(1.0, (m - rank) * ps[i]))
        out[i] = running
    return out


# ---------------------------------------------------------------- origin summaries and pooled statistics
def summarize(x, y):
    """One origin: sufficient statistics of the percentile ranks, plus the top-minus-bottom-fifth outcome gap.

    x: signal values (already oriented), y: relative outcome in percentage points."""
    xr, yr = pct_ranks(x), pct_ranks(y)
    n = len(x)
    top = [y[i] for i in range(n) if xr[i] > 0.8]
    bot = [y[i] for i in range(n) if xr[i] <= 0.2]
    fifth = (sum(top) / len(top) - sum(bot) / len(bot)) if top and bot else None
    return (n, sum(xr), sum(yr), sum(a * a for a in xr), sum(b * b for b in yr), sum(a * b for a, b in zip(xr, yr)), fifth)


def pooled_rho(sums):
    n = sum(s[0] for s in sums)
    if n < 3:
        return None
    sx, sy = sum(s[1] for s in sums), sum(s[2] for s in sums)
    sxx, syy, sxy = sum(s[3] for s in sums), sum(s[4] for s in sums), sum(s[5] for s in sums)
    vx, vy = sxx - sx * sx / n, syy - sy * sy / n
    if vx <= 0 or vy <= 0:
        return None
    return (sxy - sx * sy / n) / math.sqrt(vx * vy)


def origin_rho(s):
    return pooled_rho([s])


def mean_fifth(sums):
    f = [s[6] for s in sums if s[6] is not None]
    return sum(f) / len(f) if f else None


def boot_origins(sums, reps, rng, others=None):
    """Block bootstrap: resample origins. Returns rho draws (and, with `others`, paired draws of the same origins)."""
    k = len(sums)
    draws, fifths, paired = [], [], []
    for _ in range(reps):
        pick = [rng.randrange(k) for _ in range(k)]
        s = [sums[i] for i in pick]
        draws.append(pooled_rho(s))
        fifths.append(mean_fifth(s))
        if others is not None:
            paired.append(pooled_rho([others[i] for i in pick]))
    return draws, fifths, paired


def ci_p(draws):
    d = sorted(v for v in draws if v is not None)
    if not d:
        return None, None, None
    lo, hi = quantile(d, 0.025), quantile(d, 0.975)
    le = sum(1 for v in d if v <= 0) / len(d)
    ge = sum(1 for v in d if v >= 0) / len(d)
    p = max(min(1.0, 2 * min(le, ge)), 1 / (len(d) + 1))
    return lo, hi, p


def t_interval(vals):
    v = [x for x in vals if x is not None]
    if len(v) < 2:
        return None, None
    m = sum(v) / len(v)
    sd = math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))
    h = T975.get(len(v) - 1, 2.0) * sd / math.sqrt(len(v))
    return m - h, m + h


def partial_rank(xs, ys, cs):
    """Pooled partial correlation of percentile ranks (x, y) controlling for c (all already within-origin ranks)."""
    def resid(a, c):
        n = len(a)
        ma, mc = sum(a) / n, sum(c) / n
        cov = sum((p - ma) * (q - mc) for p, q in zip(a, c))
        var = sum((q - mc) ** 2 for q in c)
        b = cov / var if var else 0
        return [p - ma - b * (q - mc) for p, q in zip(a, c)]
    rx, ry = resid(xs, cs), resid(ys, cs)
    num = sum(a * b for a, b in zip(rx, ry))
    den = math.sqrt(sum(a * a for a in rx) * sum(b * b for b in ry))
    return num / den if den else None


# ---------------------------------------------------------------- Zillow data
def load_zillow(path):
    """{zip: (city, {month index: value})} for ZIPs in the three cities."""
    out = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        months = [(j, mi(h[:7])) for j, h in enumerate(head) if h[:4].isdigit() and len(h) >= 7]
        ci_state, ci_city, ci_name = head.index("State"), head.index("City"), head.index("RegionName")
        for row in r:
            city = ZCITY.get((row[ci_state], row[ci_city]))
            if not city:
                continue
            series = {m: float(row[j]) for j, m in months if row[j] not in ("", None)}
            out[row[ci_name].zfill(5)] = (city, series)
    return out


def short_history(series, start_limit):
    if not series:
        return True
    ms = sorted(series)
    gaps = ms[-1] - ms[0] + 1 != len(ms)
    return gaps or (start_limit is not None and ms[0] > start_limit)


class Market:
    """ZIP price and rent series per city, with the candidate and outcome rules."""

    def __init__(self, zhvi, zori, centroids, exclude=frozenset()):
        self.P = {z: s for z, (c, s) in zhvi.items() if z not in exclude}
        self.R = {z: s for z, (c, s) in zori.items() if z not in exclude}
        self.city = {z: c for z, (c, s) in zhvi.items()}
        for z, (c, s) in zori.items():
            self.city.setdefault(z, c)
        self.zips = defaultdict(list)
        for z in sorted(set(self.P) | set(self.R)):
            self.zips[self.city[z]].append(z)
        self.cent = centroids
        self._nb = {}

    def change(self, series, z, t, w):
        s = series.get(z)
        if not s or t not in s or (t - w) not in s or s[t - w] <= 0:
            return None
        return 100 * (s[t] / s[t - w] - 1)

    def signal(self, cand, city, t, w=WIN, rule="A"):
        zs = self.zips[city]
        if cand == "C0":
            v = {z: self.change(self.P, z, t, w) for z in zs}
        elif cand == "C1":
            v = {}
            for z in zs:
                p, r = self.change(self.P, z, t, w), self.change(self.R, z, t, w)
                v[z] = None if p is None or r is None else r - p
        elif cand == "C2":
            dp = {z: self.change(self.P, z, t, w) for z in zs}
            dr = {z: self.change(self.R, z, t, w) for z in zs}
            mp = median([x for x in dp.values() if x is not None])
            mr = median([x for x in dr.values() if x is not None])
            v = {z: (None if dp[z] is None or dr[z] is None else int(dp[z] > mp) + int(dr[z] > mr)) for z in zs}
        elif cand == "C3":
            v = self.next_door(city, t, rule)
        else:
            raise ValueError(cand)
        return {z: x for z, x in v.items() if x is not None}

    def neighbours(self, city, t, rule):
        key = (city, t, rule)
        if key in self._nb:
            return self._nb[key]
        pts = [z for z in self.zips[city] if z in self.cent and t in self.P.get(z, {})]
        nb = neighbour_sets({z: self.cent[z] for z in pts}, rule)
        self._nb[key] = nb
        return nb

    def next_door(self, city, t, rule):
        out = {}
        for z, nbs in self.neighbours(city, t, rule).items():
            g = sum(math.log(self.P[n][t]) for n in nbs) / len(nbs)
            out[z] = 100 * (math.exp(math.log(self.P[z][t]) - g) - 1)
        return out

    def outcome(self, city, t, g=GAP, h=HORIZON, relative=True):
        """Log change x 100 from t+g to t+g+h; minus the city's median ZIP (relative=True). Also the city median."""
        a, b = t + g, t + g + h
        raw = {}
        for z in self.zips[city]:
            s = self.P.get(z)
            if s and a in s and b in s:
                raw[z] = 100 * math.log(s[b] / s[a])
        if not raw:
            return {}, None
        m = median(list(raw.values()))
        return ({z: v - m for z, v in raw.items()} if relative else raw), m


def neighbour_sets(points, rule, k=K_NEAR, radius=RADIUS_KM, rmin=RADIUS_MIN):
    """{id: [neighbour ids]}. A: the k nearest. B: all within `radius` km (ids with fewer than `rmin` get none)."""
    out = {}
    ids = list(points)
    for a in ids:
        d = sorted((km(points[a], points[b]), b) for b in ids if b != a)
        if rule == "A":
            if len(d) >= k:
                out[a] = [b for _, b in d[:k]]
        else:
            near = [b for dist, b in d if dist <= radius]
            if len(near) >= rmin:
                out[a] = near
    return out


# ---------------------------------------------------------------- per-city prep from the store
def prep(city, log):
    import short_term as st
    sales = st.load_sales(STORE, city, log)
    first_m, last_m = sales[0][1], sales[-1][1]
    months = [mname(i) for i in range(first_m, last_m + 1)]
    counts = [0] * len(months)
    for s in sales:
        counts[s[1] - first_m] += 1
    E = first_m + last_complete_month(months, counts)
    with open(os.path.join(ROOT, "web/public/data", city, "areas.json"), encoding="utf-8") as f:
        built = json.load(f)
    areas = {a["key"]: {"lat": a.get("lat"), "lon": a.get("lon"), "name": a.get("name"), "repeat1": a.get("repeat1")}
             for a in built["areas"]}
    nwin = (E - first_m + 1) // 12
    dec_w = {}       # Dec year -> area -> {"zips": Counter, "prices": [...]}
    ewin = {}        # k -> area -> Counter (window ending E - 12k)
    ewin_p = {}      # k -> area -> prices
    zip_sales12 = Counter()
    for s in sales:
        m, key, z = s[1], s[4], s[5]
        y = m // 12
        if key in areas and first_m <= y * 12 and m <= dec(y) and dec(y) <= last_m:
            cell = dec_w.setdefault(y, {}).setdefault(key, {"zips": Counter(), "prices": []})
            cell["prices"].append(s[2])
            if z:
                cell["zips"][z] += 1
        if m <= E:
            k = (E - m) // 12
            if k < nwin:
                if key in areas:
                    ewin_p.setdefault(k, {}).setdefault(key, []).append(s[2])
                if key in areas and z:
                    ewin.setdefault(k, {}).setdefault(key, Counter())[z] += 1
                if k == 0 and z:
                    zip_sales12[z] += 1
    dec_out = {y: {k: {"zips": dict(c["zips"]), "median": median(c["prices"]), "n": len(c["prices"])}
                   for k, c in d.items()} for y, d in dec_w.items()}
    del dec_w
    ewin_med = {k: {a: {"median": median(ps), "n": len(ps)} for a, ps in d.items()} for k, d in ewin_p.items()}
    del ewin_p
    # same-home levels per area and window (engine rules)
    pairs, periods = st.repeat_pairs(sales, E, first_m)
    del sales
    last = periods - 1
    by_area = defaultdict(list)
    for p in pairs:
        by_area[p[3]].append(p[:3])
    del pairs
    level = {}
    for k in areas:
        ps = by_area.get(k, [])
        if len(ps) < st.RS_MIN_PAIRS:
            continue
        lv, half = stats.repeat_sales_index(ps, periods)
        # window j (ending E - 12j) is period last - j; only full windows (j < nwin)
        level[k] = [(math.log(lv[last - j]) if last - j >= 0 and lv[last - j] and half[last - j] >= st.RS_MIN_HALF
                     else None) for j in range(nwin)]
    del by_area
    # ZIP centroids: median location of stored sales per ZIP
    locs = defaultdict(lambda: ([], []))
    for path in st.store_files(STORE, city):
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["zip"] and r["lat"] and r["lon"]:
                    la, lo = locs[r["zip"]]
                    la.append(round(float(r["lat"]), 4))
                    lo.append(round(float(r["lon"]), 4))
    cent = {z: [median(la), median(lo), len(la)] for z, (la, lo) in locs.items()}
    out = {"city": city, "E": mname(E), "first": mname(first_m), "nwin": nwin, "areas": areas, "dec": dec_out,
           "ewin": {k: {a: dict(c) for a, c in d.items()} for k, d in ewin.items()}, "ewin_med": ewin_med, "level": level,
           "zip_sales12": dict(zip_sales12), "centroids": cent}
    path = os.path.join(OUT, f"prep_{city}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    log(f"{city}: E {mname(E)}, {nwin} windows, {len(level)} areas with same-home levels, {len(cent)} ZIP centroids -> {path}")


# ---------------------------------------------------------------- data collection
def collect(mk, cand, years, w=WIN, g=GAP, h=HORIZON, rule="A"):
    """{city: {year: (zips, x, y)}} where the candidate and outcome both exist (MIN_POINTS+)."""
    out = {}
    for city in CITIES:
        out[city] = {}
        for y in years:
            t = dec(y)
            sig = mk.signal(cand, city, t, w, rule)
            res, _ = mk.outcome(city, t, g, h)
            zs = sorted(set(sig) & set(res))
            if len(zs) >= MIN_POINTS:
                out[city][y] = (zs, [sig[z] for z in zs], [res[z] for z in zs])
    return out


def sums_of(data, sign=1, years=None):
    return {y: summarize([sign * v for v in x], yy) for y, (zs, x, yy) in data.items() if years is None or y in years}


def discovery_sign(disc):
    rhos = [pooled_rho(list(sums_of(disc[c]).values())) for c in CITIES if disc[c]]
    rhos = [r for r in rhos if r is not None]
    m = sum(rhos) / len(rhos) if rhos else 0.0
    return (1 if m >= 0 else -1), m, rhos


def common(a, b):
    """Restrict two {year: (zips, x, y)} to shared ZIPs per year."""
    oa, ob = {}, {}
    for y in set(a) & set(b):
        za, xa, ya = a[y]
        zb, xb, yb = b[y]
        ma, mb = dict(zip(za, zip(xa, ya))), dict(zip(zb, zip(xb, yb)))
        zs = sorted(set(ma) & set(mb))
        if len(zs) >= MIN_POINTS:
            oa[y] = (zs, [ma[z][0] for z in zs], [ma[z][1] for z in zs])
            ob[y] = (zs, [mb[z][0] for z in zs], [mb[z][1] for z in zs])
    return oa, ob


def evaluate(conf, signs, reps, rng, detail=True):
    """Confirmation verdicts. conf[cand][city] = {year: (zips, x, y)}; signs[cand] = +1/-1.

    Returns per candidate: per-city stats, Holm-adjusted pass flags, sub-period and city sign checks, beat-C0 test."""
    res = {}
    for cand in ("C0",) + CANDS:
        if cand not in conf:
            continue
        rc = {"sign": signs[cand], "cities": {}}
        for city in CITIES:
            data = conf[cand][city]
            if not data:
                rc["cities"][city] = None
                continue
            years = sorted(data)
            so = sums_of(data, signs[cand])
            sums = [so[y] for y in years]
            rho = pooled_rho(sums)
            draws, fifths, _ = boot_origins(sums, reps, rng)
            lo, hi, p = ci_p(draws)
            cell = {"rho": rho, "lo": lo, "hi": hi, "p": p, "origins": len(years), "points": sum(s[0] for s in sums)}
            if detail:
                fd = sorted(v for v in fifths if v is not None)
                per = [origin_rho(s) for s in sums]
                tl, th = t_interval(per)
                cell.update({"fifth": mean_fifth(sums), "fifth_lo": quantile(fd, 0.025), "fifth_hi": quantile(fd, 0.975),
                             "per_origin": {y: r3(r) for y, r in zip(years, per)}, "t_lo": tl, "t_hi": th})
            rc["cities"][city] = cell
        res[cand] = rc
    # Holm across C1-C3 within each city; C0 unadjusted
    for city in CITIES:
        ps = [(res[c]["cities"][city] or {}).get("p") if c in res else None for c in CANDS]
        adj = holm(ps)
        for c, a in zip(CANDS, adj):
            if c in res and res[c]["cities"][city]:
                res[c]["cities"][city]["p_holm"] = a
        if res.get("C0") and res["C0"]["cities"][city]:
            res["C0"]["cities"][city]["p_holm"] = res["C0"]["cities"][city]["p"]
    for cand, rc in res.items():
        passes, positive = [], 0
        for city in CITIES:
            c = rc["cities"][city]
            if not c or c["rho"] is None:
                continue
            c["pass"] = bool(c["rho"] >= BAR_RHO and c["lo"] is not None and c["lo"] > 0 and c["p_holm"] < ALPHA)
            passes.append(c["pass"])
            positive += c["rho"] > 0
        sub = {}
        for name, yrs in SUBPERIODS:
            sums = []
            for city in CITIES:
                d = conf[cand][city]
                sums += list(sums_of(d, rc["sign"], set(yrs)).values())
            sub[name] = pooled_rho(sums) if sums else None
        rc["subperiods"] = sub
        sub_pos = sum(1 for v in sub.values() if v is not None and v > 0)
        rc["cities_passing"] = sum(passes)
        rc["signal"] = bool(sum(passes) >= 2 and sub_pos >= 2 and positive >= 2)
    # beats C0
    if "C0" in res:
        for city in CITIES:
            ps = []
            for cand in CANDS:
                if cand not in res:
                    ps.append(None)
                    continue
                a, b = common(conf[cand][city], conf["C0"][city])
                if not a:
                    ps.append(None)
                    res[cand].setdefault("vs_c0", {})[city] = None
                    continue
                years = sorted(a)
                soa, sob = sums_of(a, signs[cand]), sums_of(b, signs["C0"])
                sa, sb = [soa[y] for y in years], [sob[y] for y in years]
                ra, rb = pooled_rho(sa), pooled_rho(sb)
                draws, _, paired = boot_origins(sa, reps, rng, others=sb)
                diffs = [u - v for u, v in zip(draws, paired) if u is not None and v is not None]
                lo, hi, p = ci_p(diffs)
                cell = {"rho_cand": ra, "rho_c0": rb, "diff": ra - rb, "lo": lo, "hi": hi, "p": p}
                if detail:
                    xs, ys, cs = [], [], []
                    for y in years:
                        za, xa, ya = a[y]
                        xb = b[y][1]
                        xs += pct_ranks([signs[cand] * v for v in xa])
                        ys += pct_ranks(ya)
                        cs += pct_ranks([signs["C0"] * v for v in xb])
                    cell["partial_given_c0"] = partial_rank(xs, ys, cs)
                res[cand].setdefault("vs_c0", {})[city] = cell
                ps.append(p)
            for cand, ph in zip(CANDS, holm(ps)):
                cell = res.get(cand, {}).get("vs_c0", {}).get(city)
                if cell:
                    cell["p_holm"] = ph
                    cell["beats"] = bool(cell["diff"] > 0 and cell["lo"] > 0 and ph < ALPHA)
        for cand in CANDS:
            if cand in res:
                n = sum(1 for c in res[cand].get("vs_c0", {}).values() if c and c.get("beats"))
                res[cand]["beats_c0"] = n >= 2
                res[cand]["cities_beating_c0"] = n
    return res


# ---------------------------------------------------------------- placebo and power
def shuffled(data, rng):
    out = {}
    for city, d in data.items():
        out[city] = {}
        for y, (zs, x, yy) in d.items():
            x2 = list(x)
            rng.shuffle(x2)
            out[city][y] = (zs, x2, yy)
    return out


def placebo(disc, conf, c3rules, runs, rng, log):
    """Whole procedure on candidates shuffled within city-origin: discovery sign and C3 rule re-chosen each run.

    disc/conf hold C0-C2; c3rules = {"A": (disc, conf), "B": (disc, conf)}."""
    fp = Counter()
    for r in range(runs):
        d2 = {c: shuffled(disc[c], rng) for c in ("C0", "C1", "C2")}
        c2 = {c: shuffled(conf[c], rng) for c in ("C0", "C1", "C2")}
        signs = {c: discovery_sign(d2[c])[0] for c in d2}
        best = None
        for rl, (dd, cc) in c3rules.items():
            sg, m, _ = discovery_sign(shuffled(dd, rng))
            if best is None or abs(m) > best[0]:
                best = (abs(m), sg, cc)
        signs["C3"], c2["C3"] = best[1], shuffled(best[2], rng)
        res = evaluate(c2, signs, PLACEBO_BOOT, rng, detail=False)
        anyp = False
        for c in ("C0",) + CANDS:
            if res[c]["signal"]:
                fp[c] += 1
                anyp = anyp or c != "C0"
        fp["any_C1_C3"] += anyp
        if (r + 1) % 50 == 0:
            log(f"  placebo {r + 1}/{runs}: {dict(fp)}")
    return {k: v / runs for k, v in fp.items()} | {"runs": runs}


def power(ns_by_city, rng, log, grid=None):
    """Smallest true rank correlation passing the per-city bar in 2+ cities in 80% of simulated runs."""
    grid = grid or [round(0.05 + 0.025 * i, 3) for i in range(15)]
    curve = {}
    for rho in grid:
        r = 2 * math.sin(math.pi * rho / 6)   # Pearson of normals with this Spearman
        ok = 0
        for _ in range(POWER_RUNS):
            passes = 0
            for city, ns in ns_by_city.items():
                sums = []
                for n in ns:
                    x = [rng.gauss(0, 1) for _ in range(n)]
                    y = [r * a + math.sqrt(1 - r * r) * rng.gauss(0, 1) for a in x]
                    sums.append(summarize(x, y))
                est = pooled_rho(sums)
                draws, _, _ = boot_origins(sums, POWER_BOOT, rng)
                lo, hi, p = ci_p(draws)
                if est is not None and est >= BAR_RHO and lo > 0 and p < ALPHA / 3:
                    passes += 1
            ok += passes >= 2
        curve[rho] = ok / POWER_RUNS
        log(f"  power rho {rho}: {curve[rho]:.2f}")
    mde = next((rho for rho in grid if curve[rho] >= 0.8), None)
    return {"curve": curve, "min_rho_80": mde}


def fisher_mde(n):
    """Smallest correlation detected 80% of the time, two-sided 0.05, Fisher z."""
    if n <= 4:
        return None
    return math.tanh((1.96 + 0.8416) / math.sqrt(n - 3))


# ---------------------------------------------------------------- areas
def to_area(values, weights, min_cover=0.5):
    """Sales-weighted mean of ZIP values for one area (engine rent_for rule: 50%+ of sales in ZIPs with a value)."""
    total = sum(weights.values())
    have = {z: n for z, n in weights.items() if z in values}
    w = sum(have.values())
    if not total or w / total < min_cover:
        return None
    return sum(values[z] * n for z, n in have.items()) / w


def area_next_door(medians, cents, rule):
    pts = {k: cents[k] for k in medians if k in cents}
    out = {}
    for k, nbs in neighbour_sets(pts, rule).items():
        g = sum(math.log(medians[n]) for n in nbs) / len(nbs)
        out[k] = 100 * (math.exp(math.log(medians[k]) - g) - 1)
    return out


def area_centroids(prep_c):
    return {k: (a["lat"], a["lon"]) for k, a in prep_c["areas"].items() if a["lat"] is not None}


def c3_area_check(mk, preps, rule, sign, rng):
    """C3 on area median sale prices (Dec 2019-2024), outcome = the ZIP-index relative outcome mapped to the area."""
    out = {}
    for city in CITIES:
        pc = preps[city]
        cents = area_centroids(pc)
        sums, years = [], []
        for y in range(2019, 2025):
            d = pc["dec"].get(str(y))
            if not d:
                continue
            med = {k: c["median"] for k, c in d.items() if c["n"] >= AREA_MIN_SALES and c["median"]}
            sig = area_next_door(med, cents, rule)
            res, _ = mk.outcome(city, dec(y))
            ks = [k for k in sig if to_area(res, d[k]["zips"]) is not None]
            if len(ks) < MIN_POINTS:
                continue
            sums.append(summarize([sign * sig[k] for k in ks], [to_area(res, d[k]["zips"]) for k in ks]))
            years.append(y)
        if not sums:
            out[city] = None
            continue
        draws, fifths, _ = boot_origins(sums, BOOT, rng)
        lo, hi, p = ci_p(draws)
        rho = pooled_rho(sums)
        out[city] = {"rho": rho, "lo": lo, "hi": hi, "p": p, "origins": years, "areas_per_origin": [s[0] for s in sums],
                     "fifth": mean_fifth(sums), "per_origin": {y: r3(origin_rho(s)) for y, s in zip(years, sums)},
                     "meets_bar_nominal": bool(rho is not None and rho >= BAR_RHO and lo > 0 and p < ALPHA)}
    return out


def same_home_check(mk, preps, signs, rule, rng, reps=BOOT):
    """Site's own same-home index as the outcome (areas with a same-home index; low power).

    Origins T = E - 12k. Signal at month T mapped to areas (weights: sales in the 12 months to T); C3area uses area
    median sale prices over those 12 months. 'after': window ending T+12 -> T+24; 'overlap': T -> T+12.
    Interval: areas resampled within origin."""
    out = {}
    for city in CITIES:
        pc = preps[city]
        E, nwin = mi(pc["E"]), pc["nwin"]
        cents = area_centroids(pc)
        lvl = pc["level"]
        cityres = {}
        for cand in ("C0", "C1", "C2", "C3", "C3area"):
            for kind in ("after", "overlap"):
                origins, meta = [], []
                for k in range(1 if kind == "overlap" else 2, nwin):
                    T = E - 12 * k
                    if cand == "C3area":
                        d = pc["ewin_med"].get(str(k), {})
                        med = {a: c["median"] for a, c in d.items() if c["n"] >= AREA_MIN_SALES and c["median"]}
                        av = area_next_door(med, cents, rule)
                        sg = signs["C3"]
                    else:
                        zv = mk.signal(cand, city, T, WIN, rule)
                        av = {a: to_area(zv, wts) for a, wts in pc["ewin"].get(str(k), {}).items()}
                        av = {a: v for a, v in av.items() if v is not None}
                        sg = signs[cand]
                    xs, ys = [], []
                    for a, v in av.items():
                        L = lvl.get(a)
                        if not L:
                            continue
                        y1, y0 = (L[k - 2], L[k - 1]) if kind == "after" else (L[k - 1], L[k])
                        if y1 is None or y0 is None:
                            continue
                        xs.append(sg * v)
                        ys.append(100 * (y1 - y0))
                    if len(xs) >= MIN_POINTS:
                        origins.append((xs, ys))
                        meta.append((mname(T), len(xs)))
                if not origins:
                    cityres[f"{cand}_{kind}"] = None
                    continue
                rho = pooled_rho([summarize(x, y) for x, y in origins])
                draws = []
                for _ in range(reps):
                    sums = []
                    for x, y in origins:
                        pick = [rng.randrange(len(x)) for _ in x]
                        sums.append(summarize([x[i] for i in pick], [y[i] for i in pick]))
                    draws.append(pooled_rho(sums))
                lo, hi, pv = ci_p(draws)
                n = sum(m[1] for m in meta)
                cityres[f"{cand}_{kind}"] = {"rho": r3(rho), "lo": r3(lo), "hi": r3(hi), "p": r3(pv), "origins": meta,
                                             "n": n, "mde80": r3(fisher_mde(n))}
        out[city] = cityres
    return out


def site_mapping(mk, preps, rule, listings_month=None):
    """Latest-month candidates mapped to published areas: how many distinct values, how many rest on one ZIP."""
    t = max(max(s) for s in mk.P.values())
    out = {"month": mname(t)}
    for city in CITIES:
        pc = preps[city]
        weights = pc["ewin"].get("0", {})
        cr = {}
        # three-sign C2 (descriptive only): months of supply from the listing lookup
        act = {}
        with gzip.open(os.path.join(STORE, "_lookups", f"{city}_listings.csv.gz"), "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("active"):
                    act[r["key"].zfill(5)] = (float(r["active"]), r["month"])
        mos = {z: a / (pc["zip_sales12"][z] / 12) for z, (a, m) in act.items() if pc["zip_sales12"].get(z, 0) >= 12}
        dp = {z: mk.change(mk.P, z, t, 12) for z in mk.zips[city]}
        dr = {z: mk.change(mk.R, z, t, 12) for z in mk.zips[city]}
        mp = median([v for v in dp.values() if v is not None])
        mr = median([v for v in dr.values() if v is not None])
        ms = median([mos[z] for z in mk.zips[city] if z in mos])
        three = {z: int(dp[z] > mp) + int(dr[z] > mr) + int(mos[z] < ms) for z in mk.zips[city]
                 if dp.get(z) is not None and dr.get(z) is not None and z in mos}
        cands = {"C0": mk.signal("C0", city, t), "C1": mk.signal("C1", city, t), "C2": mk.signal("C2", city, t),
                 "C3": mk.signal("C3", city, t, rule=rule), "C2_three_sign": three}
        for name, zv in cands.items():
            vals, single = {}, 0
            used = set()
            for a, wts in weights.items():
                v = to_area(zv, wts)
                if v is None:
                    continue
                vals[a] = round(v) if name.startswith("C2") else round(v)
                have = {z: n for z, n in wts.items() if z in zv}
                top = max(have.values()) / sum(have.values())
                single += top >= 0.8
                used |= set(have)
            per_zip = Counter()
            for a, wts in weights.items():
                if a in vals:
                    per_zip[max(wts, key=wts.get)] += 1
            cr[name] = {"zips_with_value": len(zv), "areas_published": len(pc["areas"]), "areas_with_value": len(vals),
                        "distinct_values": len(set(vals.values())), "areas_mostly_one_zip": single,
                        "zips_used": len(used),
                        "median_areas_per_main_zip": median(list(per_zip.values())) if per_zip else None,
                        "zip_distribution": dict(Counter(zv.values())) if name.startswith("C2") else None}
        cr["listing_month"] = sorted({m for _, m in act.values()})[-1:] if act else None
        out[city] = cr
    return out


# ---------------------------------------------------------------- main run
def run(log):
    rng = random.Random(SEED)
    zhvi = load_zillow(os.path.join(RAW, "zhvi_zip_3cities.csv.gz"))
    zori = load_zillow(os.path.join(RAW, "zori_zip_3cities.csv.gz"))
    preps = {}
    for city in CITIES:
        with open(os.path.join(OUT, f"prep_{city}.json"), encoding="utf-8") as f:
            preps[city] = json.load(f)
    cents = {}
    for city in CITIES:
        for z, (la, lo, n) in preps[city]["centroids"].items():
            if n >= MIN_CENTROID_SALES and z in zhvi and zhvi[z][0] == city:
                cents[z] = (la, lo)
    mk = Market(zhvi, zori, cents)
    facts = {c: {"zhvi_zips": sum(1 for v in zhvi.values() if v[0] == c), "zori_zips": sum(1 for v in zori.values() if v[0] == c),
                 "with_centroid": sum(1 for z in cents if zhvi[z][0] == c)} for c in CITIES}
    short = {z for z, (c, s) in zhvi.items() if short_history(s, mi(SHORT_START))}
    short |= {z for z, (c, s) in zori.items() if short_history(s, None)}
    for c in CITIES:
        facts[c]["short_history"] = sum(1 for z in short if (zhvi.get(z) or zori.get(z))[0] == c)
    log(f"facts {facts}")
    results = {"facts": facts, "E": {c: preps[c]["E"] for c in CITIES}}

    # ---- discovery: direction per candidate, C3 neighbour rule
    disc = {c: collect(mk, c, DISC_YEARS) for c in ("C0", "C1", "C2", "C3")}
    disc_b = collect(mk, "C3", DISC_YEARS, rule="B")
    signs, dinfo = {}, {}
    for c, d in disc.items():
        s, m, rhos = discovery_sign(d)
        signs[c] = s
        dinfo[c] = {"sign": s, "mean_rho": r3(m), "city_rho": [r3(r) for r in rhos],
                    "origins": {city: sorted(d[city]) for city in CITIES}}
    sb, mb, rb = discovery_sign(disc_b)
    dinfo["C3_ruleB"] = {"sign": sb, "mean_rho": r3(mb), "city_rho": [r3(r) for r in rb]}
    rule = "B" if abs(mb) > abs(dinfo["C3"]["mean_rho"]) else "A"
    alt = "A" if rule == "B" else "B"
    if rule == "B":
        signs["C3"] = sb
    results["discovery"] = dinfo
    results["c3_rule"] = rule
    log(f"discovery {json.dumps(dinfo)}; C3 rule {rule}")

    # ---- confirmation (verdict)
    conf = {c: collect(mk, c, CONF_YEARS, rule=rule if c == "C3" else "A") for c in ("C0", "C1", "C2", "C3")}
    main = evaluate(conf, signs, BOOT, rng)
    results["confirmation"] = main
    log("confirmation " + json.dumps({c: {"signal": main[c]["signal"], "beats": main[c].get("beats_c0"),
                                          "rho": {k: r3(v["rho"]) if v else None for k, v in main[c]["cities"].items()}}
                                      for c in main}))

    # ---- robustness (direction from primary discovery)
    variants = {"gap0": {"g": 0}, "window6": {"w": 6}, "window24": {"w": 24}, "exclude_short": {"exclude": True},
                "c3_other_rule": {"rule": alt}}
    rob = {}
    for name, v in variants.items():
        m2 = Market(zhvi, zori, cents, exclude=short) if v.get("exclude") else mk
        cv = {}
        for c in ("C0", "C1", "C2", "C3"):
            if name in ("window6", "window24") and c == "C3":
                cv[c] = conf[c]   # C3 has no window
                continue
            if name == "c3_other_rule" and c != "C3":
                cv[c] = conf[c]
                continue
            cv[c] = collect(m2, c, CONF_YEARS, w=v.get("w", WIN), g=v.get("g", GAP),
                            rule=v.get("rule", rule) if c == "C3" else "A")
        r = evaluate(cv, signs, BOOT, rng, detail=False)
        rob[name] = {c: {"signal": r[c]["signal"], "beats_c0": r[c].get("beats_c0"),
                         "rho": {k: r3(x["rho"]) if x else None for k, x in r[c]["cities"].items()},
                         "lo": {k: r3(x["lo"]) if x else None for k, x in r[c]["cities"].items()}} for c in r}
        log(f"robust {name}: " + json.dumps({c: (rob[name][c]["signal"], rob[name][c]["beats_c0"], rob[name][c]["rho"]) for c in r}))
    results["robustness"] = rob
    for c in ("C0",) + CANDS:
        flips = [n for n in rob if rob[n][c]["signal"] != main[c]["signal"]
                 or (c != "C0" and rob[n][c]["beats_c0"] != main[c].get("beats_c0"))]
        main[c]["robust"] = not flips
        main[c]["flips_in"] = flips

    # ---- 24-month outcome (descriptive)
    h24 = {}
    for label, yrs in (("odd", (2017, 2019, 2021, 2023)), ("even", (2018, 2020, 2022))):
        cv = {c: collect(mk, c, yrs, h=24, rule=rule if c == "C3" else "A") for c in ("C0", "C1", "C2", "C3")}
        r = evaluate(cv, signs, BOOT, rng, detail=True)
        h24[label] = {c: {k: ({"rho": r3(x["rho"]), "lo": r3(x["lo"]), "hi": r3(x["hi"]), "fifth": r3(x.get("fifth"))}
                              if x else None) for k, x in r[c]["cities"].items()} for c in r}
    results["outcome24"] = h24

    # ---- turns: per-origin rho over all origins, with the city's median ZIP change
    turns = {}
    for c in ("C0", "C1", "C2", "C3"):
        allyrs = collect(mk, c, range(2001, 2025), rule=rule if c == "C3" else "A")
        turns[c] = {}
        for city in CITIES:
            rows = []
            for y, (zs, x, yy) in sorted(allyrs[city].items()):
                _, cm = mk.outcome(city, dec(y))
                rows.append({"year": y, "rho": r3(signs[c] * origin_rho(summarize(x, yy))), "city_change": r3(cm),
                             "down": cm is not None and cm < 0})
            turns[c][city] = rows
    results["turns"] = turns

    # ---- C3 on area median sale prices, same-home cross-check, site mapping
    results["c3_area"] = c3_area_check(mk, preps, rule, signs["C3"], rng)
    log("c3_area " + json.dumps({k: (r3(v["rho"]), r3(v["lo"]), r3(v["hi"])) if v else None for k, v in results["c3_area"].items()}))
    results["same_home"] = same_home_check(mk, preps, signs, rule, rng)
    log("same_home " + json.dumps({c: {k: (v["rho"], v["n"]) if v else None for k, v in d.items()} for c, d in results["same_home"].items()}))
    results["site"] = site_mapping(mk, preps, rule)

    # ---- placebo and power
    conf_other = collect(mk, "C3", CONF_YEARS, rule=alt)
    c3rules = {"A": (disc["C3"], conf["C3"] if rule == "A" else conf_other),
               "B": (disc_b, conf["C3"] if rule == "B" else conf_other)}
    results["placebo"] = placebo(disc, conf, c3rules, PLACEBO_RUNS, rng, log)
    ns = {city: [len(conf["C0"][city][y][0]) for y in sorted(conf["C0"][city])] for city in CITIES}
    results["power"] = power(ns, rng, log)
    results["power"]["zips_per_origin"] = ns
    with open(os.path.join(OUT, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1, default=str)
    write_summary(results)
    log("done")


def write_summary(R):
    L = []
    p = L.append
    p(f"Combined short-term signals — results (seed {SEED}); E per city {R['E']}")
    p(f"Facts: {R['facts']}")
    p(f"C3 neighbour rule chosen in discovery: {R['c3_rule']}  (A = 5 nearest, B = within 4 km)")
    p("Discovery (pre-2017): " + "; ".join(f"{c}: sign {d['sign']:+d}, mean rho {d['mean_rho']}, cities {d['city_rho']}"
                                         for c, d in R["discovery"].items()))
    p("")
    for c, rc in R["confirmation"].items():
        p(f"== {c} (direction {rc['sign']:+d}): SIGNAL {'PASS' if rc['signal'] else 'fail'}; cities passing "
          f"{rc['cities_passing']}; robust {rc.get('robust')} {rc.get('flips_in')}"
          + (f"; beats C0: {rc.get('beats_c0')} ({rc.get('cities_beating_c0')} cities)" if c != "C0" else ""))
        for city, x in rc["cities"].items():
            if not x:
                p(f"   {city}: no data")
                continue
            p(f"   {city}: rho {r3(x['rho'])} [{r3(x['lo'])}, {r3(x['hi'])}] p {r3(x['p'])} holm {r3(x.get('p_holm'))}"
              f" pass {x.get('pass')}; t-interval [{r3(x.get('t_lo'))}, {r3(x.get('t_hi'))}]; origins {x['origins']}, "
              f"points {x['points']}; top-bottom fifth {r3(x.get('fifth'))} pp [{r3(x.get('fifth_lo'))}, {r3(x.get('fifth_hi'))}]")
            p(f"      per origin {x.get('per_origin')}")
        p(f"   sub-periods (pooled cities): { {k: r3(v) for k, v in rc['subperiods'].items()} }")
        for city, v in (rc.get("vs_c0") or {}).items():
            if v:
                p(f"   vs C0 {city}: cand {r3(v['rho_cand'])} vs C0 {r3(v['rho_c0'])}: diff {r3(v['diff'])} "
                  f"[{r3(v['lo'])}, {r3(v['hi'])}] holm {r3(v.get('p_holm'))} beats {v.get('beats')}; "
                  f"partial given C0 {r3(v.get('partial_given_c0'))}")
    p("")
    p("Robustness:")
    for n, d in R["robustness"].items():
        p(f"  {n}: " + "; ".join(f"{c} signal {v['signal']} beats {v['beats_c0']} rho {v['rho']}" for c, v in d.items()))
    p("")
    p("24-month outcome (descriptive):")
    for lab, d in R["outcome24"].items():
        p(f"  origins {lab}: " + "; ".join(f"{c} {v}" for c, v in d.items()))
    p("")
    p("Turns (oriented per-origin rho; * = city's median ZIP fell over the outcome window):")
    for c, d in R["turns"].items():
        for city, rows in d.items():
            p(f"  {c} {city}: " + " ".join(f"{r['year']}{'*' if r['down'] else ''}:{r['rho']}" for r in rows))
    p("")
    p("C3 on area median sale prices (outcome: ZIP index mapped to areas), nominal bar:")
    for city, v in R["c3_area"].items():
        p(f"  {city}: {None if not v else {k: (r3(x) if isinstance(x, float) else x) for k, x in v.items()}}")
    p("")
    p("Same-home cross-check (oriented; 'after' = strictly after the signal, 'overlap' shares the signal window):")
    for city, d in R["same_home"].items():
        for k, v in d.items():
            p(f"  {city} {k}: {v}")
    p("")
    p(f"Site mapping ({R['site']['month']}):")
    for city in CITIES:
        for k, v in R["site"][city].items():
            p(f"  {city} {k}: {v}")
    p("")
    p(f"Placebo false-pass rates: {R['placebo']}")
    p(f"Power: smallest true rho detected 80%: {R['power']['min_rho_80']}; curve {R['power']['curve']}; "
      f"ZIPs per origin {R['power']['zips_per_origin']}")
    with open(os.path.join(OUT, "summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prep", "run"])
    ap.add_argument("--city")
    a = ap.parse_args(argv)

    def log(msg):
        print(msg, flush=True)

    if a.cmd == "prep":
        for c in ([a.city] if a.city else CITIES):
            prep(c, log)
    else:
        run(log)


if __name__ == "__main__":
    main()
