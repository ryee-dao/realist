#!/usr/bin/env python3
"""Short-term area signal audit: months of supply (S), renovation permits (P), major-development permits (PM) and flip
share (F), checked for noise, timeliness, the blind-spot claim and the lead claim, per the pre-registration in
<out>/preregistration.md (written before any result).

    python3 tools/short_term.py --city philadelphia      # one city at a time (memory)
    python3 tools/short_term.py --summary                # combine the per-city results into summary.txt

Audit only. Reads store/ (sales and lookups) and web/public/data/<city>/areas.json read-only, and the permit rows
fetched by tools/short_term_fetch.py into <out>/raw. Writes only to --out. Standard library only; memory is kept small
by holding each sale as a short tuple.
"""
import argparse
import bisect
import csv
import datetime as dt
import gzip
import json
import math
import os
import random
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine import stats  # noqa: E402
from engine.analytics import last_complete_month, _unit  # noqa: E402
from engine.geo import Locator  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/short-term"
SEED = 20261130
SPLITS = 200
BOOT = 2000
PLACEBO = 1000
MIN_RES = 2000
RS_MIN_PAIRS, RS_MIN_HALF = 100, 25
RS_MAX_LOG_RATE = math.log(1.4)
MIN_MEDIAN_SALES = 10
FLIP_MIN_DAYS, FLIP_MAX_DAYS = 30, 730
FIRM = 0.7
BAR_SPLIT, BAR_FIRM, BAR_PERIOD, STATIC = 0.80, 0.50, 0.50, 0.95
BAR_RHO = 0.20
COOP = "Co-op"
# first month of consistent permit data, per city (pre-registration)
PERMIT_START = {"philadelphia": "2020-01", "nyc": "2022-01", "chicago": "2018-01"}
FLIP_START = "2021-01"
SALES_START = "2019-01"
COST_YEAR = {"nyc": "2022", "chicago": "2019"}
CANDS = ("S", "P", "PM", "F")


# ---------------------------------------------------------------- small helpers
def mi(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def mname(i):
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def dayno(date):
    return dt.date(int(date[:4]), int(date[5:7]), int(date[8:10])).toordinal()


def median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def spearman(x, y):
    return pearson(ranks(x), ranks(y))


def residuals(y, controls):
    """OLS residuals of y on [1, controls...] (controls: list of columns)."""
    n = len(y)
    cols = [[1.0] * n] + [list(c) for c in controls]
    k = len(cols)
    xtx = [[sum(cols[a][i] * cols[b][i] for i in range(n)) for b in range(k)] for a in range(k)]
    xty = [sum(cols[a][i] * y[i] for i in range(n)) for a in range(k)]
    beta = stats.solve(xtx, xty)
    if beta is None:
        return None
    return [y[i] - sum(beta[a] * cols[a][i] for a in range(k)) for i in range(n)]


def partial_spearman(x, y, controls):
    if not controls:
        return spearman(x, y)
    rc = [ranks(c) for c in controls]
    ex, ey = residuals(ranks(x), rc), residuals(ranks(y), rc)
    if ex is None or ey is None:
        return None
    return pearson(ex, ey)


def boot_ci(x, y, controls, rng, reps=BOOT):
    n = len(x)
    vals = []
    for _ in range(reps):
        idx = [rng.randrange(n) for _ in range(n)]
        v = partial_spearman([x[i] for i in idx], [y[i] for i in idx], [[c[i] for i in idx] for c in controls])
        if v is not None:
            vals.append(v)
    vals.sort()
    if len(vals) < reps // 2:
        return None, None
    return round(vals[int(0.025 * len(vals))], 3), round(vals[min(len(vals) - 1, int(0.975 * len(vals)))], 3)


def binom_half(n, rng):
    """Number of n events falling in one random half (each event independently)."""
    if n <= 0:
        return 0
    if n < 60:
        return sum(1 for _ in range(n) if rng.random() < 0.5)
    return max(0, min(n, int(round(rng.gauss(n / 2, math.sqrt(n) / 2)))))


def fisher_ci(r, n, k):
    """95% Fisher-z interval for a (partial) correlation with k controls."""
    if r is None or n - k - 3 <= 0:
        return None, None
    z, se = math.atanh(max(-0.999999, min(0.999999, r))), 1 / math.sqrt(n - k - 3)
    return math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def power_min_rho(ns, k=2, bar=BAR_RHO):
    """Smallest true correlation detected 80% of the time when every cut-off (sizes ns) must show |r| >= bar with a
    95% interval excluding 0 (Fisher z, independent cut-offs)."""
    for step in range(1, 100):
        rho = step / 100
        p = 1.0
        for n in ns:
            se = 1 / math.sqrt(max(1, n - k - 3))
            need = max(math.atanh(bar), 1.96 * se)
            p *= 1 - norm_cdf((need - math.atanh(rho)) / se)
        if p >= 0.8:
            return rho
    return None


def r3(v):
    return None if v is None else round(v, 3)


# ---------------------------------------------------------------- loading
def load_areas(city):
    with open(os.path.join(ROOT, "web/public/data", city, "areas.json"), encoding="utf-8") as f:
        d = json.load(f)
    return d["through"], {a["key"]: {"residents": a.get("residents"), "name": a.get("name")} for a in d["areas"]}


def store_files(store, city):
    base = os.path.join(store, city)
    out = []
    for y in sorted(os.listdir(base)):
        if y.isdigit():
            for f in sorted(os.listdir(os.path.join(base, y))):
                if f.endswith(".csv.gz"):
                    out.append(os.path.join(base, y, f))
    return out


def load_sales(store, city, log):
    """Sales as tuples (day, month index, price, parcel, area key, zip, type, unit), engine area rules, NYC hand-over
    rules (sources.nyc.prepare_rows) applied."""
    intern = {}

    def I(s):
        return intern.setdefault(s, s)

    nb = None
    if city == "philadelphia":
        nb = {}
        with gzip.open(os.path.join(store, "_lookups", "philadelphia_neighborhood.csv.gz"), "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                nb[r["key"]] = I(r["area"])
        locator, point_cache = None, {}
    seen, rows = set(), []
    for path in reversed(store_files(store, city)):
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                if city == "philadelphia":
                    area = nb.get(r["parcel"]) if r["parcel"] else None
                    if area is None and r["lat"]:
                        pt = (r["lat"], r["lon"])
                        if pt not in point_cache:
                            locator = locator or Locator(os.path.join(store, "_lookups", "philadelphia_boundaries.geojson"), "MAPNAME")
                            point_cache[pt] = I(locator.find(float(r["lat"]), float(r["lon"])) or "")
                        area = point_cache[pt]
                    key = I(f"{area}|") if area else ""
                else:
                    key = I(f"{r['area']}|{r['group']}") if r["area"] else ""
                acris = r["id"].startswith("acris-")
                rows.append((r["date"], int(r["price"]), r["parcel"], key, I(r["zip"]), I(r["type"]),
                             I(_unit(r["address"])) if r["parcel"] else "", acris))
    del seen
    if city == "nyc":
        reach = max((r[0] for r in rows if not r[7]), default="")
        groups = {}
        for r in rows:
            if r[2] and not r[7]:
                g = (r[2].rsplit("-", 1)[0], r[0], r[1])
                p = groups.get(g)
                groups[g] = r[2] if p is None or p == r[2] else "*"
        before = len(rows)
        rows = [r for r in rows if not ((r[7] and r[0] <= reach) or
                                        (not r[7] and r[2] and groups.get((r[2].rsplit("-", 1)[0], r[0], r[1])) == "*"))]
        del groups
        log(f"  NYC hand-over rules left out {before - len(rows):,} rows")
    out = [(dayno(r[0]), mi(r[0][:7]), r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows]
    del rows
    out.sort()
    return out


def sale_flags(sales):
    """Per sale index: (eligible for flip counting, backward flip) and forward-flip purchase records.

    A same-price re-record within 3 months is one sale (the later copy is dropped: not eligible). Parcels with more than
    5 clean sales or sales naming different units are not eligible. Co-ops are not eligible (the parcel is a building)."""
    by_parcel = defaultdict(list)
    for i, s in enumerate(sales):
        if s[3] and s[6] != COOP:
            by_parcel[s[3]].append(i)
    eligible = bytearray(len(sales))
    flip = bytearray(len(sales))
    forward = []   # (purchase day, resale day)
    for idx in by_parcel.values():
        clean = []
        for i in idx:
            s = sales[i]
            if clean and s[2] == sales[clean[-1]][2] and s[1] - sales[clean[-1]][1] <= 3:
                continue
            clean.append(i)
        if len(clean) > 5 or len({sales[i][7] for i in clean}) > 1:
            continue
        for n, i in enumerate(clean):
            eligible[i] = 1
            if n:
                gap = sales[i][0] - sales[clean[n - 1]][0]
                if FLIP_MIN_DAYS <= gap <= FLIP_MAX_DAYS:
                    flip[i] = 1
                    forward.append((sales[clean[n - 1]][0], sales[i][0]))
    return eligible, flip, forward


def repeat_pairs(sales, end, first_month):
    """Engine repeat_pairs logic on tuples, 12-month periods aligned to `end`. Returns pairs (t1, t2, y, key), periods."""
    span = end - first_month + 1
    periods = span // 12 + (1 if span % 12 >= 6 else 0)
    by_parcel = defaultdict(list)
    for s in sales:
        if s[1] <= end and s[3] and s[6] != COOP:
            by_parcel[s[3]].append(s)
    pairs = []
    for ss in by_parcel.values():
        if len(ss) < 2:
            continue
        clean = []
        for s in ss:
            if clean and s[2] == clean[-1][2] and s[1] - clean[-1][1] <= 3:
                continue
            clean.append(s)
        if len(clean) < 2 or len(clean) > 5 or len({s[7] for s in clean}) > 1:
            continue
        if any(b[1] - a[1] < 6 for a, b in zip(clean, clean[1:])):
            continue
        for a, b in zip(clean, clean[1:]):
            gap = b[1] - a[1]
            if gap < 12:
                continue
            y = math.log(b[2] / a[2])
            if abs(y) / (gap / 12) > RS_MAX_LOG_RATE:
                continue
            t1, t2 = periods - 1 - (end - a[1]) // 12, periods - 1 - (end - b[1]) // 12
            if t1 < 0:
                continue
            pairs.append((t1, t2, y, b[4]))
    return pairs, periods


def load_permits(raw, city):
    path = os.path.join(raw, f"permits_{city}.csv.gz")
    if not os.path.exists(path):
        return None, None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with open(os.path.join(raw, f"permits_{city}.meta.json")) as f:
        meta = json.load(f)
    return rows, meta


def cost_of(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- the audit
def run_city(city, store, out, log):
    rng = random.Random(SEED)
    built_through, areas = load_areas(city)
    keys = sorted(areas)
    log(f"{city}: {len(keys)} published areas, built through {built_through}")
    sales = load_sales(store, city, log)
    log(f"  {len(sales):,} sales loaded")
    first_m, last_m = sales[0][1], sales[-1][1]
    months = [mname(i) for i in range(first_m, last_m + 1)]
    counts = [0] * len(months)
    for s in sales:
        counts[s[1] - first_m] += 1
    E = first_m + last_complete_month(months, counts)
    log(f"  last complete month E = {mname(E)} (built data: {built_through})")
    res = {"city": city, "E": mname(E), "built_through": built_through, "areas": len(keys), "sales": len(sales)}
    # sales completeness after E (timeliness of sales-based figures)
    res["months_after_E"] = [{"month": months[i], "count": counts[i],
                              "vs_year_before": round(counts[i] / counts[i - 12], 2) if i >= 12 and counts[i - 12] else None}
                             for i in range(E - first_m + 1, len(months))]
    sales_start = mi(SALES_START)

    def win(j):   # month-index bounds of W_j
        return E - 12 * j - 11, E - 12 * j

    nwin = (E - sales_start + 1) // 12   # full windows inside the sales history
    # ---- per area, per window: sales count, prices, flips
    eligible, flip, forward = sale_flags(sales)
    per = {k: [{"n": 0, "prices": [], "fn": 0, "ff": 0} for _ in range(nwin)] for k in keys}
    zip_sales_w0 = Counter()
    area_zips_w0 = {k: Counter() for k in keys}
    for i, s in enumerate(sales):
        j = (E - s[1]) // 12
        if s[1] > E or j >= nwin:
            continue
        if j == 0 and s[5]:
            zip_sales_w0[s[5]] += 1
        if s[4] not in per:
            continue
        cell = per[s[4]][j]
        cell["n"] += 1
        cell["prices"].append(s[2])
        if eligible[i]:
            cell["fn"] += 1
            cell["ff"] += flip[i]
        if j == 0 and s[5]:
            area_zips_w0[s[4]][s[5]] += 1
    # ---- forward-flip undercount (timeliness of the forward definition)
    fwd = []
    for y in range(2019, 2025):
        yend = dt.date(y, 12, 31).toordinal()
        if mi(f"{y + 2}-12") > E:
            break
        ev = [r for p, r in forward if dt.date(y, 1, 1).toordinal() <= p <= yend]
        vis = {}
        for k in (3, 6, 12):
            lim = dt.date(y + (12 + k - 1) // 12, (12 + k - 1) % 12 + 1, 28).toordinal()
            vis[f"{k}m"] = round(sum(1 for r in ev if r <= lim) / len(ev), 3) if ev else None
        fwd.append({"purchase_year": y, "eventual_flips": len(ev), **vis})
    res["forward_flip_visible"] = fwd
    del forward
    # ---- repeat-sales index per area, through E
    pairs, periods = repeat_pairs(sales, E, first_m)
    last = periods - 1
    by_area = defaultdict(list)
    for p in pairs:
        by_area[p[3]].append(p[:3])
    del pairs
    level = {}
    for k in keys:
        ps = by_area.get(k, [])
        if len(ps) < RS_MIN_PAIRS:
            continue
        lv, half = stats.repeat_sales_index(ps, periods)
        level[k] = [(math.log(lv[t]) if lv[t] and half[t] >= RS_MIN_HALF else None) for t in range(periods)]
    del by_area
    log(f"  same-home index for {len(level)} areas, {periods} periods")
    # the periods must be full windows: period t covers W_{last - t}; the oldest may be partial
    oldest_full = 1 if (E - first_m + 1) % 12 >= 6 else 0   # a kept part-year (6+ months) is period 0

    def L(k, j):   # log same-home level of W_j
        t = last - j
        if k not in level or t < oldest_full:
            return None
        return level[k][t]

    # ---- permits
    raw = os.path.join(out, "raw")
    prow, pmeta = load_permits(raw, city)
    permit = None
    if prow is not None:
        permit = permits_by_area(city, prow, pmeta, keys, sales, store, E, nwin, log)
        del prow
        res["permits"] = permit["info"]
    # ---- listings (months of supply, price-cut share)
    lst = listings(city, store, keys, area_zips_w0, zip_sales_w0, per, E, sales, rng, log)
    res["listings"] = lst["info"]

    # ---- candidate values per area per window
    def resid(k):
        return areas[k]["residents"] if (areas[k]["residents"] or 0) >= MIN_RES else None

    def val(c, k, j):
        if c == "F":
            if mi(FLIP_START) > win(j)[0]:
                return None
            fn = per[k][j]["fn"] if j < nwin else 0
            return 100 * per[k][j]["ff"] / fn if fn >= 20 else None
        if c in ("P", "PM"):
            if permit is None or resid(k) is None or win(j)[0] < mi(PERMIT_START[city]):
                return None
            cnt = permit["count"][c][k].get(j, 0)
            return math.log((cnt + 0.5) / resid(k) * 1000)
        if c == "S":
            return lst["mos"].get(k) if j == 0 else None
        return None

    cands = [c for c in CANDS if c != "PM" or permit is not None]
    if permit is None:
        cands = [c for c in cands if c not in ("P", "PM")]
    res["candidates"] = {}
    for c in cands:
        log(f"  candidate {c}")
        res["candidates"][c] = audit_candidate(c, city, keys, per, val, L, win, nwin, E, permit, lst, resid, rng, level)
    # ---- reported, not candidates: price-cut share and the change in homes sold
    res["price_cut"] = lst["cut_info"]
    res["sales_yoy"] = sales_yoy(keys, per, nwin, rng)
    # ---- overlap and traps
    res["overlap"] = overlap(city, keys, per, val, cands, lst, store, sales, E, rng)
    if permit is not None and "dollars" in permit:
        res["dollars"] = audit_dollars(keys, permit, resid, per, val, rng)
    return res


def permits_by_area(city, rows, meta, keys, sales, store, E, nwin, log):
    info = {"rows": len(rows), "newest": meta["newest"], "fetched": meta["fetched"]}
    keyset = set(keys)
    place = None
    if city == "philadelphia":
        loc = Locator(os.path.join(store, "_lookups", "philadelphia_boundaries.geojson"), "MAPNAME")
        cache = {}

        def place(r):
            if not r["lat"]:
                return None
            pt = (r["lat"], r["lon"])
            if pt not in cache:
                name = loc.find(float(r["lat"]), float(r["lon"]))
                cache[pt] = f"{name}|" if name else None
            return cache[pt]
    elif city == "nyc":
        blocks = defaultdict(Counter)
        for s in sales:
            if s[3] and s[4] and s[3].count("-") == 2:
                b, blk, _ = s[3].split("-")
                blocks[(b, blk.lstrip("0"))][s[4]] += 1
        bmap = {b: c.most_common(1)[0][0] for b, c in blocks.items()}
        del blocks

        def place(r):
            return bmap.get((r["boro"], (r["block"] or "").lstrip("0")))
    else:
        with open(os.path.join(store, "_lookups", "chicago_boundaries.geojson"), encoding="utf-8") as f:
            feats = json.load(f)["features"]
        low = {k.split("|")[0].lower(): k for k in keys}
        num = {str(int(ft["properties"]["area_numbe"])): low.get(ft["properties"]["community"].strip().lower()) for ft in feats}

        def place(r):
            a = (r["area"] or "").strip()
            return num.get(str(int(float(a)))) if a else None

    # P-major cost threshold from an earlier year (pre-registration A1)
    thr = None
    costs = None
    if city in COST_YEAR:
        yr = COST_YEAR[city]
        base_kinds = ("alt_res", "alt_other") if city == "nyc" else ("reno",)
        cs = sorted(c for c in (cost_of(r["cost"]) for r in rows if r["date"][:4] == yr and r["kind"] in base_kinds) if c is not None)
        thr = cs[int(0.8 * (len(cs) - 1))] if cs else None
        info["major_cost_threshold"] = {"year": yr, "p80": thr, "n": len(cs)}

    def cats(r):
        k = r["kind"]
        c = cost_of(r["cost"])
        if city == "philadelphia":
            return k == "reno", k in ("new", "comm_alt")
        if city == "nyc":
            p = k in ("alt_res", "altco_res", "bis_alt_res")
            m = k in ("new", "altco_res", "altco_other", "bis_new") or (k in ("alt_res", "alt_other") and c is not None and thr is not None and c >= thr)
            return p, m
        return k == "reno", k == "new" or (k == "reno" and c is not None and thr is not None and c >= thr)

    count = {"P": defaultdict(Counter), "PM": defaultdict(Counter)}
    dollars = defaultdict(lambda: defaultdict(list))
    monthly = Counter()
    unplaced = Counter()
    major_costs = []
    start = mi(PERMIT_START[city])
    for r in rows:
        m = mi(r["date"][:7])
        if m < start:
            continue
        p, mj = cats(r)
        if not (p or mj):
            continue
        if p:
            monthly[("P", m)] += 1
        if mj:
            monthly[("PM", m)] += 1
            major_costs.append(cost_of(r["cost"]))
        k = place(r)
        if k not in keyset:
            unplaced["P" if p else "PM"] += 1
            continue
        if m > E:
            continue
        j = (E - m) // 12
        if j >= nwin:
            continue
        if p:
            count["P"][k][j] += 1
        if mj:
            count["PM"][k][j] += 1
            if city in COST_YEAR:
                dollars[k][j].append(cost_of(r["cost"]) or 0.0)
    tot = Counter()
    for c in ("P", "PM"):
        for m_ in range(start, mi(info["newest"][:7]) + 1):
            tot[c] += monthly[(c, m_)]
    info["placed_share"] = {c: round(1 - unplaced[c] / max(1, tot[c]), 3) for c in ("P", "PM")}
    # completeness of the latest months against a year earlier (timeliness)
    nm = mi(info["newest"][:7])
    info["latest_months_vs_year_before"] = {c: [{"month": mname(m_), "ratio": round(monthly[(c, m_)] / monthly[(c, m_ - 12)], 2) if monthly[(c, m_ - 12)] else None}
                                                for m_ in range(nm - 3, nm + 1)] for c in ("P", "PM")}
    info["lag_days"] = (dt.date.fromisoformat(info["fetched"][:10]) - dt.date.fromisoformat(info["newest"][:10])).days
    yearly = Counter()
    for (c, m_), n in monthly.items():
        yearly[(c, mname(m_)[:4])] += n
    info["citywide_per_year"] = {c: {y: yearly[(c, y)] for y in sorted({y for (cc, y) in yearly if cc == c})} for c in ("P", "PM")}
    out = {"count": count, "info": info}
    if city in COST_YEAR:
        mc = [c for c in major_costs]
        miss = sum(1 for c in mc if c is None)
        low = sum(1 for c in mc if c is not None and c <= 1000)
        common = Counter(c for c in mc if c is not None).most_common(3)
        info["major_cost_quality"] = {"n": len(mc), "missing": miss, "le_1000": low,
                                      "bad_share": round((miss + low) / max(1, len(mc)), 3), "most_common_values": common}
        if (miss + low) / max(1, len(mc)) < 0.10:
            out["dollars"] = dollars
    return out


def listings(city, store, keys, area_zips, zip_sales, per, E, sales, rng, log):
    path = os.path.join(store, "_lookups", f"{city}_listings.csv.gz")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        zl = {r["key"]: r for r in csv.DictReader(f)}
    end = mi(next(iter(zl.values()))["month"])

    def series(z, field):
        vals = (zl[z].get(f"{field}_s") or "").split(";")
        return [float(v) if v not in ("", None) else None for v in vals]

    act = {z: series(z, "active") for z in zl}
    cut = {z: series(z, "cut") for z in zl}
    length = max(len(v) for v in act.values())
    lm = [end - length + 1 + i for i in range(length)]   # month index of each series point
    info = {"listing_months": [mname(lm[0]), mname(lm[-1])], "n_months": length, "zips": len(zl)}
    usable = [i for i, m in enumerate(lm) if m <= E]
    info["months_with_complete_sales"] = len(usable)

    def apportioned(k, idxs, counts_override=None):
        zips = area_zips[k]
        total = sum(zips.values())
        if not total:
            return None
        have = {z: n for z, n in zips.items() if z in act and all(act[z][i] is not None for i in idxs if i < len(act[z]))
                and len(act[z]) == length}
        if sum(have.values()) / total < 0.6:
            return None
        vals = []
        for i in idxs:
            v = 0.0
            for z, n in have.items():
                c = counts_override[(z, i)] if counts_override is not None else act[z][i]
                v += c * n / zip_sales[z]
            vals.append(v)
        return sum(vals) / len(vals)

    head = usable[-3:]
    mos, cutv = {}, {}
    for k in keys:
        a = apportioned(k, head)
        n12 = per[k][0]["n"]
        if a is not None and n12 >= 12:
            mos[k] = math.log(a / (n12 / 12))
        zips = area_zips[k]
        hv = {z: n for z, n in zips.items() if z in cut and len(cut[z]) == length and cut[z][usable[-1]] is not None}
        if zips and sum(hv.values()) / sum(zips.values()) >= 0.6:
            cutv[k] = sum(cut[z][usable[-1]] * n for z, n in hv.items()) / sum(hv.values()) * 100
    # quarters inside the listing months with complete sales, latest first
    blocks = []
    i = len(usable)
    while i >= 3:
        blocks.append(usable[i - 3:i])
        i -= 3
    qsales = {}
    for s in sales:
        if s[4] in per and lm[0] <= s[1] <= E:
            qsales[(s[4], s[1])] = qsales.get((s[4], s[1]), 0) + 1
    quarter_mos = []
    for b in blocks:
        q = {}
        for k in keys:
            a = apportioned(k, b)
            if a is None:
                continue
            ns = sum(qsales.get((k, lm[i]), 0) for i in b)
            q[k] = math.log(a / ((ns + 0.5) / 3))
        quarter_mos.append({"months": [mname(lm[b[0]]), mname(lm[b[-1]])], "values": q})
    quarter_cut = []
    for b in blocks:
        q = {}
        for k in keys:
            zips = area_zips[k]
            hv = {z: n for z, n in zips.items() if z in cut and len(cut[z]) == length and all(cut[z][i] is not None for i in b)}
            if zips and sum(hv.values()) / sum(zips.values()) >= 0.6:
                q[k] = sum(sum(cut[z][i] for i in b) / 3 * n for z, n in hv.items()) / sum(hv.values())
        quarter_cut.append(q)
    # ZIP sharing
    zip_areas = Counter()
    for k in keys:
        for z in area_zips[k]:
            if z in act:
                zip_areas[z] += 1
    main_zip_shared = 0
    n_with = 0
    for k in keys:
        if area_zips[k] and k in mos:
            n_with += 1
            z = area_zips[k].most_common(1)[0][0]
            if zip_areas[z] >= 3:
                main_zip_shared += 1
    info["zip_sharing"] = {"zips_used": len(zip_areas), "median_areas_per_zip": median(list(zip_areas.values())),
                           "max_areas_per_zip": max(zip_areas.values()) if zip_areas else None,
                           "areas_with_S": n_with, "areas_whose_main_zip_feeds_3plus_areas": main_zip_shared}

    # split-half: each sale and each listing at random to a half
    def split_values():
        h = [{}, {}]
        over = [{}, {}]
        for z in zl:
            if len(act[z]) != length:
                continue
            for i in head:
                c = act[z][i]
                if c is None:
                    continue
                c = int(round(c))
                a = binom_half(c, rng)
                over[0][(z, i)], over[1][(z, i)] = a, c - a
        for k in keys:
            n12 = per[k][0]["n"]
            a = binom_half(n12, rng)
            for side, ns in ((0, a), (1, n12 - a)):
                ap = apportioned(k, head, over[side]) if all((z, i) in over[side] or z not in act for z in area_zips[k] for i in head) else None
                if ap is not None and ns > 0 and ap > 0:
                    h[side][k] = math.log(ap / (ns / 12))
        return h

    cut_info = {"current": {k: round(v, 1) for k, v in cutv.items()},
                "quarter_stability": [r3(sp_common(quarter_cut[i], quarter_cut[i + 1])) for i in range(len(quarter_cut) - 1)]}
    return {"info": info, "mos": mos, "quarters": quarter_mos, "split": split_values, "cut": cutv, "cut_info": cut_info}


def sp_common(a, b):
    ks = [k for k in a if k in b and a[k] is not None and b[k] is not None]
    if len(ks) < 5:
        return None
    return spearman([a[k] for k in ks], [b[k] for k in ks])


def noise_block(full, halves_list):
    """Split-half Spearman (median over splits), Spearman-Brown version, firm share under the weight rule."""
    rs, sq = [], defaultdict(list)
    for h0, h1 in halves_list:
        ks = [k for k in full if k in h0 and k in h1]
        if len(ks) >= 5:
            r = spearman([h0[k] for k in ks], [h1[k] for k in ks])
            if r is not None:
                rs.append(r)
        for k in ks:
            sq[k].append((h0[k] - h1[k]) ** 2 / 4)
    ks = [k for k in full if sq.get(k)]
    if len(ks) < 5 or not rs:
        return None
    vals = [full[k] for k in ks]
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    noise2 = {k: sum(sq[k]) / len(sq[k]) for k in ks}
    real2 = max(1e-4, var - sum(noise2.values()) / len(ks))
    w = {k: real2 / (real2 + noise2[k]) for k in ks}
    r = median(rs)
    return {"areas": len(ks), "split_half_rho": r3(r), "split_half_rho_p10": r3(sorted(rs)[len(rs) // 10]),
            "spearman_brown": r3(2 * r / (1 + r)) if r > -1 else None,
            "firm_share": round(sum(1 for v in w.values() if v >= FIRM) / len(w), 3),
            "median_weight": r3(median(list(w.values()))), "real_sd": r3(math.sqrt(real2)),
            "median_noise_sd": r3(math.sqrt(median(list(noise2.values()))))}


def audit_candidate(c, city, keys, per, val, L, win, nwin, E, permit, lst, resid, rng, level):
    out = {}
    full = {k: v for k in keys if (v := val(c, k, 0)) is not None}
    out["areas_with_value"] = len(full)
    # ---- 1. noise
    halves = []
    for _ in range(SPLITS):
        h0, h1 = {}, {}
        if c == "S":
            h = lst["split"]()
            h0, h1 = h[0], h[1]
        else:
            for k in full:
                if c == "F":
                    n, f = per[k][0]["fn"], per[k][0]["ff"]
                    fa, na = binom_half(f, rng), binom_half(n - f, rng)
                    if fa + na >= 5 and (n - fa - na) >= 5:
                        h0[k], h1[k] = 100 * fa / (fa + na), 100 * (f - fa) / (n - fa - na)
                else:
                    cnt = permit["count"][c][k].get(0, 0)
                    a = binom_half(cnt, rng)
                    r = resid(k)
                    h0[k], h1[k] = math.log((a + 0.25) / (r / 2) * 1000), math.log((cnt - a + 0.25) / (r / 2) * 1000)
        halves.append((h0, h1))
    out["noise"] = noise_block(full, halves)
    # period-to-period
    if c == "S":
        q = lst["quarters"]
        out["period_stability"] = [{"later": q[i]["months"], "earlier": q[i + 1]["months"], "rho": r3(sp_common(q[i]["values"], q[i + 1]["values"]))}
                                   for i in range(len(q) - 1)]
    else:
        ps = []
        for j in range(nwin - 1):
            a = {k: v for k in keys if (v := val(c, k, j)) is not None}
            b = {k: v for k in keys if (v := val(c, k, j + 1)) is not None}
            if len(a) >= 5 and len(b) >= 5:
                ps.append({"later": mname(win(j)[1]), "earlier": mname(win(j + 1)[1]), "rho": r3(sp_common(a, b))})
        out["period_stability"] = ps
    rhos = [p["rho"] for p in out["period_stability"] if p["rho"] is not None]
    out["period_rho_median"] = r3(median(rhos)) if rhos else None
    nz = out["noise"]
    out["passes_noise"] = (nz is not None and rhos != [] and nz["split_half_rho"] >= BAR_SPLIT and nz["firm_share"] >= BAR_FIRM
                           and median(rhos) >= BAR_PERIOD)
    out["near_static"] = bool(rhos) and median(rhos) >= STATIC

    # ---- 3a. blind spot
    def medlog(k, j):
        p = per[k][j]["prices"] if j < nwin else []
        return math.log(median(p)) if len(p) >= MIN_MEDIAN_SALES else None

    def cand_mean(k, j0, j1):
        vs = [v for j in range(j0, j1 + 1) if (v := val(c, k, j)) is not None]
        if c in ("P", "PM"):   # mean of yearly rates on the raw scale, then log
            vs = [math.exp(v) for v in vs]
            return math.log(sum(vs) / len(vs)) if vs else None
        return sum(vs) / len(vs) if vs else None

    bs = []
    for horizon, cuts in ((5, [(1, "discovery"), (0, "confirmation")]), (1, [(3, "discovery"), (2, "discovery"), (1, "confirmation"), (0, "confirmation")])):
        for j, role in cuts:
            rows = []
            for k in keys:
                a, b = medlog(k, j), medlog(k, j + horizon)
                la, lb = L(k, j), L(k, j + horizon)
                if None in (a, b, la, lb):
                    continue
                cv = (val(c, k, 0) if j == 0 else None) if c == "S" else cand_mean(k, j, j + horizon - 1)
                if cv is None:
                    continue
                gap = (a - b) - (la - lb)
                rows.append((cv, gap, math.log(per[k][j]["n"])))
            entry = {"horizon_years": horizon, "cutoff": mname(win(j)[1]), "role": role, "n": len(rows)}
            if len(rows) >= 10:
                x = [r[0] for r in rows]
                g = [r[1] for r in rows]
                ag = [abs(v) for v in g]
                ls = [r[2] for r in rows]
                entry["rho_abs_gap"] = r3(spearman(x, ag))
                entry["rho_signed_gap"] = r3(spearman(x, g))
                entry["partial_abs_gap"] = r3(partial_spearman(x, ag, [ls]))
                entry["partial_abs_gap_ci"] = boot_ci(x, ag, [ls], rng)
                entry["partial_signed_gap"] = r3(partial_spearman(x, g, [ls]))
                entry["partial_signed_gap_ci"] = boot_ci(x, g, [ls], rng)
            bs.append(entry)
    out["blind_spot"] = bs
    conf5 = [e for e in bs if e["horizon_years"] == 5 and e["role"] == "confirmation"]
    out["passes_blind_spot"] = bool(conf5) and all(e.get("partial_abs_gap") is not None and e["partial_abs_gap"] >= BAR_RHO
                                                   and e["partial_abs_gap_ci"][0] is not None and e["partial_abs_gap_ci"][0] > 0 for e in conf5)
    out["blind_spot_out_of_time"] = c != "S"

    # ---- 3b. lead
    def lead_rows(j, horizon):
        rows = []
        for k in keys:
            cv = val(c, k, j)
            l0, lp = L(k, j), L(k, j + 1)
            if horizon == "post":
                l1, l2 = L(k, j - 1), L(k, j - 2)
                y = (l2 - l1) if None not in (l1, l2) else None
            else:
                lf = L(k, j - horizon)
                y = (lf - l0) if None not in (lf, l0) else None
            m0 = medlog(k, j)
            if None in (cv, l0, lp, y, m0):
                continue
            rows.append((cv, y, l0 - lp, m0))
        return rows

    lead = {}
    for horizon in (1, 2, "post"):
        need = 2 if horizon in (2, "post") else 1
        js = [j for j in range(need, nwin) if win(j + 1)[0] >= mi(SALES_START)]
        js = [j for j in js if len(lead_rows(j, horizon)) >= 10]
        conf, disc = js[:2], js[2:]
        entries = []
        for j in js:
            rows = lead_rows(j, horizon)
            x, y = [r[0] for r in rows], [r[1] for r in rows]
            ctr = [[r[2] for r in rows], [r[3] for r in rows]]
            rho = partial_spearman(x, y, ctr)
            entries.append({"cutoff": mname(win(j)[1]), "role": "confirmation" if j in conf else "discovery", "n": len(rows),
                            "partial_rho": r3(rho), "ci": boot_ci(x, y, ctr, rng), "raw_rho": r3(spearman(x, y))})
        key = {1: "next12", 2: "next24", "post": "strictly_after_12_to_24"}[horizon]
        lead[key] = {"cutoffs": entries}
        if horizon == 1 and len(conf) == 2:
            dsign = None
            dvals = [e["partial_rho"] for e in entries if e["role"] == "discovery" and e["partial_rho"] is not None]
            if dvals:
                dsign = 1 if sum(dvals) > 0 else -1
            ce = [e for e in entries if e["role"] == "confirmation"]
            signs = {1 if (e["partial_rho"] or 0) > 0 else -1 for e in ce}
            ok = all(e["partial_rho"] is not None and abs(e["partial_rho"]) >= BAR_RHO and e["ci"][0] is not None
                     and (e["ci"][0] > 0 or e["ci"][1] < 0) for e in ce) and len(signs) == 1 and (dsign is None or signs == {dsign})
            lead[key]["passes"] = ok
            lead[key]["sign_rule"] = "discovery sign" if dsign is not None else "same sign at both confirmations (no discovery cut-off)"
            # placebo: shuffled candidate through the same rule (Fisher-z intervals)
            prepared = []
            for j in conf + disc[:3]:
                rows = lead_rows(j, horizon)
                ctr = [ranks([r[2] for r in rows]), ranks([r[3] for r in rows])]
                ey = residuals(ranks([r[1] for r in rows]), ctr)
                prepared.append((j in conf, [r[0] for r in rows], ctr, ey))
            fp = 0
            prng = random.Random(SEED + 1)
            for _ in range(PLACEBO):
                cr, dr = [], []
                for is_conf, x, ctr, ey in prepared:
                    xs = x[:]
                    prng.shuffle(xs)
                    ex = residuals(ranks(xs), ctr)
                    r = pearson(ex, ey) if ex else None
                    (cr if is_conf else dr).append((r, len(x)))
                ds = (1 if sum(r for r, _ in dr if r is not None) > 0 else -1) if dr else None
                good = True
                sg = set()
                for r, n in cr:
                    lo, hi = fisher_ci(r, n, 2)
                    if r is None or abs(r) < BAR_RHO or not (lo > 0 or hi < 0):
                        good = False
                        break
                    sg.add(1 if r > 0 else -1)
                if good and len(sg) == 1 and (ds is None or sg == {ds}):
                    fp += 1
            lead[key]["placebo_false_positive_rate"] = round(fp / PLACEBO, 4)
            lead[key]["power_min_rho_80"] = power_min_rho([e["n"] for e in ce])
        elif horizon == 1:
            lead[key]["passes"] = None
            lead[key]["note"] = "not testable: fewer than two eligible confirmation cut-offs"
    out["lead"] = lead
    # ---- 2. timeliness verdict inputs are city-level (see results' permits/listings/months_after_E)
    return out


def sales_yoy(keys, per, nwin, rng):
    full = {k: math.log(per[k][0]["n"] / per[k][1]["n"]) for k in keys if per[k][0]["n"] >= 12 and per[k][1]["n"] >= 12}
    halves = []
    for _ in range(SPLITS):
        h0, h1 = {}, {}
        for k in full:
            a0, b0 = binom_half(per[k][0]["n"], rng), binom_half(per[k][1]["n"], rng)
            a1, b1 = per[k][0]["n"] - a0, per[k][1]["n"] - b0
            if min(a0, b0, a1, b1) > 0:
                h0[k], h1[k] = math.log(a0 / b0), math.log(a1 / b1)
        halves.append((h0, h1))
    prev = {k: math.log(per[k][1]["n"] / per[k][2]["n"]) for k in keys if nwin > 2 and per[k][1]["n"] >= 12 and per[k][2]["n"] >= 12}
    return {"noise": noise_block(full, halves), "period_rho": r3(sp_common(full, prev))}


def overlap(city, keys, per, val, cands, lst, store, sales, E, rng):
    out = {}
    n0 = {k: per[k][0]["n"] for k in keys}

    def g5(k):
        a, b = per[k][0]["prices"], per[k][5]["prices"] if len(per[k]) > 5 else []
        return math.log(median(a) / median(b)) if len(a) >= MIN_MEDIAN_SALES and len(b) >= MIN_MEDIAN_SALES else None

    growth = {k: v for k in keys if (v := g5(k)) is not None}
    cur = {c: {k: v for k in keys if (v := val(c, k, 0)) is not None} for c in cands}
    cur["price_cut"] = lst["cut"]
    for c, d in cur.items():
        out[c] = {"vs_homes_sold": r3(sp_common(d, n0)), "vs_growth5": r3(sp_common(d, growth))}
    pairs = {}
    names = list(cur)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pairs[f"{a}~{b}"] = r3(sp_common(cur[a], cur[b]))
    out["between"] = pairs
    if city == "philadelphia":
        rehab, rated = set(), set()
        with gzip.open(os.path.join(store, "_lookups", "philadelphia_characteristics.csv.gz"), "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["ic"] not in ("", "0"):
                    rated.add(r["key"])
                    if r["ic"] == "2":
                        rehab.add(r["key"])
        cnt = defaultdict(lambda: [0, 0])
        for s in sales:
            if E - 11 <= s[1] <= E and s[3] in rated and s[4]:
                cnt[s[4]][0] += 1
                cnt[s[4]][1] += s[3] in rehab
        share = {k: 100 * b / a for k, (a, b) in cnt.items() if a >= 20 and k in n0}
        out["rehab_share"] = {c: r3(sp_common(share, cur[c])) for c in cur}
        out["rehab_share_areas"] = len(share)
    return out


def audit_dollars(keys, permit, resid, per, val, rng):
    """Declared P-major dollars per resident per year (log), W0: noise and overlap with the count rate."""
    full, halves = {}, []
    for k in keys:
        r = resid(k)
        if r is None:
            continue
        full[k] = math.log((sum(permit["dollars"][k].get(0, [])) + 1000) / r)
    for _ in range(SPLITS):
        h0, h1 = {}, {}
        for k in full:
            a, b = 0.0, 0.0
            for v in permit["dollars"][k].get(0, []):
                if rng.random() < 0.5:
                    a += v
                else:
                    b += v
            r = resid(k) / 2
            h0[k], h1[k] = math.log((a + 500) / r), math.log((b + 500) / r)
        halves.append((h0, h1))
    pm = {k: v for k in keys if (v := val("PM", k, 0)) is not None}
    return {"noise": noise_block(full, halves), "vs_PM_count": r3(sp_common(full, pm))}


# ---------------------------------------------------------------- summary
def verdicts(res):
    lines = [f"== {res['city']}: E = {res['E']} (built {res['built_through']}), {res['areas']} areas, {res['sales']:,} sales"]
    li = res["listings"]
    lines.append(f"listings: {li['n_months']} months {li['listing_months']}, {li['months_with_complete_sales']} with complete sales; "
                 f"ZIP sharing {li['zip_sharing']}")
    if "permits" in res:
        p = res["permits"]
        lines.append(f"permits: {p['rows']:,} rows, newest {p['newest']}, lag {p['lag_days']} d, placed {p['placed_share']}, "
                     f"per year {p['citywide_per_year']}")
        lines.append(f"  latest months vs a year before: {p['latest_months_vs_year_before']}")
        if "major_cost_threshold" in p:
            lines.append(f"  P-major cost threshold {p['major_cost_threshold']}, cost quality {p.get('major_cost_quality')}")
    lines.append(f"sales months after E: {res['months_after_E']}")
    lines.append(f"forward-flip visibility: {res['forward_flip_visible']}")
    for c, d in res["candidates"].items():
        nz = d["noise"] or {}
        lines.append(f"-- {c}: areas {d['areas_with_value']}; split-half {nz.get('split_half_rho')} (SB {nz.get('spearman_brown')}), "
                     f"firm {nz.get('firm_share')}, period median {d['period_rho_median']} {[p['rho'] for p in d['period_stability']]} "
                     f"=> noise {'PASS' if d['passes_noise'] else 'FAIL'}{' (near-static)' if d['near_static'] else ''}")
        for e in d["blind_spot"]:
            lines.append(f"   blind-spot {e['horizon_years']}y @{e['cutoff']} {e['role']}: n {e['n']}, |gap| partial {e.get('partial_abs_gap')} "
                         f"{e.get('partial_abs_gap_ci')}, signed partial {e.get('partial_signed_gap')} {e.get('partial_signed_gap_ci')}")
        lines.append(f"   blind-spot => {'PASS' if d['passes_blind_spot'] else 'FAIL'}")
        for h, v in d["lead"].items():
            for e in v["cutoffs"]:
                lines.append(f"   lead {h} @{e['cutoff']} {e['role']}: n {e['n']}, partial {e['partial_rho']} {e['ci']}, raw {e['raw_rho']}")
            if "passes" in v:
                lines.append(f"   lead {h} => {v['passes']} placebo FP {v.get('placebo_false_positive_rate')} power(80%) rho>={v.get('power_min_rho_80')} {v.get('note', '')}")
    lines.append(f"price-cut share: {res['price_cut']['quarter_stability']} (quarter-to-quarter)")
    lines.append(f"sales YoY: {res['sales_yoy']}")
    lines.append(f"overlap: {json.dumps(res['overlap'])}")
    if "dollars" in res:
        lines.append(f"P-major dollars per resident: {res['dollars']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", choices=["philadelphia", "nyc", "chicago"])
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--store", default=os.path.join(ROOT, "store"))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    if not os.path.exists(os.path.join(a.out, "preregistration.md")):
        sys.exit("preregistration.md is missing: write it before computing anything")

    def log(msg):
        print(msg, flush=True)

    if a.summary:
        parts = []
        for c in ("philadelphia", "nyc", "chicago"):
            p = os.path.join(a.out, f"results_{c}.json")
            if os.path.exists(p):
                with open(p) as f:
                    parts.append(verdicts(json.load(f)))
        with open(os.path.join(a.out, "summary.txt"), "w") as f:
            f.write("\n\n".join(parts) + "\n")
        print("\n\n".join(parts))
        return
    res = run_city(a.city, a.store, a.out, log)
    with open(os.path.join(a.out, f"results_{a.city}.json"), "w") as f:
        json.dump(res, f, indent=1, default=lambda o: dict(o) if isinstance(o, (Counter, defaultdict)) else str(o))
    log(verdicts(res))


if __name__ == "__main__":
    main()
