#!/usr/bin/env python3
"""Stress test of the AREA-level figures: neighbourhood tiers (S-D) and factor grades (A-E) on Areas and Find areas,
area growth, medians, sales counts, yields, Market "movers", and the city ticker.

    python3 tools/area_stress.py                          # all three cities, 100 resamples
    python3 tools/area_stress.py --city philadelphia --boot 200
    python3 tools/area_stress.py --boot 0                 # skip the resampling (fast)

Audit only. Reads store/ through the engine's own loader (lookup writes are blocked) and the published
web/public/data/<city>/areas.json (for current rents, incident rates and listing counts, which have no history in the
store). Writes only to --out (default /home/node/.devstate/realist-training/analysis/areas): area_stress.json (every
number) and area_stress.txt (a readable report). Standard library only.

What it does (per city)
  1. Rebuilds every area's figures exactly as engine/analytics.build_city does, for any "through" month, and the
     tiers and grades as web/src/lib/grades.ts, Areas.tsx and Screener.tsx did at the 2026-11-26 run (the earlier
     five groups S-D; the site now shows fifths, see TIERS below). Checks the rebuild at the published month against
     areas.json.
  2. Blind back-test: tiers computed with data up to a cut-off only (sales after it are not seen), then what happened
     next: change in the area's median (what the site would later show), a repeat-sales change (same homes, so not
     moved by the mix of homes) and, in Philadelphia, the change in price relative to each home's assessed value.
     All outcomes are relative to the city. Baselines: past 1-yr growth only, low price only, sales count only.
     Rents and incident rates exist only as of today, so the yield and incident parts of a past tier use today's
     rent and incident figures (stated as a look-ahead in the report).
  3. Pre-registered check of simpler alternatives: chosen on cut-offs SELECT, confirmed on CONFIRM (never used for
     choosing).
  4. Stability: sales resampled within each area (and resold pairs within each area); share of areas keeping their
     tier; rank spread; simulated month-to-month churn; one-at-a-time +-20% on every hand-picked weight and cut-off.
  5. Mix: median change vs same-home (repeat) change per area and citywide; new-build share; Philadelphia
     price/assessed.
  6. Regression to the mean and luck: next-year growth of past top-growth areas; shrinkage of 1-yr growth toward the
     city given each area's sales count; how much of the spread in 1-yr growth is noise.
  7. Ticker: definition, sampling noise, and how it compares with the 12-month and same-home figures.
"""
import argparse
import json
import math
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import analytics as A  # noqa: E402
from engine import stats as S      # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/areas"
CITIES = ("philadelphia", "nyc", "chicago")
SELECT = ("2021-12", "2022-12")          # cut-offs on which any alternative may be chosen
CONFIRM = ("2023-12", "2024-12")         # cut-offs kept untouched for confirmation
# The earlier five groups this analysis was run on (web/src/lib/methodsFacts.ts TIER; Methods: "this check was run on
# the earlier five groups"): S the top 10%, A the next 20%, B 30%, C 25%, D the last 15%, with the S guard in the
# Screener port. The site has since replaced them with fifths (grades.ts fifthOf, 2026-12-14); they are kept here as
# this tool's own constants, no longer read from or matched to grades.ts, so the published figures stay reproducible.
TIERS = "SABCD"

# ---- grades.ts, Areas.tsx, Screener.tsx as at the 2026-11-26 run (ported line for line then) ---------------------

WEAK_BELOW = 40
LISTED_SHARE = 0.25
TIER_ENDS = (0.1, 0.3, 0.6, 0.85)   # the earlier five groups' cumulative ends (see TIERS)
PRESETS = {
    "rental": {"yield": 5, "growth1": 1, "growth5": 1, "price": 1, "activity": 2, "crime": 1},
    "growth": {"yield": 0, "growth1": 4, "growth5": 4, "price": 0, "activity": 2, "crime": 1},
    "entry": {"yield": 2, "growth1": 1, "growth5": 0, "price": 5, "activity": 2, "crime": 1},
    "balanced": {"yield": 2, "growth1": 2, "growth5": 2, "price": 2, "activity": 2, "crime": 2},
}
FACTORS = ("yield", "growth1", "growth5", "price", "activity", "crime")
VIOLENT_X = 3      # Screener: violent incidents weigh three times property incidents
SCREEN_MIN = 30    # Screener default "Min sales / yr"


def js_round(x):
    """Math.round: halves go up."""
    return math.floor(x + 0.5)


def percentiles(items, value):
    """grades.ts percentiles(): mid-rank, (avgRank - 0.5) / n * 100, one decimal. items: [(key, obj)]."""
    vals = sorted(((k, value(o)) for k, o in items if value(o) is not None and math.isfinite(value(o))), key=lambda x: x[1])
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


def activity_percentiles(items, sold, listed, listed_share=LISTED_SHARE):
    ps = percentiles(items, sold)
    ls = [percentiles(items, f) for f in listed]

    def blend(o_key):
        p = ps.get(o_key)
        if p is None:
            return None
        extra = [m[o_key] for m in ls if o_key in m]
        return (1 - listed_share) * p + listed_share * (sum(extra) / len(extra)) if extra else p
    keyed = [(k, k) for k, _ in items]
    return percentiles(keyed, blend)


def tier_of(rank, n, ends=TIER_ENDS):
    e = [js_round(n * q) for q in ends]
    e[0] = max(e[0], min(1, n))
    for i in range(1, len(e)):
        e[i] = max(e[i], e[i - 1])
    for t, x in enumerate(e):
        if rank < x:
            return TIERS[t]
    return TIERS[4]


def tiers_for_sorted(scores, ends=TIER_ENDS):
    out, first = [], 0
    for i, s in enumerate(scores):
        if i == 0 or s != scores[i - 1]:
            first = i
        out.append(tier_of(first, len(scores), ends))
    return out


def geo_mean(parts):
    num = den = 0.0
    for p, w in parts:
        if not w:
            continue
        num += w * math.log(max(p, 0.1))
        den += w
    return math.exp(num / den) if den else 0.0


def g1(a):
    return a["priceGrowth1"] if a.get("priceGrowth1") is not None else a.get("medianYoY")


def g5(a):
    return a["priceGrowth5"] if a.get("priceGrowth5") is not None else a.get("change5y")


AREAS_GRADED = {
    "g1": g1, "g5": g5, "sales12": lambda a: a["sales12"], "yield": lambda a: a.get("yield"),
    "violent": lambda a: None if a.get("violentRate") is None else -a["violentRate"],
    "property": lambda a: None if a.get("propertyRate") is None else -a["propertyRate"],
}


def areas_tiers(areas, use_listings=True, weights=None, ends=TIER_ENDS, listed_share=LISTED_SHARE, graded=None):
    """Areas.tsx standing as at the 2026-11-26 run: percentile per graded measure, even geometric blend of those present
    (>= half), placed in the earlier five groups by rank (tier_of; grades.ts had tierOf then, the site now shows fifths). `weights` (per measure) only for the sensitivity runs; the page uses 1 for each. Returns {key: (tier, blend)}
    and the per-measure percentiles."""
    graded = graded or AREAS_GRADED
    items = [(a["key"], a) for a in areas]
    pct = {g: percentiles(items, f) for g, f in graded.items()}
    listed = [lambda a: (a.get("listings") or {}).get("active"), lambda a: (a.get("listings") or {}).get("newListings")] if use_listings else []
    act = activity_percentiles(items, lambda a: a["sales12"], listed, listed_share)
    blended = []
    for a in areas:
        k = a["key"]
        ps = [((act.get(k, pct[g][k]) if g == "sales12" else pct[g][k]), (weights or {}).get(g, 1)) for g in graded if k in pct[g]]
        if len(ps) * 2 < len(graded):
            continue
        blended.append((geo_mean(ps), k))
    blended.sort(key=lambda x: -x[0])
    return {k: (tier_of(i, len(blended), ends), b) for i, (b, k) in enumerate(blended)}, pct


def screener_raw(a, f, violent_x=VIOLENT_X):
    if f == "yield":
        return a.get("yield")
    if f == "growth1":
        return g1(a)
    if f == "growth5":
        return g5(a)
    if f == "price":
        return None if a.get("median12") is None else -a["median12"]
    if f == "activity":
        return a["sales12"]
    if f == "crime":
        return None if a.get("violentRate") is None or a.get("propertyRate") is None else -(a["violentRate"] * violent_x + a["propertyRate"])


def screener(areas, w, min_sales=SCREEN_MIN, must=(), use_listings=True, ends=TIER_ENDS, weak=WEAK_BELOW, violent_x=VIOLENT_X,
             listed_share=LISTED_SHARE, max_price=None):
    """Screener.tsx pool + grades.ts rankPool() as at the 2026-11-26 run, with the earlier five groups (not today's
    fifths). Returns {key: (tier, score, rank)}."""
    pool = [a for a in areas if a.get("median12") is not None and a["sales12"] >= min_sales and (max_price is None or a["median12"] <= max_price)]
    items = [(a["key"], a) for a in pool]
    pc = {}
    for f in FACTORS:
        if f == "activity":
            listed = [lambda a: (a.get("listings") or {}).get("active"), lambda a: (a.get("listings") or {}).get("newListings")] if use_listings else []
            pc[f] = activity_percentiles(items, lambda a: a["sales12"], listed, listed_share)
        else:
            pc[f] = percentiles(items, lambda a, f=f: screener_raw(a, f, violent_x))
    wanted = sum(w.get(f, 0) for f in FACTORS)
    scored = []
    for a in pool:
        k = a["key"]
        if any(k not in pc[f] or pc[f][k] < weak for f in must):
            continue
        if not wanted:
            continue
        parts, missing_w, incomplete = [], 0, 0
        for f in FACTORS:
            if not w.get(f):
                continue
            p = pc[f].get(k)
            if p is None:
                incomplete += 1
                missing_w += w[f]
                parts.append((50, w[f]))
            else:
                parts.append((p, w[f]))
        if missing_w > wanted * 0.4:
            continue
        heavy_weak = any(w.get(f, 0) >= 4 and k in pc[f] and pc[f][k] < weak for f in FACTORS)
        scored.append((js_round(geo_mean(parts)), k, incomplete, heavy_weak))
    scored.sort(key=lambda s: (-s[0], s[1]))
    tiers = tiers_for_sorted([s[0] for s in scored], ends)
    out = {}
    for i, (score, k, inc, hw) in enumerate(scored):
        t = tiers[i]
        if t == "S" and (hw or inc):
            t = "A"
        out[k] = (t, score, i + 1)
    return out


# ---- the engine's area figures, for any month ---------------------------------------------------------------------

class ReadOnlyStore:
    def __init__(self, root):
        from engine.store import Store
        self._s = Store(str(root))

    def __getattr__(self, name):
        return getattr(self._s, name)

    def write_lookup(self, *a, **k):     # never touch the store
        return None


def load_rows(store_dir, city):
    rows = A.load(ReadOnlyStore(store_dir), city)
    rows.sort(key=lambda r: r["date"])
    return rows


def complete_through(rows):
    months = A.month_range(rows[0]["month"], rows[-1]["date"][:7])
    idx = {m: i for i, m in enumerate(months)}
    counts = [0] * len(months)
    for r in rows:
        counts[idx[r["month"]]] += 1
    return months[A.last_complete_month(months, counts)]


def windows(through):
    sh = A.shift
    return {"cur3": (sh(through, -2), through), "prev3": (sh(through, -14), sh(through, -12)),
            "cur12": (sh(through, -11), through), "prev12": (sh(through, -23), sh(through, -12)),
            "old12": (sh(through, -71), sh(through, -60))}


def inw(r, w):
    return w[0] <= r["month"] <= w[1]


def group_rows(rows, through):
    by = defaultdict(list)
    for r in rows:
        if r["key"] and r["month"] <= through:
            by[r["key"]].append(r)
    return by


def area_figs(key, group, area_pairs, periods, through, w=None):
    """One area's figures exactly as build_city (the fields the grades use, plus a few for the audit)."""
    w = w or windows(through)
    last12 = [r for r in group if inw(r, w["cur12"])]
    if len(last12) < A.AREA_MIN_SALES:
        return None
    prev12 = [r for r in group if inw(r, w["prev12"])]
    old12 = [r for r in group if inw(r, w["old12"])]
    now12, was12, was5 = A.window_stats(last12), A.window_stats(prev12), A.window_stats(old12)
    median_yoy = A.pct_change(now12["median"], was12["median"]) if min(now12["n"], was12["n"]) >= A.YOY_MIN_SALES else None
    g5, noise = A.growth5([r["price"] for r in last12], [r["price"] for r in old12])
    change5y = g5["change5y"]
    rg1 = rg5 = None
    if len(area_pairs) >= A.RS_MIN_PAIRS:
        rg1, rg5, _, _ = A.repeat_growth(area_pairs, periods)
    repeat = rg1 is not None
    return {
        "key": key, "sales12": now12["n"], "nPrev": was12["n"], "nOld": was5["n"], "median12": now12["median"],
        "medianYoY": median_yoy, **g5, "_g5noise": noise,
        "_g5samples": ([r["price"] for r in last12], [r["price"] for r in old12]), "growthMethod": "repeat" if repeat else "median",
        "repeatPairs": len(area_pairs), "repeat1": rg1, "repeat5": rg5,
        "priceGrowth1": rg1 if repeat else median_yoy, "priceGrowth5": rg5 if repeat else change5y,
        "ppsf12": now12["ppsf"],
    }


def build_areas(rows, through, ctx=None, by=None, rent_month=None):
    """All listed areas at `through` (only sales up to it are used). ctx: {key: published area} for rent, incidents,
    listings; yield = rent * 12 / median12 as the engine computes it."""
    by = by if by is not None else group_rows(rows, through)
    pairs, periods = A.repeat_pairs(rows, through)
    pba = defaultdict(list)
    for p in pairs:
        if p[3]:
            pba[p[3]].append(p)
    w = windows(through)
    out = []
    for key, group in by.items():
        a = area_figs(key, group, pba.get(key, []), periods, through, w)
        if a is None:
            continue
        attach(a, (ctx or {}).get(key), rent_month)
        out.append(a)
    samples = {a["key"]: a.pop("_g5samples") for a in out}
    A.growth5_weights(out, {a["key"]: a.pop("_g5noise") for a in out}, samples=samples)     # change5yWeight, as build_city
    return out, pairs, periods


RENT_HISTORY = {}   # {zip: {year: asking-rent average}} from the data branch's ZORI lookup (the local store may lack it)


def load_rent_history(city, ref="origin/data"):
    """Calendar-year ZORI averages per ZIP, read from git (read-only). {} when unavailable."""
    import csv
    import gzip
    import io
    import subprocess
    try:
        raw = subprocess.check_output(["git", "-C", str(ROOT), "show", f"{ref}:_lookups/{city}_rents.csv.gz"], stderr=subprocess.DEVNULL)
    except Exception:
        return {}
    out = {}
    for row in csv.DictReader(io.StringIO(gzip.decompress(raw).decode("utf-8"))):
        ann = {}
        for part in (row.get("annual") or "").split(";"):
            if ":" in part:
                y, v = part.split(":")
                ann[int(y)] = float(v)
        if ann and row.get("rent"):
            out[row["key"]] = {"now": float(row["rent"]), "annual": ann}
    return out


def rent_at(pub, month):
    """The area's rent as of `month`: today's rent scaled by its ZIPs' asking-rent change since that calendar year
    (None when the history is missing). With month=None, today's rent."""
    rent = pub.get("rent") if pub else None
    if rent is None or month is None:
        return rent
    y = int(month[:4])
    ratios = [RENT_HISTORY[z]["annual"][y] / RENT_HISTORY[z]["now"] for z in (pub.get("zips") or []) if z in RENT_HISTORY and y in RENT_HISTORY[z]["annual"]]
    return rent * sum(ratios) / len(ratios) if ratios else None


def attach(a, pub, month=None):
    rent = rent_at(pub, month)
    a["rent"] = rent
    a["yield"] = round(rent * 12 / a["median12"] * 100, 1) if rent and a["median12"] else None
    for k in ("violentRate", "propertyRate", "listings", "name"):
        a[k] = pub.get(k) if pub else None


# ---- outcomes ----------------------------------------------------------------------------------------------------

def median_change(group, w_then, w_now, min_n=20):
    a = sorted(r["price"] for r in group if inw(r, w_then))
    b = sorted(r["price"] for r in group if inw(r, w_now))
    if min(len(a), len(b)) < min_n:
        return None
    return (A.quantile(b, 0.5) / A.quantile(a, 0.5) - 1) * 100


def ratio_change(group, w_then, w_now, min_n=20):
    """Philadelphia: change in the median of price / assessed value (assessment is today's, fixed per parcel)."""
    a = sorted(r["price"] / r["assessed"] for r in group if inw(r, w_then) and r["assessed"] and r["assessed"] >= 10000)
    b = sorted(r["price"] / r["assessed"] for r in group if inw(r, w_now) and r["assessed"] and r["assessed"] >= 10000)
    if min(len(a), len(b)) < min_n:
        return None
    return (A.quantile(b, 0.5) / A.quantile(a, 0.5) - 1) * 100


def repeat_change_by_area(rows, end, years, min_pairs=30, min_half=10):
    """Same-home change over the last `years` 12-month periods to `end`, per area and citywide (in %)."""
    pairs, periods = A.repeat_pairs(rows, end)
    pba = defaultdict(list)
    for p in pairs:
        if p[3]:
            pba[p[3]].append(p)

    def ch(ps):
        if len(ps) < min_pairs:
            return None
        lv, half = S.repeat_sales_index([p[:3] for p in ps], periods)
        last, then = periods - 1, periods - 1 - years
        if then < 0 or half[last] < min_half or half[then] < min_half or lv[last] is None or lv[then] is None:
            return None
        return (lv[last] / lv[then] - 1) * 100
    return {k: ch(v) for k, v in pba.items()}, ch(pairs)


def outcomes(rows, by_all, cutoff, horizon, city):
    """Per area, what happened over `horizon` months after `cutoff`, minus the city's change. None where too thin."""
    sh = A.shift
    end = sh(cutoff, horizon)
    w_then, w_now = (sh(cutoff, -11), cutoff), (sh(end, -11), end)
    city_med = median_change(rows, w_then, w_now)
    rep, city_rep = repeat_change_by_area(rows, end, horizon // 12)
    out = {"median": {}, "repeat": {}, "ratio": {}, "skip": {}, "city": {"median": city_med, "repeat": city_rep}}
    # "skip": the change over the SECOND half of the horizon only, so it shares no sales with the cut-off window
    # (a change measured from the cut-off window inherits that window's noise with the opposite sign)
    if horizon >= 24:
        mid = sh(cutoff, horizon - 12)
        w_mid = (sh(mid, -11), mid)
        city_skip = median_change(rows, w_mid, w_now)
        out["city"]["skip"] = city_skip
        for k, g in by_all.items():
            m = median_change(g, w_mid, w_now)
            if m is not None and city_skip is not None:
                out["skip"][k] = m - city_skip
    if city == "philadelphia":
        out["city"]["ratio"] = ratio_change(rows, w_then, w_now)
    for k, g in by_all.items():
        m = median_change(g, w_then, w_now)
        if m is not None and city_med is not None:
            out["median"][k] = m - city_med
        if rep.get(k) is not None and city_rep is not None:
            out["repeat"][k] = rep[k] - city_rep
        if city == "philadelphia":
            r = ratio_change(g, w_then, w_now)
            if r is not None:
                out["ratio"][k] = r - out["city"]["ratio"]
    return out


# ---- small statistics ---------------------------------------------------------------------------------------------

def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def sd(v):
    v = [x for x in v if x is not None]
    if len(v) < 2:
        return None
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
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
    if not sxx or not syy:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def spearman(pairs):
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    if len(pairs) < 8:
        return None
    return pearson(ranks([a for a, _ in pairs]), ranks([b for _, b in pairs]))


def beat_share(hi, lo):
    """Share of (hi, lo) pairs where the hi-group value is larger (ties half)."""
    if not hi or not lo:
        return None
    s = sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in hi for b in lo)
    return s / (len(hi) * len(lo))


def r1(x, d=1):
    return None if x is None else round(x, d)


def tier_table(tiers, outcome):
    """Per tier: n, mean and SD of outcome; plus S-vs-D, top-vs-bottom-half beat shares and monotonicity."""
    groups = defaultdict(list)
    for k, t in tiers.items():
        v = outcome.get(k)
        if v is not None:
            groups[t].append(v)
    rows = {t: {"n": len(groups[t]), "mean": r1(mean(groups[t])), "sd": r1(sd(groups[t]))} for t in TIERS}
    means = [mean(groups[t]) for t in TIERS if len(groups[t]) >= 3]
    mono = all(a >= b for a, b in zip(means, means[1:])) if len(means) >= 3 else None
    top = groups["S"] + groups["A"]
    bot = groups["C"] + groups["D"]
    return {"tiers": rows, "monotonic": mono, "S_beats_D": r1(beat_share(groups["S"], groups["D"]), 2),
            "SA_beats_CD": r1(beat_share(top, bot), 2),
            "gap_SA_minus_CD": r1((mean(top) - mean(bot)) if top and bot else None),
            "within_tier_sd": r1(mean([sd(groups[t]) for t in TIERS if len(groups[t]) >= 3]))}


def rank_tiers(scores):
    """Earlier five group (TIERS, not the site's fifths) by rank for {key: score} (higher better); used for the
    baselines so every rule gets the same group shares."""
    ks = sorted((k for k in scores if scores[k] is not None), key=lambda k: -scores[k])
    return {k: tier_of(i, len(ks)) for i, k in enumerate(ks)}


def log_spread(prices):
    """Robust SD of log prices (IQR / 1.349)."""
    lp = sorted(math.log(p) for p in prices if p > 0)
    if len(lp) < 8:
        return None
    return (A.quantile(lp, 0.75) - A.quantile(lp, 0.25)) / 1.349


def se_median_change(n1, s1, n2, s2):
    """Approximate SE (in log points) of the change in median between two independent samples."""
    if not n1 or not n2 or s1 is None or s2 is None:
        return None
    return 1.2533 * math.sqrt(s1 ** 2 / n1 + s2 ** 2 / n2)


def eb_shrink(obs, se):
    """Normal-normal shrinkage toward the mean: tau^2 = max(0, var(obs) - mean(se^2)). Returns (shrunk, tau2, mean se^2)."""
    keys = [k for k in obs if obs[k] is not None and se.get(k)]
    if len(keys) < 5:
        return {}, None, None
    m = mean([obs[k] for k in keys])
    v = sd([obs[k] for k in keys]) ** 2
    s2 = mean([se[k] ** 2 for k in keys])
    tau2 = max(0.0, v - s2)
    return {k: m + tau2 / (tau2 + se[k] ** 2) * (obs[k] - m) for k in keys}, tau2, s2


# ---- the analyses -------------------------------------------------------------------------------------------------

def verify(areas, pub):
    """Rebuild at the published month vs areas.json, field by field."""
    keys = ("sales12", "median12", "medianYoY", "change5y", "priceGrowth1", "priceGrowth5", "yield")
    bad = Counter()
    for a in areas:
        p = pub.get(a["key"])
        if not p:
            bad["missing"] += 1
            continue
        for k in keys:
            x, y = a.get(k), p.get(k)
            if (x is None) != (y is None) or (x is not None and abs(x - y) > (0.15 if k == "yield" else 0.051)):
                bad[k] += 1
    return {"areas_rebuilt": len(areas), "areas_published": len(pub), "mismatches": dict(bad)}


def backtest(rows, city, ctx, cutoffs, horizons, log):
    by_all = group_rows(rows, "9999-12")
    res = {}
    for c in cutoffs:
        areas, _, _ = build_areas(rows, c, ctx, rent_month=c if RENT_HISTORY else None)
        cut_by = group_rows(rows, c)
        ak = {a["key"]: a for a in areas}
        rules = {
            "areas_tier": {k: v[0] for k, v in areas_tiers(areas, use_listings=False)[0].items()},
            "areas_tier_prices_only": {k: v[0] for k, v in areas_tiers(areas, use_listings=False, graded={g: AREAS_GRADED[g] for g in ("g1", "g5", "sales12")})[0].items()},
            "areas_tier_no_growth": {k: v[0] for k, v in areas_tiers(areas, use_listings=False, graded={g: AREAS_GRADED[g] for g in ("sales12", "yield", "violent", "property")})[0].items()},
        }
        for name, wts in PRESETS.items():
            rules[f"find_{name}"] = {k: v[0] for k, v in screener(areas, wts, use_listings=False).items()}
        rules["base_past_g1"] = rank_tiers({k: g1(a) for k, a in ak.items()})
        rules["base_low_price"] = rank_tiers({k: -a["median12"] for k, a in ak.items() if a["median12"]})
        rules["base_sales"] = rank_tiers({k: a["sales12"] for k, a in ak.items()})
        rules["base_yield"] = rank_tiers({k: a["yield"] for k, a in ak.items() if a["yield"] is not None})
        # pre-registered simpler alternative: growth only from same-home sales, no median fallback
        rules["alt_repeat_only_tier"] = {k: v[0] for k, v in areas_tiers(areas, use_listings=False, graded={
            **AREAS_GRADED, "g1": lambda a: a["repeat1"], "g5": lambda a: a["repeat5"]})[0].items()}
        # pre-registered: growth shrunk toward the city by its sales count (analytic SE), then the page's tier
        se = {}
        obs = {}
        for k, a in ak.items():
            if a["medianYoY"] is None:
                continue
            w = windows(c)
            s1 = log_spread([r["price"] for r in cut_by[k] if inw(r, w["prev12"])])
            s2 = log_spread([r["price"] for r in cut_by[k] if inw(r, w["cur12"])])
            e = se_median_change(a["nPrev"], s1, a["sales12"], s2)
            if e:
                obs[k], se[k] = math.log(1 + a["medianYoY"] / 100) * 100, e * 100
        shr, tau2, s2 = eb_shrink(obs, se)
        shrunk_areas = [dict(a, priceGrowth1=a["priceGrowth1"] if a["growthMethod"] == "repeat" else (None if k not in shr else (math.exp(shr[k] / 100) - 1) * 100)) for k, a in ak.items()]
        rules["alt_shrunk_growth_tier"] = {k: v[0] for k, v in areas_tiers(shrunk_areas, use_listings=False)[0].items()}
        cres = {"areas": len(areas), "noise_share_1y_median": r1(s2 / (tau2 + s2), 2) if tau2 is not None else None, "horizons": {}}
        for h in horizons:
            if A.shift(c, h) > complete_through(rows):
                continue
            oc = outcomes(rows, by_all, c, h, city)
            hres = {"city_change": {k: r1(v) for k, v in oc["city"].items()}, "rules": {}}
            for name, tiers in rules.items():
                hres["rules"][name] = {o: tier_table(tiers, oc[o]) for o in ("median", "repeat", "ratio", "skip") if oc[o]}
            # rank correlation of the underlying scores with what came next
            sc = {
                "areas_blend": {k: v[1] for k, v in areas_tiers(areas, use_listings=False)[0].items()},
                "past_g1": {k: g1(a) for k, a in ak.items()},
                "past_repeat1": {k: a["repeat1"] for k, a in ak.items()},
                "past_medianYoY": {k: a["medianYoY"] for k, a in ak.items()},
                "past_g5": {k: g5(a) for k, a in ak.items()},
                "low_price": {k: -a["median12"] for k, a in ak.items() if a["median12"]},
                "yield": {k: a["yield"] for k, a in ak.items()},
                "sales12": {k: a["sales12"] for k, a in ak.items()},
                "find_rental_score": {k: v[1] for k, v in screener(areas, PRESETS["rental"], use_listings=False).items()},
                "find_growth_score": {k: v[1] for k, v in screener(areas, PRESETS["growth"], use_listings=False).items()},
            }
            hres["spearman"] = {name: {o: r1(spearman([(s.get(k), oc[o].get(k)) for k in s]), 2) for o in ("median", "repeat", "ratio", "skip") if oc[o]}
                                for name, s in sc.items()}
            # total return: price change (annualised, vs city) + gross yield at the cut-off (vs city), by Areas tier
            yrs = h / 12
            ylds = {k: a["yield"] for k, a in ak.items() if a["yield"] is not None}
            cy = mean(list(ylds.values()))
            tot = {k: oc["median"][k] / yrs + (ylds[k] - cy) for k in oc["median"] if k in ylds}
            net = {k: oc["median"][k] / yrs + 0.5 * (ylds[k] - cy) for k in oc["median"] if k in ylds}
            hres["total_return_by_areas_tier"] = tier_table(rules["areas_tier"], tot)
            hres["net_return_by_areas_tier"] = tier_table(rules["areas_tier"], net)
            hres["total_return_by_find_rental"] = tier_table(rules["find_rental"], tot)
            # regression to the mean: next-period growth of the past top-fifth by 1-yr growth
            past = {k: g1(a) for k, a in ak.items() if g1(a) is not None}
            if len(past) >= 10:
                top = sorted(past, key=lambda k: -past[k])[: max(1, len(past) // 5)]
                bot = sorted(past, key=lambda k: past[k])[: max(1, len(past) // 5)]
                cg = mean(list(past.values()))
                hres["reversion"] = {
                    "past_top5th_excess": r1(mean([past[k] for k in top]) - cg), "past_bottom5th_excess": r1(mean([past[k] for k in bot]) - cg),
                    "next_top5th_excess_median": r1(mean([oc["median"].get(k) for k in top])),
                    "next_bottom5th_excess_median": r1(mean([oc["median"].get(k) for k in bot])),
                    "next_top5th_excess_repeat": r1(mean([oc["repeat"].get(k) for k in top])),
                    "next_bottom5th_excess_repeat": r1(mean([oc["repeat"].get(k) for k in bot])),
                }
            cres["horizons"][str(h)] = hres
        res[c] = cres
        log(f"    back-test {c}: {len(areas)} areas")
    return res


def resample_areas(rows_by, pairs_by, periods, through, ctx, rnd):
    """One draw: each area's sales in each window and its resold pairs resampled with replacement (count ~ Poisson)."""
    w = windows(through)
    out = []
    for key, group in rows_by.items():
        draw = []
        for win in ("cur12", "prev12", "old12"):
            src = [r for r in group if inw(r, w[win])]
            n = poisson(rnd, len(src))
            draw.extend(src[rnd.randrange(len(src))] for _ in range(n)) if src else None
        ps = pairs_by.get(key, [])
        np_ = poisson(rnd, len(ps)) if ps else 0
        pdraw = [ps[rnd.randrange(len(ps))] for _ in range(np_)] if ps else []
        a = area_figs(key, draw, pdraw, periods, through, w)
        if a is None:
            continue
        attach(a, ctx.get(key))
        a.pop("_g5samples")
        out.append(a)
    # method-of-moments real spread here: 200 half-sample splits on every resample would be too slow for the audit
    A.growth5_weights(out, {a["key"]: a.pop("_g5noise") for a in out})
    return out


def poisson(rnd, lam):
    if lam <= 0:
        return 0
    if lam > 50:
        return max(0, int(round(rnd.gauss(lam, math.sqrt(lam)))))
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= L:
            return k
        k += 1


def stability(rows, through, ctx, base_areas, boots, log, seed=7):
    by = group_rows(rows, through)
    pairs, periods = A.repeat_pairs(rows, through)
    pba = defaultdict(list)
    for p in pairs:
        if p[3]:
            pba[p[3]].append(p)
    w = windows(through)
    by_win = {k: [r for r in g if r["month"] >= w["old12"][0]] for k, g in by.items()}
    base = {"areas_tier": {k: v[0] for k, v in areas_tiers(base_areas)[0].items()}}
    base_rank = {}
    for name, wts in PRESETS.items():
        sc = screener(base_areas, wts)
        base[f"find_{name}"] = {k: v[0] for k, v in sc.items()}
        base_rank[f"find_{name}"] = {k: v[2] for k, v in sc.items()}
    keep = {n: Counter() for n in base}
    seen = {n: Counter() for n in base}
    s_share = {n: Counter() for n in base}
    rank_draws = {n: defaultdict(list) for n in base_rank}
    g1_draws = defaultdict(list)
    movers_draws = Counter()
    rnd = random.Random(seed)
    for b in range(boots):
        areas = resample_areas(by_win, pba, periods, through, ctx, rnd)
        cur = {"areas_tier": {k: v[0] for k, v in areas_tiers(areas)[0].items()}}
        for name, wts in PRESETS.items():
            sc = screener(areas, wts)
            cur[f"find_{name}"] = {k: v[0] for k, v in sc.items()}
            for k, v in sc.items():
                rank_draws[f"find_{name}"][k].append(v[2])
        for n in base:
            for k, t in base[n].items():
                seen[n][k] += 1
                keep[n][k] += cur[n].get(k) == t
                s_share[n][k] += cur[n].get(k) == "S"
        for a in areas:
            if g1(a) is not None:
                g1_draws[a["key"]].append(g1(a))
        mv = sorted((a for a in areas if a["sales12"] >= 40 and a["medianYoY"] is not None), key=lambda a: -a["medianYoY"])[:5]
        for a in mv:
            movers_draws[a["key"]] += 1
        if (b + 1) % 25 == 0:
            log(f"    resample {b + 1}/{boots}")
    out = {}
    for n in base:
        ks = list(base[n])
        same = [keep[n][k] / seen[n][k] for k in ks if seen[n][k]]
        s_keys = [k for k in ks if base[n][k] == "S"]
        out[n] = {
            "areas": len(ks), "share_keeping_tier_mean": r1(mean(same), 2),
            "areas_keeping_tier_in_80pct_of_draws": sum(1 for x in same if x >= 0.8),
            "S_areas": {ctx.get(k, {}).get("name") or k: r1(s_share[n][k] / max(1, seen[n][k]), 2) for k in s_keys},
            "by_tier_keep": {t: r1(mean([keep[n][k] / seen[n][k] for k in ks if base[n][k] == t and seen[n][k]]), 2) for t in TIERS},
        }
        if n in rank_draws:
            spans = []
            for k, rs in rank_draws[n].items():
                rs.sort()
                if len(rs) >= 10:
                    spans.append(rs[int(0.9 * (len(rs) - 1))] - rs[int(0.1 * (len(rs) - 1))])
            out[n]["rank_spread_10_90_median"] = A.quantile(sorted(spans), 0.5) if spans else None
    base_ak = {a["key"]: a for a in base_areas}
    base_movers = [a["key"] for a in sorted((a for a in base_areas if a["sales12"] >= 40 and a["medianYoY"] is not None), key=lambda a: -a["medianYoY"])[:5]]
    out["market_movers_up"] = {ctx.get(k, {}).get("name") or k: r1(movers_draws[k] / max(1, boots), 2) for k in base_movers}
    # SE of each area's published 1-yr growth from the draws; noise share of the spread
    se = {k: sd(v) for k, v in g1_draws.items() if len(v) >= 10}
    obs = {k: g1(a) for k, a in base_ak.items() if g1(a) is not None and k in se}
    shr, tau2, s2 = eb_shrink(obs, se)
    if shr:
        raw_top = sorted(obs, key=lambda k: -obs[k])[:10]
        shr_top = sorted(shr, key=lambda k: -shr[k])[:10]
        out["growth1_noise"] = {
            "areas": len(obs), "spread_sd": r1(math.sqrt(tau2 + s2)), "noise_sd_typical": r1(math.sqrt(s2)),
            "noise_share_of_spread": r1(s2 / (tau2 + s2), 2) if tau2 + s2 else None,
            "raw_top10_still_top10_after_shrinking": len(set(raw_top) & set(shr_top)),
            "raw_top10": [(ctx.get(k, {}).get("name") or k, r1(obs[k]), r1(shr[k]), base_ak[k]["sales12"], base_ak[k]["growthMethod"]) for k in raw_top],
            "median_se_by_method": {m: r1(A.quantile(sorted(se[k] for k in obs if base_ak[k]["growthMethod"] == m), 0.5)) for m in ("repeat", "median") if any(base_ak[k]["growthMethod"] == m for k in obs)},
        }
    return out


def churn(rows, ctx, through, months=6):
    """Tiers built at consecutive months (as successive monthly builds would see them, with today's context)."""
    out = []
    prev = None
    for d in range(months, -1, -1):
        t = A.shift(through, -d)
        areas, _, _ = build_areas(rows, t, ctx)
        cur = {"areas_tier": {k: v[0] for k, v in areas_tiers(areas)[0].items()},
               "find_rental": {k: v[0] for k, v in screener(areas, PRESETS["rental"]).items()},
               "find_growth": {k: v[0] for k, v in screener(areas, PRESETS["growth"]).items()}}
        if prev:
            row = {"to": t}
            for n in cur:
                common = set(cur[n]) & set(prev[n])
                row[n] = r1(sum(cur[n][k] != prev[n][k] for k in common) / max(1, len(common)), 2)
                row[n + "_jump2"] = sum(abs(TIERS.index(cur[n][k]) - TIERS.index(prev[n][k])) >= 2 for k in common)
            out.append(row)
        prev = cur
    return out


def sensitivity(areas):
    """One-at-a-time +-20% on each hand-picked number; share of areas whose tier changes (and S areas that leave S)."""
    def diff(a, b):
        common = set(a) & set(b)
        moved = sum(a[k][0] != b[k][0] for k in common) / max(1, len(common))
        s_left = sum(1 for k in common if a[k][0] == "S" and b[k][0] != "S")
        return r1(moved, 2), s_left
    out = {}
    base_t, _ = areas_tiers(areas)
    rows = {}
    for g in AREAS_GRADED:
        for f in (0.8, 1.2):
            rows[f"weight {g} x{f}"] = diff(base_t, areas_tiers(areas, weights={g: f})[0])
    for i in range(4):
        for f in (0.8, 1.2):
            e = list(TIER_ENDS)
            e[i] = e[i] * f
            rows[f"tier cut {i} ({TIER_ENDS[i]}) x{f}"] = diff(base_t, areas_tiers(areas, ends=tuple(e))[0])
    for f in (0.8, 1.2):
        rows[f"listed share x{f}"] = diff(base_t, areas_tiers(areas, listed_share=LISTED_SHARE * f)[0])
    out["areas_tier"] = rows
    for name, wts in PRESETS.items():
        base = screener(areas, wts)
        rows = {}
        for fct in FACTORS:
            if not wts[fct]:
                continue
            for f in (0.8, 1.2):
                rows[f"weight {fct} x{f}"] = diff(base, screener(areas, {**wts, fct: wts[fct] * f}))
        for i in range(4):
            for f in (0.8, 1.2):
                e = list(TIER_ENDS)
                e[i] = e[i] * f
                rows[f"tier cut {i} x{f}"] = diff(base, screener(areas, wts, ends=tuple(e)))
        for f in (0.8, 1.2):
            rows[f"weak-below 40 x{f}"] = diff(base, screener(areas, wts, weak=WEAK_BELOW * f))
            rows[f"violent x3 -> x{VIOLENT_X * f:.1f}"] = diff(base, screener(areas, wts, violent_x=VIOLENT_X * f))
        for m in (12, 60):
            b2 = screener(areas, wts, min_sales=m)
            rows[f"min sales 30 -> {m}"] = diff(base, b2)
        out[f"find_{name}"] = rows
    return out


def mix_check(rows, areas, through, city):
    """Median change vs same-home change per area and citywide, with what changed in the mix."""
    w = windows(through)
    by = group_rows(rows, through)
    out = {"areas": []}
    for a in areas:
        g = by[a["key"]]
        cur = [r for r in g if inw(r, w["cur12"])]
        old = [r for r in g if inw(r, w["old12"])]
        prev = [r for r in g if inw(r, w["prev12"])]
        y0 = int(through[:4])

        def new_share(rs, y):
            known = [r for r in rs if r["yb"]]
            return sum(1 for r in known if r["yb"] >= y - 2) / len(known) if len(known) >= 10 else None

        def med_sqft(rs):
            v = sorted(r["sqft"] for r in rs if r["sqft"])
            return A.quantile(v, 0.5) if len(v) >= 10 else None
        row = {"key": a["key"], "name": a.get("name"), "sales12": a["sales12"], "medianYoY": a["medianYoY"], "repeat1": a["repeat1"],
               "change5y": a["change5y"], "repeat5": a["repeat5"],
               "new_share_now": r1(new_share(cur, y0), 2), "new_share_5y_ago": r1(new_share(old, y0 - 5), 2),
               "new_share_prev": r1(new_share(prev, y0 - 1), 2),
               "sqft_change_5y": A.pct_change(med_sqft(cur), med_sqft(old)) if med_sqft(old) else None}
        if city == "philadelphia":
            row["ratio1"] = r1(ratio_change(g, w["prev12"], w["cur12"]))
            row["ratio5"] = r1(ratio_change(g, w["old12"], w["cur12"], 10))
        out["areas"].append(row)
    both1 = [(r["medianYoY"], r["repeat1"]) for r in out["areas"] if r["medianYoY"] is not None and r["repeat1"] is not None]
    both5 = [(r["change5y"], r["repeat5"]) for r in out["areas"] if r["change5y"] is not None and r["repeat5"] is not None]
    out["n_both_1y"], out["n_both_5y"] = len(both1), len(both5)
    out["corr_1y_median_vs_repeat"] = r1(pearson([a for a, _ in both1], [b for _, b in both1]), 2) if len(both1) > 3 else None
    out["corr_5y_median_vs_repeat"] = r1(pearson([a for a, _ in both5], [b for _, b in both5]), 2) if len(both5) > 3 else None
    out["mean_abs_gap_1y"] = r1(mean([abs(a - b) for a, b in both1]))
    out["mean_abs_gap_5y"] = r1(mean([abs(a - b) for a, b in both5]))
    out["share_gap_over_10pts_5y"] = r1(mean([abs(a - b) > 10 for a, b in both5]), 2)
    out["share_opposite_sign_1y"] = r1(mean([(a > 0) != (b > 0) for a, b in both1 if abs(a) > 1 and abs(b) > 1]), 2)
    out["published_growth_from_median_share"] = r1(mean([a["growthMethod"] == "median" for a in areas]), 2)
    big = sorted((r for r in out["areas"] if r["change5y"] is not None and r["repeat5"] is not None), key=lambda r: -abs(r["change5y"] - r["repeat5"]))[:8]
    out["largest_5y_disagreements"] = [(r["name"], r["change5y"], r["repeat5"], r["new_share_now"], r["new_share_5y_ago"], r["sqft_change_5y"]) for r in big]
    # citywide: the 5-yr figures under a few honest variants of the same-home rule
    out["city"] = city_variants(rows, through, city)
    return out


def city_variants(rows, through, city):
    w = windows(through)
    res = {"median5_all": r1(median_change(rows, w["old12"], w["cur12"])), "median1_all": r1(median_change(rows, w["prev12"], w["cur12"]))}
    for t in sorted({r["type"] for r in rows}):
        sub = [r for r in rows if r["type"] == t]
        res[f"median5_{t}"] = r1(median_change(sub, w["old12"], w["cur12"]))
    if city == "philadelphia":
        res["ratio5"] = r1(ratio_change(rows, w["old12"], w["cur12"]))
        res["ratio1"] = r1(ratio_change(rows, w["prev12"], w["cur12"]))
    pairs, periods = A.repeat_pairs(rows, through)
    g1_, g5_, _, _ = A.repeat_growth(pairs, periods)
    res["repeat1"], res["repeat5"] = g1_, g5_
    # flips: pairs that rose fast are mostly renovations; how much do they carry?
    for cap in (0.25, 0.10):
        cut = math.log(1 + cap)
        ps = [p for p in pairs if abs(p[2]) / max(1, (p[1] - p[0])) <= cut or p[1] == p[0]]
        a1, a5, _, _ = A.repeat_growth(ps, periods)
        res[f"repeat5_cap{int(cap * 100)}pct_per_period"] = a5
    return res


def ticker(rows, through, boots, seed=11):
    """The ticker: median of the last 3 complete months vs the same 3 months a year earlier, with its sampling noise
    and the same figure for each of the last 12 builds."""
    w = windows(through)
    now = [r["price"] for r in rows if inw(r, w["cur3"])]
    was = [r["price"] for r in rows if inw(r, w["prev3"])]
    rnd = random.Random(seed)
    draws = []
    for _ in range(boots):
        a = sorted(now[rnd.randrange(len(now))] for _ in range(len(now)))
        b = sorted(was[rnd.randrange(len(was))] for _ in range(len(was)))
        draws.append((A.quantile(a, 0.5) / A.quantile(b, 0.5) - 1) * 100)
    draws.sort()
    hist = []
    for d in range(12, -1, -1):
        t = A.shift(through, -d)
        ww = windows(t)
        hist.append((t, r1(median_change(rows, ww["prev3"], ww["cur3"])), r1(median_change(rows, ww["prev12"], ww["cur12"]))))
    return {"median3": A.quantile(sorted(now), 0.5), "yoy3": r1(median_change(rows, w["prev3"], w["cur3"])), "n_now": len(now), "n_was": len(was),
            "yoy3_80pct_range": (r1(draws[int(0.1 * (len(draws) - 1))]), r1(draws[int(0.9 * (len(draws) - 1))])) if draws else None,
            "yoy12": r1(median_change(rows, w["prev12"], w["cur12"])), "monthly_history_(month,3mo,12mo)": hist}


def small_sample(areas, tiers_areas, tiers_find):
    out = {}
    for name, tiers in (("areas_tier", tiers_areas), ("find_rental", tiers_find)):
        ak = {a["key"]: a for a in areas}
        out[name] = {t: {"n": sum(1 for k in tiers if tiers[k] == t),
                         "under_30_sales": sum(1 for k in tiers if tiers[k] == t and ak[k]["sales12"] < 30),
                         "growth_from_median": sum(1 for k in tiers if tiers[k] == t and ak[k]["growthMethod"] == "median")} for t in TIERS}
    return out


def tier_profile(areas, tiers):
    """What an S area looks like vs a D area on the raw figures (to say what the tier actually describes)."""
    ak = {a["key"]: a for a in areas}
    out = {}
    for t in TIERS:
        ks = [k for k in tiers if tiers[k] == t]
        out[t] = {"n": len(ks), "median_price": r1(A.quantile(sorted(ak[k]["median12"] for k in ks if ak[k]["median12"]), 0.5), 0) if ks else None,
                  "g1": r1(mean([g1(ak[k]) for k in ks])), "g5": r1(mean([g5(ak[k]) for k in ks])),
                  "yield": r1(mean([ak[k]["yield"] for k in ks])), "violent": r1(mean([ak[k]["violentRate"] for k in ks])),
                  "sales12": r1(mean([ak[k]["sales12"] for k in ks]), 0)}
    return out


def run_city(city, args, log):
    t0 = time.time()
    rows = load_rows(args.store, city)
    RENT_HISTORY.clear()
    RENT_HISTORY.update(load_rent_history(city))
    pub_path = Path(args.data) / city / "areas.json"
    pub = {a["key"]: a for a in json.load(open(pub_path, encoding="utf-8"))["areas"]} if pub_path.exists() else {}
    through = complete_through(rows)
    log(f"  {city}: {len(rows):,} sales, through {through}")
    areas, _, _ = build_areas(rows, through, pub)
    res = {"through": through, "verify": verify(areas, pub)}
    log(f"    rebuild check: {res['verify']}")
    t_areas = {k: v[0] for k, v in areas_tiers(areas)[0].items()}
    t_find = {k: v[0] for k, v in screener(areas, PRESETS["rental"]).items()}
    res["tier_profile_areas"] = tier_profile(areas, t_areas)
    res["tier_profile_find_rental"] = tier_profile(areas, t_find)
    res["tier_profile_find_growth"] = tier_profile(areas, {k: v[0] for k, v in screener(areas, PRESETS["growth"]).items()})
    res["small_sample"] = small_sample(areas, t_areas, t_find)
    cutoffs = [c for c in ("2021-12", "2022-12", "2023-12", "2024-12", A.shift(through, -12)) if c <= A.shift(through, -12)]
    res["backtest"] = backtest(rows, city, pub, cutoffs, (12, 24), log)
    res["sensitivity"] = sensitivity(areas)
    res["churn"] = churn(rows, pub, through)
    res["mix"] = mix_check(rows, areas, through, city)
    res["ticker"] = ticker(rows, through, max(args.boot, 50))
    if args.boot:
        res["stability"] = stability(rows, through, pub, areas, args.boot, log)
    log(f"    done in {time.time() - t0:.0f}s")
    return res


# ---- report ------------------------------------------------------------------------------------------------------

def report(all_res):
    L = []
    p = L.append
    for city, r in all_res.items():
        p(f"=== {city} (through {r['through']}) ===")
        p(f"rebuild vs published: {r['verify']}")
        p("tier profile (Areas page tier): " + "; ".join(f"{t}: n={v['n']} price {v['median_price']} g1 {v['g1']} g5 {v['g5']} yield {v['yield']} violent {v['violent']} sales {v['sales12']}" for t, v in r["tier_profile_areas"].items()))
        p("tier profile (Find areas, Rental income): " + "; ".join(f"{t}: n={v['n']} price {v['median_price']} g1 {v['g1']} yield {v['yield']} violent {v['violent']}" for t, v in r["tier_profile_find_rental"].items()))
        p(f"small samples: {r['small_sample']}")
        for c, cr in r["backtest"].items():
            p(f"-- back-test cut-off {c} ({'SELECT' if c in SELECT else 'CONFIRM' if c in CONFIRM else 'extra'}), {cr['areas']} areas, noise share of 1-yr median growth spread {cr['noise_share_1y_median']}")
            for h, hr in cr["horizons"].items():
                p(f"   next {h} months, city change {hr['city_change']}")
                p(f"   rank corr with next change: {hr['spearman']}")
                for name in ("areas_tier", "find_rental", "find_growth", "find_entry", "find_balanced", "areas_tier_prices_only", "areas_tier_no_growth",
                             "base_past_g1", "base_low_price", "base_sales", "base_yield", "alt_repeat_only_tier", "alt_shrunk_growth_tier"):
                    tt = hr["rules"].get(name, {})
                    for o, t in tt.items():
                        p(f"   {name:24s} {o:6s} " + " ".join(f"{k}:{v['mean']}({v['n']})" for k, v in t["tiers"].items()) +
                          f" | mono {t['monotonic']} S>D {t['S_beats_D']} SA>CD {t['SA_beats_CD']} gap {t['gap_SA_minus_CD']} within-sd {t['within_tier_sd']}")
                for nm in ("total_return_by_areas_tier", "net_return_by_areas_tier", "total_return_by_find_rental"):
                    t = hr[nm]
                    p(f"   {nm:30s} " + " ".join(f"{k}:{v['mean']}" for k, v in t["tiers"].items()) + f" | SA>CD {t['SA_beats_CD']} gap {t['gap_SA_minus_CD']}")
                if "reversion" in hr:
                    p(f"   reversion: {hr['reversion']}")
        p(f"sensitivity (share of areas changing tier, S areas leaving S): ")
        for n, rows in r["sensitivity"].items():
            worst = sorted(rows.items(), key=lambda kv: -kv[1][0])[:5]
            p(f"   {n}: worst {worst}")
        p(f"month-to-month churn: {r['churn']}")
        m = r["mix"]
        p(f"mix: corr 1y median vs repeat {m['corr_1y_median_vs_repeat']} (n {m['n_both_1y']}), 5y {m['corr_5y_median_vs_repeat']} (n {m['n_both_5y']}); mean |gap| 1y {m['mean_abs_gap_1y']} 5y {m['mean_abs_gap_5y']}; "
          f"gap>10pts 5y {m['share_gap_over_10pts_5y']}; opposite sign 1y {m['share_opposite_sign_1y']}; growth from median {m['published_growth_from_median_share']}")
        p(f"   largest 5y disagreements (name, median5, repeat5, new-build share now, 5y ago, sqft change): {m['largest_5y_disagreements']}")
        p(f"   city variants: {m['city']}")
        p(f"ticker: {r['ticker']}")
        if "stability" in r:
            for n, s in r["stability"].items():
                p(f"stability {n}: {s}")
        p("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES, action="append")
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--data", default=str(ROOT / "web" / "public" / "data"))
    ap.add_argument("--boot", type=int, default=100)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    log = lambda s: print(s, flush=True)  # noqa: E731
    res = {}
    for city in args.city or CITIES:
        res[city] = run_city(city, args, log)
        with open(os.path.join(args.out, "area_stress.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
    with open(os.path.join(args.out, "area_stress.txt"), "w", encoding="utf-8") as f:
        f.write(report(res))
    log(f"wrote {args.out}/area_stress.json and area_stress.txt")


if __name__ == "__main__":
    main()
