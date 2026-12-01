#!/usr/bin/env python3
"""Is a combined ("blended") 1-year / 5-year area price change better than today's change in median sale price?

    python3 tools/growth_blend.py --city philadelphia            # one city, everything (main, placebo, planted)
    python3 tools/growth_blend.py --city nyc --rs-gap 24 --confirm-only --tag sens-gap24 --no-placebo --no-planted
    python3 tools/growth_blend.py --report                       # combine the per-city JSON files into report.txt

Audit only. Reads store/ through the engine's loader (read-only, as tools/area_stress.py) and the published
web/public/data/<city>/areas.json; writes only to --out (default
/home/node/.devstate/realist-training/analysis/growth-blend). Standard library only. The pre-registration
(preregistration.md in --out) was written before any comparison was run and fixes every constant below.

Candidates (log changes): M median change (engine noise); X mix-adjusted (type x floor-area third); Xt (type only,
sensitivity); Xp (Philadelphia: X also holding today's interior-condition rating fixed); Rr / Rs sold-twice change
(BMN index, relaxed / site minimums); blends B(M,X), B(M,X,Rr), B(M,Xt), B(M,Xt,Rr), B(M,Xp,Rr) by generalised least
squares with cov(M,X) = rho se_M se_X (rho from a within-area bootstrap), R independent.
"""
import argparse
import bisect
import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

OUT = "/home/node/.devstate/realist-training/analysis/growth-blend"
STORE = ROOT / "store"
DATA = ROOT / "web" / "public" / "data"
CITIES = ("philadelphia", "nyc", "chicago")
SEED = 20261130
SPLITS = 200
BOOT_RHO = 100
CHOOSE_1Y = ("2022-12", "2023-12")
CONFIRM = ("2024-12", "latest")
AREA_MIN_SALES = 12
MIN_SALES = {1: 20, 5: 10}
CELL_MIN = 5            # a stratum needs this many sales in each window
REM_MIN = 2             # the remainder stratum needs this many in each window, else dropped
R_RELAXED = (20, 5, 3)  # pairs, half-pairs in each compared period, residual degrees of freedom
R_STRICT = (100, 25, 1)
R_TRUTH = (40, 10, 1)
RESOLD_DAYS = 3 * 365
SURE = 0.7
SPREAD_FLOOR = 1e-4
TRUTH_MIN_AREAS = 15
PASS_SHARE = 0.9
PLACEBO_REPS, PLACEBO_SPLITS, PLACEBO_SEED = 10, 40, 20261131
LAMBDAS = (0.0, 0.1, 0.2, 0.3, 0.5, 0.8)
PLANT_REPS, PLANT_SEED = 20, 20261132
BOOT_AREAS = 1000
COND_GROUP = {"1": "new", "2": "new", "3": "avg", "4": "avg", "5": "poor", "6": "poor", "7": "poor"}

BASE = ("M", "X", "Xt", "Xp", "Rr")
BLENDS = {"BMX": ("M", "X"), "BMXR": ("M", "X", "Rr"), "BMXt": ("M", "Xt"), "BMXtR": ("M", "Xt", "Rr"),
          "BMXpR": ("M", "Xp", "Rr")}
NAMES = {"M": "M median", "X": "X mix-adjusted", "Xt": "X type-only", "Xp": "X+ with condition",
         "Rr": "R relaxed", "Rs": "R site rule", "BMX": "B(M,X)", "BMXR": "B(M,X,R)", "BMXt": "B(M,Xt)",
         "BMXtR": "B(M,Xt,R)", "BMXpR": "B(M,X+,R)"}


# ---- small helpers -----------------------------------------------------------------------------------------------

def mi(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def mstr(i):
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def q(sorted_vals, p):
    pos = (len(sorted_vals) - 1) * p
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def spearman(x, y):
    return pearson(ranks(x), ranks(y))


def cov(x, y):
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / n


def mean(v):
    return sum(v) / len(v) if v else None


def pct(v, p):
    s = sorted(v)
    return q(s, p) if s else None


def inverse(a):
    """Gauss-Jordan inverse of a small square matrix, or None if singular."""
    n = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            return None
        m[c], m[piv] = m[piv], m[c]
        d = m[c][c]
        m[c] = [x / d for x in m[c]]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [row[n:] for row in m]


# ---- measures ----------------------------------------------------------------------------------------------------

def m_est(now_prices, bef_prices):
    """Today's figure: (log change in median, engine noise)."""
    from engine import analytics as A
    return A.growth1_noise(now_prices, bef_prices)


def x_est(items, cell_min=CELL_MIN, rem_min=REM_MIN):
    """Mix-adjusted change. items: [(window 0=now/1=before, log price, (finest key, ..., coarsest key))].
    Cells with >= cell_min sales in each window are strata, finest level first; the rest form one remainder stratum
    (kept with >= rem_min in each window). Fixed weights = pooled share. Returns (est, se) or None."""
    if not items:
        return None
    remaining = items
    strata = []
    for lev in range(len(items[0][2])):
        groups = defaultdict(lambda: ([], []))
        for it in remaining:
            groups[it[2][lev]][it[0]].append(it[1])
        keep = {k for k, (a, b) in groups.items() if len(a) >= cell_min and len(b) >= cell_min}
        if keep:
            strata.extend(groups[k] for k in sorted(keep))
            remaining = [it for it in remaining if it[2][lev] not in keep]
    a = [it[1] for it in remaining if it[0] == 0]
    b = [it[1] for it in remaining if it[0] == 1]
    if len(a) >= rem_min and len(b) >= rem_min:
        strata.append((a, b))
    if not strata:
        return None
    tot = sum(len(a) + len(b) for a, b in strata)
    est = var = 0.0
    for a, b in strata:
        a, b = sorted(a), sorted(b)
        ma, mb = q(a, 0.5), q(b, 0.5)
        res = sorted([x - ma for x in a] + [x - mb for x in b])
        sd = (q(res, 0.75) - q(res, 0.25)) / 1.349
        w = (len(a) + len(b)) / tot
        est += w * (ma - mb)
        var += w * w * (math.pi / 2) * sd * sd * (1 / len(a) + 1 / len(b))
    if var <= 0:
        return None
    return est, math.sqrt(var)


def r_fit(pairs, periods, back):
    """BMN index on (t1, t2, y) pairs; the log change from period last-back to last with its OLS standard error.
    Returns {"est", "se", "n", "h_last", "h_then", "dof"} or None."""
    last, then = periods - 1, periods - 1 - back
    if then < 0 or not pairs:
        return None
    half = [0] * periods
    for t1, t2, _ in pairs:
        half[t1] += 1
        half[t2] += 1
    if not half[last] or not half[then]:
        return None
    used = [t for t in range(periods) if half[t]]
    base, free = used[0], used[1:]
    col = {t: i for i, t in enumerate(free)}
    k = len(free)
    if k == 0:
        return None
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for t1, t2, y in pairs:
        i, j = col.get(t2), col.get(t1)
        if i is not None:
            xtx[i][i] += 1
            xty[i] += y
        if j is not None:
            xtx[j][j] += 1
            xty[j] -= y
        if i is not None and j is not None:
            xtx[i][j] -= 1
            xtx[j][i] -= 1
    inv = inverse(xtx)
    if inv is None:
        return None
    beta = [sum(inv[r][c] * xty[c] for c in range(k)) for r in range(k)]
    b = {t: beta[i] for t, i in col.items()}
    b[base] = 0.0
    ssr = sum((y - (b[t2] - b[t1])) ** 2 for t1, t2, y in pairs)
    n = len(pairs)
    dof = n - k
    c = [0.0] * k
    if last in col:
        c[col[last]] += 1
    if then in col:
        c[col[then]] -= 1
    v = sum(c[r] * inv[r][s] * c[s] for r in range(k) for s in range(k))
    se = math.sqrt(ssr / dof * v) if dof > 0 and v > 0 and ssr > 0 else None
    return {"est": b[last] - b[then], "se": se, "n": n, "h_last": half[last], "h_then": half[then], "dof": dof,
            "beta": b}


def r_ok(fit, mins):
    return (fit is not None and fit["se"] is not None and fit["n"] >= mins[0] and fit["h_last"] >= mins[1]
            and fit["h_then"] >= mins[1] and fit["dof"] >= mins[2])


def blend(ests, cov_m):
    """GLS combination of [(est, se)] with covariance matrix cov_m. A measure with a negative weight is dropped and the
    rest re-weighted. Returns (est, se, [weight per input])."""
    idx = list(range(len(ests)))
    while idx:
        sub = [[cov_m[i][j] for j in idx] for i in idx]
        inv = inverse(sub)
        if inv is None:
            idx = idx[:1]
            continue
        row = [sum(r) for r in inv]
        tot = sum(row)
        if tot <= 0:
            idx = idx[:1]
            continue
        w = [x / tot for x in row]
        if min(w) < 0 and len(idx) > 1:
            idx.pop(w.index(min(w)))
            continue
        full = [0.0] * len(ests)
        for i, wi in zip(idx, w):
            full[i] = wi
        return sum(full[i] * ests[i][0] for i in range(len(ests))), math.sqrt(1 / tot), full
    return None


def blends_for(base, rho):
    """All blend candidates from a dict of base measures {name: (est, se)}; rho: {"X": r, "Xt": r, "Xp": r}."""
    out = {}
    for name, parts in BLENDS.items():
        if base.get("M") is None or base.get(parts[1]) is None:
            continue
        use = [p for p in parts if base.get(p) is not None]
        ests = [base[p] for p in use]
        cm = [[0.0] * len(use) for _ in use]
        for i, p in enumerate(use):
            cm[i][i] = base[p][1] ** 2
        r = rho.get(use[1], 0.0)
        cm[0][1] = cm[1][0] = r * base["M"][1] * base[use[1]][1]
        got = blend(ests, cm)
        if got:
            out[name] = (got[0], got[1])
            out[name + "_w"] = {p: round(w, 3) for p, w in zip(use, got[2])}
    return out


def measures(sales, pairs, periods, back, has_cond, mins_r=R_RELAXED):
    """Every base measure for one area (sales: [(unit, window, log price, price, kX, kXt, kXp)];
    pairs: [(unit, t1, t2, y)]). Returns {name: (est, se)} (missing = absent) and the R fit."""
    out = {}
    now = [s[3] for s in sales if s[1] == 0]
    bef = [s[3] for s in sales if s[1] == 1]
    m = m_est(now, bef) if min(len(now), len(bef)) >= 2 else None
    if m:
        out["M"] = m
    for name, kidx in (("X", 4), ("Xt", 5)) + ((("Xp", 6),) if has_cond else ()):
        got = x_est([(s[1], s[2], s[kidx]) for s in sales])
        if got:
            out[name] = got
    fit = r_fit([p[1:] for p in pairs], periods, back) if pairs else None
    if r_ok(fit, mins_r):
        out["Rr"] = (fit["est"], fit["se"])
    return out, fit


# ---- data ----------------------------------------------------------------------------------------------------------

def repeat_pairs_p(rows, through, min_gap=12):
    """engine.analytics.repeat_pairs with the parcel kept (and the minimum gap a parameter): (t1, t2, y, key, parcel)."""
    from engine import analytics as A
    from engine.schema import COOP
    end = mi(through)
    by_parcel = defaultdict(list)
    first_month = None
    for r in rows:
        m = mi(r["month"])
        if m > end:
            continue
        first_month = m if first_month is None else min(first_month, m)
        if r["parcel"] and r["type"] != COOP:
            by_parcel[r["parcel"]].append((r["date"], m, r["price"], r["key"], r["address"]))
    if first_month is None:
        return [], 0
    span = end - first_month + 1
    periods = span // 12 + (1 if span % 12 >= 6 else 0)
    pairs = []
    for parcel, sales in by_parcel.items():
        if len(sales) < 2:
            continue
        sales.sort()
        clean = []
        for s in sales:
            if clean and s[2] == clean[-1][2] and s[1] - clean[-1][1] <= 3:
                continue
            clean.append(s)
        if len(clean) < 2 or len(clean) > A.RS_MAX_SALES:
            continue
        if len({A._unit(s[4]) for s in clean}) > 1:
            continue
        if any(b[1] - a[1] < 6 for a, b in zip(clean, clean[1:])):
            continue
        for a, b in zip(clean, clean[1:]):
            gap = b[1] - a[1]
            if gap < min_gap:
                continue
            y = math.log(b[2] / a[2])
            if abs(y) / (gap / 12) > A.RS_MAX_LOG_RATE:
                continue
            t1, t2 = periods - 1 - (end - a[1]) // 12, periods - 1 - (end - b[1]) // 12
            if t1 < 0:
                continue
            pairs.append((t1, t2, y, b[3], parcel))
    return pairs, periods


def load_city(city, log):
    import area_stress as AS
    rows = AS.load_rows(STORE, city)
    through = AS.complete_through(rows)
    cond = {}
    if city == "philadelphia":
        from engine.store import Store
        lk = Store(str(STORE)).read_lookup("philadelphia_characteristics")
        dates = defaultdict(list)
        import datetime as dt
        for r in rows:
            if r["parcel"]:
                dates[r["parcel"]].append(dt.date.fromisoformat(r["date"]).toordinal())
        for r in rows:
            g = COND_GROUP.get((lk.get(r["parcel"] or "") or {}).get("ic", ""), "unk")
            if g != "unk" and r["parcel"]:
                d = dt.date.fromisoformat(r["date"]).toordinal()
                if any(0 < x - d <= RESOLD_DAYS for x in dates[r["parcel"]]):
                    g = "unk"
            cond[r["id"]] = g
        del lk
    slim = [{"id": r["id"], "date": r["date"], "month": r["month"], "price": r["price"], "type": r["type"],
             "address": r["address"], "key": r["key"], "sqft": r["sqft"], "parcel": r["parcel"],
             "cond": cond.get(r["id"], "unk")} for r in rows if r["price"] > 0]
    del rows
    log(f"{city}: {len(slim):,} sales, complete through {through}")
    return slim, through


def prepare(rows, T, h, has_cond, rs_gap=12):
    """The dataset for one cut-off and horizon: {"areas": {key: {"sales", "pairs"}}, "periods", "back", ...}."""
    t = mi(T)
    now = (t - 11, t)
    bef = (t - 23, t - 12) if h == 1 else (t - 71, t - 60)
    sizes = defaultdict(list)
    win_rows = []
    for r in rows:
        if not r["key"]:
            continue
        m = mi(r["month"])
        w = 0 if now[0] <= m <= now[1] else 1 if bef[0] <= m <= bef[1] else None
        if w is None:
            continue
        win_rows.append((w, r))
        if r["sqft"]:
            sizes[r["type"]].append(r["sqft"])
    cuts = {}
    for typ, v in sizes.items():
        v.sort()
        cuts[typ] = (q(v, 1 / 3), q(v, 2 / 3)) if len(v) >= 30 else None

    def band(r):
        c = cuts.get(r["type"])
        if not r["sqft"] or not c:
            return "u"
        return "s" if r["sqft"] <= c[0] else "m" if r["sqft"] <= c[1] else "l"

    by_area = defaultdict(list)
    for w, r in win_rows:
        sz, cd = band(r), r["cond"]
        unit = r["parcel"] or f"s{r['id']}"
        by_area[r["key"]].append((unit, w, math.log(r["price"]), r["price"], ((r["type"], sz), (r["type"],)),
                                  ((r["type"],),), ((r["type"], sz, cd), (r["type"], cd), (r["type"],))))
    scored = {}
    for k, s in by_area.items():
        n_now = sum(1 for x in s if x[1] == 0)
        n_bef = len(s) - n_now
        if n_now >= AREA_MIN_SALES and min(n_now, n_bef) >= MIN_SALES[h]:
            scored[k] = {"sales": s, "pairs": []}
    pairs, periods = repeat_pairs_p([r for r in rows if mi(r["month"]) <= t], T, rs_gap)
    for t1, t2, y, key, parcel in pairs:
        if key in scored:
            scored[key]["pairs"].append((parcel, t1, t2, y))
    units = sorted({s[0] for a in scored.values() for s in a["sales"]} | {p[0] for a in scored.values() for p in a["pairs"]})
    uidx = {u: i for i, u in enumerate(units)}
    for a in scored.values():
        a["sales"] = [(uidx[s[0]],) + s[1:] for s in a["sales"]]
        a["pairs"] = [(uidx[p[0]],) + p[1:] for p in a["pairs"]]
    return {"T": T, "h": h, "areas": scored, "periods": periods, "back": h, "units": len(units), "has_cond": has_cond}


# ---- the comparison ------------------------------------------------------------------------------------------------

def bootstrap_rho(ds, draws, rnd):
    """Median over areas of the within-area correlation of M with X, Xt, Xp across bootstrap resamples of the area's
    sales (each window resampled separately)."""
    per = defaultdict(list)
    for key in sorted(ds["areas"]):
        sales = ds["areas"][key]["sales"]
        now = [s for s in sales if s[1] == 0]
        bef = [s for s in sales if s[1] == 1]
        draws_v = defaultdict(list)
        for _ in range(draws):
            samp = [now[rnd.randrange(len(now))] for _ in now] + [bef[rnd.randrange(len(bef))] for _ in bef]
            got, _ = measures(samp, [], ds["periods"], ds["back"], ds["has_cond"])
            if "M" not in got:
                continue
            for c in ("X", "Xt", "Xp"):
                if c in got:
                    draws_v[c].append((got["M"][0], got[c][0]))
        for c, v in draws_v.items():
            if len(v) >= draws // 2:
                r = pearson([a for a, _ in v], [b for _, b in v])
                if r is not None:
                    per[c].append(r)
    return {c: round(pct(v, 0.5), 3) for c, v in per.items() if v}


def full_sample(ds, rho):
    out = {}
    for key in sorted(ds["areas"]):
        a = ds["areas"][key]
        base, fit = measures(a["sales"], a["pairs"], ds["periods"], ds["back"], ds["has_cond"])
        if r_ok(fit, R_STRICT):
            base["Rs"] = (fit["est"], fit["se"])
        base.update(blends_for(base, rho))
        base["_n"] = (sum(1 for s in a["sales"] if s[1] == 0), sum(1 for s in a["sales"] if s[1] == 1), len(a["pairs"]))
        base["_fit"] = fit
        out[key] = base
    return out


def run_splits(ds, rho, splits, seed):
    """Every measure on both halves of each split. Returns [{key: (half A measures, half B measures, half A truth,
    half B truth)}]; a half's truth is its sold-twice change where it meets the truth minimums (R_TRUTH), else None."""
    rnd = random.Random(seed)
    res = []
    keys = sorted(ds["areas"])
    for _ in range(splits):
        bits = rnd.randbytes(max(1, ds["units"]))
        one = {}
        for key in keys:
            a = ds["areas"][key]
            halves = []
            for side in (0, 1):
                s = [x for x in a["sales"] if bits[x[0]] & 1 == side]
                p = [x for x in a["pairs"] if bits[x[0]] & 1 == side]
                base, fit = measures(s, p, ds["periods"], ds["back"], ds["has_cond"])
                base.update(blends_for(base, rho))
                base = {c: v for c, v in base.items() if not c.endswith("_w")}
                halves.append((base, fit["est"] if r_ok(fit, R_TRUTH) else None))
            one[key] = (halves[0][0], halves[1][0], halves[0][1], halves[1][1])
        res.append(one)
    return res


def candidates(has_cond):
    c = ["M", "X", "Xt", "BMX", "BMXR", "BMXt", "BMXtR"]
    return c + (["Xp", "BMXpR"] if has_cond else [])


def y1_sets(split, cands):
    return [k for k, (a, b, _, _) in split.items() if all(c in a and c in b for c in cands)]


def real_spreads(res, cands):
    """Real spread^2 per candidate: average over splits of the covariance across areas of half A and half B."""
    out = {}
    for c in cands + ["Rr"]:
        cs = []
        for sp in res:
            keys = [k for k, (a, b, _, _) in sp.items() if c in a and c in b]
            if len(keys) >= 5:
                cs.append(cov([sp[k][0][c][0] for k in keys], [sp[k][1][c][0] for k in keys]))
        out[c] = max(SPREAD_FLOOR, mean(cs)) if cs else None
    return out


def score_y1(res, cands, spreads, shrunk=False):
    """Per split: {cand: (spearman, mad x100)} on the common area set; per area: split-averaged |A-B| x100."""
    per_split, per_area = [], defaultdict(lambda: defaultdict(list))
    calib = defaultdict(lambda: [0.0, 0.0])
    zsq = defaultdict(list)
    for sp in res:
        keys = y1_sets(sp, cands)
        if len(keys) < 5:
            continue
        row = {}
        for c in cands:
            xa = [sp[k][0][c][0] for k in keys]
            xb = [sp[k][1][c][0] for k in keys]
            if shrunk:
                ra = spreads[c]
                ma, mb = mean(xa), mean(xb)
                xa = [ma + ra / (ra + sp[k][0][c][1] ** 2) * (x - ma) for k, x in zip(keys, xa)]
                xb = [mb + ra / (ra + sp[k][1][c][1] ** 2) * (x - mb) for k, x in zip(keys, xb)]
            d = [abs(x - y) * 100 for x, y in zip(xa, xb)]
            row[c] = (spearman(xa, xb), mean(d))
            for k, dd in zip(keys, d):
                per_area[c][k].append(dd)
            if not shrunk:
                calib[c][0] += sum((x - y) ** 2 for x, y in zip(xa, xb))
                calib[c][1] += sum(sp[k][0][c][1] ** 2 + sp[k][1][c][1] ** 2 for k in keys)
                zsq[c].extend((x - y) ** 2 / (sp[k][0][c][1] ** 2 + sp[k][1][c][1] ** 2) for k, x, y in zip(keys, xa, xb))
        row["_n"] = len(keys)
        per_split.append(row)
    # noise check: squared half-difference over summed half-noise^2; 1 = noise figure right. "mean" is the ratio of
    # sums (outlier-driven), "median" the median ratio over the chi-square(1) median 0.4549 (robust)
    cal = {c: {"mean": round(v[0] / v[1], 3), "median": round(pct(zsq[c], 0.5) / 0.4549, 3)} for c, v in calib.items() if v[1] > 0}
    return per_split, {c: {k: mean(v) for k, v in d.items()} for c, d in per_area.items()}, cal


def score_y2(res, cands):
    """Held-out sold-twice change: candidates on one half vs R on the other half's pairs (truth minimums)."""
    per_split, per_area = [], defaultdict(lambda: defaultdict(list))
    for sp in res:
        dirs = []
        for cand_side, truth_side in ((0, 1), (1, 0)):
            keys = [k for k, v in sp.items() if v[2 + truth_side] is not None and all(c in v[cand_side] for c in cands)]
            if len(keys) < 5:
                dirs.append(None)
                continue
            truth = [sp[k][2 + truth_side] for k in keys]
            mt = mean(truth)
            row = {}
            for c in cands:
                est = [sp[k][cand_side][c][0] for k in keys]
                me = mean(est)
                err = [abs((e - me) - (t - mt)) * 100 for e, t in zip(est, truth)]
                row[c] = (pearson(est, truth), mean(err))
                for k, e in zip(keys, err):
                    per_area[c][k].append(e)
            row["_n"] = len(keys)
            dirs.append(row)
        ok = [d for d in dirs if d]
        if not ok:
            per_split.append({"_n": 0})
            continue
        row = {"_n": mean([d["_n"] for d in ok])}
        for c in cands:
            cs = [d[c][0] for d in ok if d[c][0] is not None]
            row[c] = (mean(cs) if cs else None, mean([d[c][1] for d in ok]))
        per_split.append(row)
    return per_split, {c: {k: mean(v) for k, v in d.items()} for c, d in per_area.items()}


def boot_diff(per_area_c, per_area_ref, rnd, draws=BOOT_AREAS):
    """Mean over areas of (candidate - reference) with a 95% bootstrap interval over areas."""
    keys = sorted(set(per_area_c) & set(per_area_ref))
    if len(keys) < 3:
        return None
    d = [per_area_c[k] - per_area_ref[k] for k in keys]
    bs = sorted(mean([d[rnd.randrange(len(d))] for _ in d]) for _ in range(draws))
    return {"diff": round(mean(d), 3), "lo": round(q(bs, 0.025), 3), "hi": round(q(bs, 0.975), 3), "areas": len(keys)}


def compare(y1, y2, cand, ref="M"):
    """Decision parts at one date: (a) share of splits beating ref on Spearman and on MAD; (b) not worse on y2."""
    ok1 = [r for r in y1 if cand in r and ref in r and r[cand][0] is not None and r[ref][0] is not None]
    sp_share = mean([1.0 if r[cand][0] > r[ref][0] else 0.0 for r in ok1]) if ok1 else None
    mad_share = mean([1.0 if r[cand][1] < r[ref][1] else 0.0 for r in ok1]) if ok1 else None
    ok2 = [r for r in y2 if r.get("_n") and cand in r and ref in r]
    n_truth = pct([r["_n"] for r in y2], 0.5) if y2 else 0
    corr_ok = [r for r in ok2 if r[cand][0] is not None and r[ref][0] is not None]
    corr_share = mean([1.0 if r[cand][0] >= r[ref][0] else 0.0 for r in corr_ok]) if corr_ok else None
    mae_share = mean([1.0 if r[cand][1] <= r[ref][1] else 0.0 for r in ok2]) if ok2 else None
    a = sp_share is not None and mad_share is not None and sp_share >= PASS_SHARE and mad_share >= PASS_SHARE
    b = (n_truth or 0) >= TRUTH_MIN_AREAS and corr_share is not None and mae_share is not None and corr_share >= 0.5 and mae_share >= 0.5
    return {"y1_spearman_share": sp_share, "y1_mad_share": mad_share, "y2_corr_share": corr_share,
            "y2_mae_share": mae_share, "y2_areas": n_truth, "a": a, "b": b, "pass": a and b}


def summarise_y(y, cands):
    out = {}
    for c in cands:
        sp = [r[c][0] for r in y if c in r and r[c][0] is not None]
        md = [r[c][1] for r in y if c in r and r[c][1] is not None]
        out[c] = {"corr": round(mean(sp), 4) if sp else None, "corr_lo": round(pct(sp, 0.025), 4) if sp else None,
                  "corr_hi": round(pct(sp, 0.975), 4) if sp else None,
                  "abs": round(mean(md), 3) if md else None}
    out["_areas"] = pct([r["_n"] for r in y if r.get("_n")], 0.5) if y else None
    return out


def evaluate(ds, rho, splits, seed, has_cond, full=None, extra_rs=True):
    """Yardsticks 1, 2, 4 and effect sizes for one dataset. Returns a JSON-able dict."""
    cands = candidates(has_cond)
    t0 = time.time()
    res = run_splits(ds, rho, splits, seed)
    t_split = time.time() - t0
    spreads = real_spreads(res, cands)
    y1, y1_area, calib = score_y1(res, cands, spreads)
    y1s, _, _ = score_y1(res, cands, spreads, shrunk=True)
    y2, y2_area = score_y2(res, cands)
    rnd = random.Random(seed + 7)
    out = {"splits": splits, "seconds_splits": round(t_split, 1), "rho": rho,
           "real_spread": {c: round(math.sqrt(v), 4) if v else None for c, v in spreads.items()},
           "y1": summarise_y(y1, cands), "y1_shrunk": summarise_y(y1s, cands), "y2": summarise_y(y2, cands),
           "calibration": calib, "vs_M": {}, "vs_M_shrunk": {}, "effects": {}, "plus_vs_std": {}}
    for c in cands:
        if c == "M":
            continue
        out["vs_M"][c] = compare(y1, y2, c)
        out["vs_M_shrunk"][c] = compare(y1s, y2, c)
        sp_d = [r[c][0] - r["M"][0] for r in y1 if r[c][0] is not None and r["M"][0] is not None]
        out["effects"][c] = {
            "y1_spearman_diff": {"diff": round(mean(sp_d), 4), "lo": round(pct(sp_d, 0.025), 4), "hi": round(pct(sp_d, 0.975), 4)} if sp_d else None,
            "y1_mad_diff_pp": boot_diff(y1_area[c], y1_area["M"], rnd),
            "y2_mae_diff_pp": boot_diff(y2_area.get(c, {}), y2_area.get("M", {}), rnd)}
    if has_cond:
        out["plus_vs_std"]["Xp_vs_X"] = compare(y1, y2, "Xp", "X")
        out["plus_vs_std"]["BMXpR_vs_BMXR"] = compare(y1, y2, "BMXpR", "BMXR")
    if full is not None:   # coverage: weight >= 0.7 under each candidate's own real spread and full-sample noise
        cov_out = {}
        for c in cands:
            ws = {k: spreads[c] / (spreads[c] + v[c][1] ** 2) for k, v in full.items() if c in v and spreads[c]}
            cov_out[c] = {"scored": len(full), "with_figure": len(ws), "filled": sum(1 for w in ws.values() if w >= SURE),
                          "rough": sum(1 for w in ws.values() if w < SURE) + (len(full) - len(ws))}
        out["coverage"] = cov_out
        out["weights"] = {c: {k: round(spreads[c] / (spreads[c] + v[c][1] ** 2), 4) for k, v in full.items() if c in v and spreads[c]}
                          for c in cands}
        if extra_rs:   # strict R on its own areas, vs M on the same areas (information only)
            rs_keys = [k for k, v in full.items() if "Rs" in v]
            rows = []
            for sp in res:
                keys = [k for k in rs_keys if "Rr" in sp[k][0] and "Rr" in sp[k][1] and "M" in sp[k][0] and "M" in sp[k][1]]
                if len(keys) >= 5:
                    rows.append({c: (spearman([sp[k][0][c][0] for k in keys], [sp[k][1][c][0] for k in keys]),
                                     mean([abs(sp[k][0][c][0] - sp[k][1][c][0]) * 100 for k in keys])) for c in ("Rr", "M")}
                                | {"_n": len(keys)})
            out["r_site_rule"] = {"areas_full": len(rs_keys), **summarise_y(rows, ["Rr", "M"])}
    return out


# ---- placebo -------------------------------------------------------------------------------------------------------

def shuffled(ds, rnd):
    """Whole sale records shuffled across areas within each window, pairs shuffled across areas; counts kept."""
    keys = sorted(ds["areas"])
    new = {k: {"sales": [], "pairs": []} for k in keys}
    for w in (0, 1):
        pool = [s for k in keys for s in ds["areas"][k]["sales"] if s[1] == w]
        rnd.shuffle(pool)
        i = 0
        for k in keys:
            n = sum(1 for s in ds["areas"][k]["sales"] if s[1] == w)
            new[k]["sales"].extend(pool[i:i + n])
            i += n
    pool = [p for k in keys for p in ds["areas"][k]["pairs"]]
    rnd.shuffle(pool)
    i = 0
    for k in keys:
        n = len(ds["areas"][k]["pairs"])
        new[k]["pairs"] = pool[i:i + n]
        i += n
    return dict(ds, areas=new)


def placebo(ds, rho, has_cond, log):
    rnd = random.Random(PLACEBO_SEED)
    reps = []
    for r in range(PLACEBO_REPS):
        sds = shuffled(ds, rnd)
        ev = evaluate(sds, rho, PLACEBO_SPLITS, PLACEBO_SEED + 100 + r, has_cond)
        reps.append({c: v for c, v in ev["vs_M"].items()})
        log(f"    placebo {r + 1}/{PLACEBO_REPS}")
    cands = [c for c in candidates(has_cond) if c != "M"]
    return {c: {"passes": sum(1 for x in reps if x[c]["pass"]), "a": sum(1 for x in reps if x[c]["a"]),
                "b": sum(1 for x in reps if x[c]["b"]),
                "mad_share_mean": round(mean([x[c]["y1_mad_share"] for x in reps]), 3),
                "spearman_share_mean": round(mean([x[c]["y1_spearman_share"] for x in reps]), 3),
                "reps": PLACEBO_REPS} for c in cands}


# ---- planted truth -------------------------------------------------------------------------------------------------

def tv_distance(sales, kidx=6):
    """Total-variation distance between the finest-stratum shares of the two windows."""
    a, b = defaultdict(int), defaultdict(int)
    for s in sales:
        (a if s[1] == 0 else b)[s[kidx][0]] += 1
    na, nb = sum(a.values()), sum(b.values())
    if not na or not nb:
        return None
    return 0.5 * sum(abs(a[k] / na - b[k] / nb) for k in set(a) | set(b))


def null_tv(sales, rnd, draws=20, kidx=6):
    n_now = sum(1 for s in sales if s[1] == 0)
    out = []
    for _ in range(draws):
        pool = list(sales)
        rnd.shuffle(pool)
        out.append(tv_distance([(s[0], 0 if i < n_now else 1) + s[2:] for i, s in enumerate(pool)], kidx))
    return mean([x for x in out if x is not None])


def planted(ds, rho, has_cond, s_city, log):
    """Synthetic areas with a known like-for-like change and an imposed mix shift; how well each candidate recovers
    the planted change. See preregistration.md, addendum A2."""
    rnd = random.Random(PLANT_SEED)
    cands = candidates(has_cond)
    keys = sorted(ds["areas"])
    kfin = 6 if has_cond else 4
    pools, fits = {}, {}
    for k in keys:
        a = ds["areas"][k]
        bef = [s for s in a["sales"] if s[1] == 1]
        lps = [s[2] for s in bef]
        mu = mean(lps)
        sd = math.sqrt(mean([(x - mu) ** 2 for x in lps])) or 1.0
        smed = defaultdict(list)
        for s in bef:
            smed[s[kfin][0]].append(s[2])
        smed = {kk: q(sorted(v), 0.5) for kk, v in smed.items()}
        z_s = [(smed[s[kfin][0]] - mu) / sd for s in bef]
        z_i = [(s[2] - mu) / sd for s in bef]
        n_now = sum(1 for s in a["sales"] if s[1] == 0)
        fit = r_fit([p[1:] for p in a["pairs"]], ds["periods"], ds["back"]) if a["pairs"] else None
        resid = None
        if fit is not None and fit["dof"] > 0:
            b = fit["beta"]
            resid = [p[3] - (b.get(p[2], 0.0) - b.get(p[1], 0.0)) for p in a["pairs"] if p[1] in b and p[2] in b]
        pools[k] = (bef, z_s, z_i, n_now, len(bef))
        fits[k] = resid
    last = ds["periods"] - 1
    out = {}
    for kind in ("between", "within"):
        for lam in LAMBDAS:
            reps = []
            for rep in range(PLANT_REPS):
                g = {k: rnd.gauss(0, s_city) for k in keys}
                est, tvs, mixeff = defaultdict(dict), [], []
                for k in keys:
                    bef, z_s, z_i, n_now, n_bef = pools[k]
                    z = z_s if kind == "between" else z_i
                    d = 1 if rnd.random() < 0.5 else -1
                    wts = [math.exp(lam * d * x) for x in z]
                    tot = sum(wts)
                    cum, acc = [], 0.0
                    for w_ in wts:
                        acc += w_ / tot
                        cum.append(acc)
                    now_s = [bef[min(len(bef) - 1, bisect.bisect_left(cum, rnd.random()))] for _ in range(n_now)]
                    bef_s = [bef[rnd.randrange(n_bef)] for _ in range(n_bef)]
                    sales = [(s[0], 0, s[2] + g[k], s[3] * math.exp(g[k])) + s[4:] for s in now_s] + [(s[0], 1) + s[2:] for s in bef_s]
                    pairs = []
                    resid = fits[k]
                    if resid:
                        for p in ds["areas"][k]["pairs"]:
                            def lev(t):
                                if ds["back"] == 1:
                                    return g[k] if t == last else 0.0
                                return g[k] * max(0, t - (last - 5)) / 5
                            pairs.append((p[0], p[1], p[2], resid[rnd.randrange(len(resid))] + lev(p[2]) - lev(p[1])))
                    base, _ = measures(sales, pairs, ds["periods"], ds["back"], has_cond)
                    base.update(blends_for(base, rho))
                    for c in cands:
                        if c in base:
                            est[c][k] = base[c][0]
                    tv = tv_distance(sales, kfin)
                    if tv is not None:
                        tvs.append(tv)
                    if "M" in base:
                        mixeff.append(abs(base["M"][0] - g[k]) * 100)
                row = {}
                common = [k for k in keys if all(k in est[c] for c in cands)]
                for c in cands:
                    e = [est[c][k] for k in common]
                    tr = [g[k] for k in common]
                    row[c] = (mean([abs(x - y) * 100 for x, y in zip(e, tr)]), spearman(e, tr))
                row["_tv"] = pct(tvs, 0.5)
                row["_mixeff"] = pct(mixeff, 0.5)
                reps.append(row)
            summ = {"tv_median": round(mean([r["_tv"] for r in reps]), 4),
                    "abs_M_minus_truth_median_pp": round(mean([r["_mixeff"] for r in reps]), 2)}
            for c in cands:
                maes = [r[c][0] for r in reps]
                sps = [r[c][1] for r in reps if r[c][1] is not None]
                summ[c] = {"mae": round(mean(maes), 3), "mae_lo": round(pct(maes, 0.025), 3), "mae_hi": round(pct(maes, 0.975), 3),
                           "spearman": round(mean(sps), 3) if sps else None,
                           "beats_M_share": round(mean([1.0 if r[c][0] < r["M"][0] else 0.0 for r in reps]), 3)}
            best = min((c for c in cands if c != "M"), key=lambda c: summ[c]["mae"])
            summ["best_other"] = best
            summ["M_clearly_worse"] = summ[best]["beats_M_share"] >= 0.95
            out[f"{kind}:{lam}"] = summ
            log(f"    planted {kind} lambda {lam}: M {summ['M']['mae']} best {best} {summ[best]['mae']} tv {summ['tv_median']}")
    real_tv, nulls = [], []
    for k in keys:
        a = ds["areas"][k]["sales"]
        tv = tv_distance(a, kfin)
        if tv is not None:
            real_tv.append(tv)
            nulls.append(null_tv(a, rnd, 20, kfin))
    out["real"] = {"tv_q": [round(pct(real_tv, p), 4) for p in (0.25, 0.5, 0.75, 0.9)],
                   "null_tv_q": [round(pct(nulls, p), 4) for p in (0.25, 0.5, 0.75, 0.9)],
                   "tv_minus_null_q": [round(pct([a - b for a, b in zip(real_tv, nulls)], p), 4) for p in (0.25, 0.5, 0.75, 0.9)],
                   "tv_values": real_tv, "s_city": s_city}
    return out


# ---- today's weights, tiers, examples ------------------------------------------------------------------------------

def todays_weights(ds):
    """The engine's own weights for M (1-year: half-sample spread; 5-year: method of moments) on this dataset."""
    from engine import stats as S
    keys = sorted(ds["areas"])
    noise, samples = {}, {}
    for k in keys:
        s = ds["areas"][k]["sales"]
        now = [x[3] for x in s if x[1] == 0]
        bef = [x[3] for x in s if x[1] == 1]
        noise[k] = m_est(now, bef)
        samples[k] = (now, bef)
    ks = [k for k in keys if noise[k]]
    real, ws = S.shrink_weights([noise[k][0] for k in ks], [noise[k][1] for k in ks])
    if ds["h"] == 1:
        split = S.half_sample_spread([samples[k] for k in ks])
        real, ws = split, [split / (split + noise[k][1] ** 2) for k in ks]
    return dict(zip(ks, ws)), real


def tier_changes(city, full, weights_by_cand, cands):
    import scorecard as SC
    doc = json.load(open(DATA / city / "areas.json", encoding="utf-8"))
    areas = doc["areas"]
    base = SC.area_standings(areas)
    out = {}
    for c in cands:
        mod = []
        for a in areas:
            b = dict(a)
            v = full.get(a["key"])
            if v and c in v and a["key"] in weights_by_cand.get(c, {}):
                b["change5y"] = round((math.exp(v[c][0]) - 1) * 100, 1)
                b["change5yWeight"] = round(weights_by_cand[c][a["key"]], 3)
            mod.append(b)
        st = SC.area_standings(mod)
        diffs = [(a["key"], base[a["key"]]["tier"], st[a["key"]]["tier"]) for a in areas if base[a["key"]]["tier"] != st[a["key"]]["tier"]]
        out[c] = {"changed": len(diffs), "areas": len(areas), "examples": diffs[:8]}
    return out


def example(key, v, w_m, w_c, rho, city_m):
    return {"area": key, "sales_now": v["_n"][0], "sales_before": v["_n"][1], "pairs": v["_n"][2],
            **{c: [round(v[c][0] * 100, 1), round(v[c][1] * 100, 1)] for c in ("M", "X", "Xt", "Xp", "Rr", "Rs", "BMX", "BMXR", "BMXpR") if c in v},
            "blend_weights_BMXR": v.get("BMXR_w"), "blend_weights_BMXpR": v.get("BMXpR_w"), "rho": rho,
            "weight_M": round(w_m, 3) if w_m is not None else None, "weight_blend": round(w_c, 3) if w_c is not None else None,
            "city_mean_M": round(city_m * 100, 1)}


ORDER = ("X", "BMX", "BMXR")
ORDER_T = ("Xt", "BMXt", "BMXtR")


def verdict(city_res, h, order=ORDER, key="vs_M", plus=True):
    """The pre-registered rule on the confirm dates: the simplest candidate passing on both, or "M" (keep)."""
    dates = [f"{d}:{h}y" for d in CONFIRM]
    if not all(d in city_res["dates"] for d in dates):
        return None, {}
    detail = {c: [city_res["dates"][d][key][c]["pass"] for d in dates] for c in order}
    chosen = next((c for c in order if all(detail[c])), "M")
    if plus and city_res["city"] == "philadelphia" and chosen in ("X", "BMXR"):
        pc, rule = ("Xp", "Xp_vs_X") if chosen == "X" else ("BMXpR", "BMXpR_vs_BMXR")
        if all(city_res["dates"][d][key][pc]["pass"] and city_res["dates"][d]["plus_vs_std"][rule]["pass"] for d in dates):
            chosen = pc
    return chosen, detail


def f(x, d=2):
    return "-" if x is None else f"{x:.{d}f}" if isinstance(x, float) else str(x)


def report(out):
    res = {}
    for c in CITIES:
        pth = Path(out) / f"{c}.json"
        if pth.exists():
            res[c] = json.load(open(pth, encoding="utf-8"))
    sens = {c: json.load(open(Path(out) / f"sens-gap24-{c}.json", encoding="utf-8"))
            for c in CITIES if (Path(out) / f"sens-gap24-{c}.json").exists()}
    L = []
    w = L.append
    w("GROWTH BLEND - results (tools/growth_blend.py; rule fixed in preregistration.md)")
    w("All changes in log points x 100 (about %). Y1 = split-half repeatability (Spearman between halves, mean abs")
    w("difference between halves); Y2 = agreement with the held-out sold-twice change (Pearson, mean abs error after")
    w("removing each measure's mean). 'beat%' = share of splits in which the candidate beats M.")
    summary = {"verdicts": {}, "sensitivity": {}}
    for c, r in res.items():
        w("")
        w("=" * 110)
        w(f"{c.upper()}  (complete through {r['through']})")
        for h in (1, 5):
            v, det = verdict(r, h)
            vt, _ = verdict(r, h, ORDER_T, plus=False)
            vs, _ = verdict(r, h, key="vs_M_shrunk")
            vg, _ = verdict(sens[c], h) if c in sens else (None, {})
            summary["verdicts"][f"{c}:{h}y"] = v
            summary["sensitivity"][f"{c}:{h}y"] = {"type_only_strata": vt, "shrunk_y1": vs, "pairs_24_months": vg}
            w("")
            w(f"-- {h}-year change.  VERDICT (pre-registered rule, confirm dates): {'keep M' if v == 'M' else NAMES.get(v, v)}")
            w(f"   per candidate, pass on [2024-12, latest]: " + ", ".join(f"{NAMES[k]} {d}" for k, d in det.items()))
            w(f"   sensitivity: type-only strata -> {NAMES.get(vt, vt) if vt != 'M' else 'keep M'}; Y1 on shrunk figure -> "
              f"{NAMES.get(vs, vs) if vs != 'M' else 'keep M'}; pairs >= 24 months -> {('keep M' if vg == 'M' else NAMES.get(vg, vg)) if vg else 'not run'}")
            for tag, e in r["dates"].items():
                if not tag.endswith(f":{h}y"):
                    continue
                role = "CONFIRM" if tag.split(":")[0] in CONFIRM else "choose"
                w("")
                w(f"   {tag} [{role}] T={e['T']}  scored areas {e['scored']}  Y1 areas ~{f(e['y1']['_areas'], 0)}  "
                  f"Y2 truth areas ~{f(e['y2']['_areas'], 1)}  rho(M,X)={e['rho'].get('X')} rho(M,Xt)={e['rho'].get('Xt')} rho(M,X+)={e['rho'].get('Xp')}")
                w(f"   {'candidate':20s} {'Y1 rho':>7s} {'Y1 absdiff':>10s} {'beat% rho':>9s} {'beat% abs':>9s} {'Y2 corr':>8s} {'Y2 MAE':>7s} "
                  f"{'>=M corr%':>9s} {'<=M MAE%':>8s} {'pass':>5s} {'filled':>6s} {'spread':>6s} {'noise ratio mean/median':>22s}")
                for cand in candidates(c == "philadelphia"):
                    y1, y2, cmp_ = e["y1"][cand], e["y2"][cand], e["vs_M"].get(cand, {})
                    cal = e["calibration"].get(cand, {})
                    w(f"   {NAMES[cand]:20s} {f(y1['corr'], 3):>7s} {f(y1['abs']):>10s} {f(cmp_.get('y1_spearman_share')):>9s} {f(cmp_.get('y1_mad_share')):>9s} "
                      f"{f(y2['corr'], 3):>8s} {f(y2['abs']):>7s} {f(cmp_.get('y2_corr_share')):>9s} {f(cmp_.get('y2_mae_share')):>8s} "
                      f"{('yes' if cmp_.get('pass') else 'no') if cmp_ else '':>5s} {e['coverage'][cand]['filled']:>6d} {f(e['real_spread'].get(cand), 3):>6s} "
                      f"{f(cal.get('mean')):>10s}/{f(cal.get('median'))}")
                w(f"   today (engine weights): filled {e['today']['filled']} of {e['today']['with_figure']}; real spread {e['today']['real_spread']}"
                  + (f"; matches published: weights {e['check_vs_published']['weights_match']}/{e['check_vs_published']['weights_compared']}, "
                     f"changes {e['check_vs_published']['change_match']}/{e['check_vs_published']['change_compared']}" if e.get("check_vs_published") else ""))
                rs = e.get("r_site_rule")
                if rs and rs.get("M"):
                    w(f"   R at the site's rule (info): {rs['areas_full']} areas; on them Y1 rho R {f(rs['Rr']['corr'], 3)} vs M {f(rs['M']['corr'], 3)}, "
                      f"absdiff R {f(rs['Rr']['abs'])} vs M {f(rs['M']['abs'])}")
                if c == "philadelphia":
                    for rule, cmp_ in e["plus_vs_std"].items():
                        w(f"   X+ check {rule}: beat% rho {f(cmp_['y1_spearman_share'])}, abs {f(cmp_['y1_mad_share'])}, Y2 corr {f(cmp_['y2_corr_share'])}, MAE {f(cmp_['y2_mae_share'])} -> {'pass' if cmp_['pass'] else 'no'}")
                w("   effect sizes vs M (candidate minus M; 95% interval): Y1 absdiff pp [bootstrap over areas] | Y1 Spearman [over splits] | Y2 MAE pp [bootstrap over areas]")
                for cand, ef in e["effects"].items():
                    a, b_, c2 = ef["y1_mad_diff_pp"], ef["y1_spearman_diff"], ef["y2_mae_diff_pp"]
                    w(f"     {NAMES[cand]:20s} {f(a['diff']) if a else '-':>6s} [{f(a['lo']) if a else '-'}, {f(a['hi']) if a else '-'}] | "
                      f"{f(b_['diff'], 3) if b_ else '-':>6s} [{f(b_['lo'], 3) if b_ else '-'}, {f(b_['hi'], 3) if b_ else '-'}] | "
                      f"{f(c2['diff']) if c2 else '-':>6s} [{f(c2['lo']) if c2 else '-'}, {f(c2['hi']) if c2 else '-'}] ({c2['areas'] if c2 else 0} areas)")
                if e.get("signs"):
                    sg = e["signs"]
                    w(f"   signs (areas with M, X and relaxed R: {sg['areas_with_all_three']}): not all the same sign {sg['raw_not_all_same']}; "
                      f"relative to the city {sg['vs_city_not_all_same']}; M vs R opposite {sg['M_vs_R_opposite']}; M vs X opposite {sg['M_vs_X_opposite']}")
                if e.get("tiers"):
                    w("   fixed Area tier changes if this candidate's 5-year figure and weight replaced change5y (not applied): "
                      + ", ".join(f"{NAMES[k]} {v['changed']}/{v['areas']}" for k, v in e["tiers"].items()))
                if e.get("placebo"):
                    w("   PLACEBO (sales shuffled across areas; 10 replicates x 40 splits): passes of the rule at this date / parts a, b / mean beat% abs, rho")
                    for cand, pv in e["placebo"].items():
                        w(f"     {NAMES[cand]:20s} pass {pv['passes']}/{pv['reps']}  a {pv['a']}  b {pv['b']}  abs {pv['mad_share_mean']}  rho {pv['spearman_share_mean']}")
                if e.get("planted"):
                    pl = e["planted"]
                    w(f"   PLANTED TRUTH (s_city {pl['real']['s_city']}; 20 replicates): mean abs error vs planted change, pp [95% over replicates]; Spearman")
                    for kind in ("between", "within"):
                        for lam in LAMBDAS:
                            sm = pl[f"{kind}:{lam}"]
                            w(f"     {kind:7s} lambda {lam:<4} tv {sm['tv_median']:.3f} |M-truth| med {sm['abs_M_minus_truth_median_pp']:5.2f}  "
                              + "  ".join(f"{k} {sm[k]['mae']:.2f}" for k in candidates(c == "philadelphia"))
                              + f"  best {sm['best_other']} beats M in {sm[sm['best_other']]['beats_M_share']:.2f} -> M clearly worse: {'yes' if sm['M_clearly_worse'] else 'no'}")
                    rl = pl["real"]
                    w(f"     real areas: stratum-share distance quartiles/90th {rl['tv_q']}; sampling-only {rl['null_tv_q']}; excess {rl['tv_minus_null_q']}")
                    for kind in ("between", "within"):
                        thr = next((lam for lam in LAMBDAS if pl[f"{kind}:{lam}"]["M_clearly_worse"]), None)
                        if thr is None:
                            w(f"     {kind}: M is not clearly worse at any planted shift tried")
                        else:
                            tv = pl[f"{kind}:{thr}"]["tv_median"]
                            share = mean([1.0 if x >= tv else 0.0 for x in rl["tv_values"]])
                            w(f"     {kind}: M clearly worse from lambda {thr} (typical distance {tv:.3f}); real areas at or above that distance: {share:.0%}")
                if e.get("examples"):
                    w("   WORKED EXAMPLES (latest 1-year; [estimate, noise] x100):")
                    for ex in e["examples"]:
                        w("     " + json.dumps(ex))
                w(f"   seconds: {e['seconds']}")
            if v is not None:
                w("")
    if any(r["dates"].get(f"{d}:1y") for r in res.values() for d in CHOOSE_1Y):
        w("")
        w("Y3 - candidate order by Y1 Spearman (best first) and by Y2 error (best first), 1-year:")
        for c, r in res.items():
            for tag in [f"{d}:1y" for d in CHOOSE_1Y + CONFIRM]:
                e = r["dates"].get(tag)
                if not e:
                    continue
                cands = candidates(c == "philadelphia")
                o1 = sorted(cands, key=lambda k: -(e["y1"][k]["corr"] or -9))
                o2 = sorted(cands, key=lambda k: e["y2"][k]["abs"] if e["y2"][k]["abs"] is not None else 99)
                w(f"   {c:12s} {tag:12s} Y1: {' > '.join(o1)}")
                w(f"   {'':12s} {'':12s} Y2: {' > '.join(o2)}")
    text = "\n".join(L) + "\n"
    with open(Path(out) / "report.txt", "w", encoding="utf-8") as fh:
        fh.write(text)
    with open(Path(out) / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    print(text)


# ---- driver --------------------------------------------------------------------------------------------------------

def run_city(city, args, log):
    t0 = time.time()
    rows, through = load_city(city, log)
    has_cond = city == "philadelphia"
    pub = json.load(open(DATA / city / "areas.json", encoding="utf-8"))
    s_city = {1: pub["cityGrowth"]["spread1"], 5: pub["cityGrowth"]["spread5"]}
    plan = []
    for T in (CHOOSE_1Y + CONFIRM) if not args.confirm_only else CONFIRM:
        plan.append((T, 1))
    for T in CONFIRM:
        plan.append((T, 5))
    path = Path(args.out) / (f"{args.tag}-{city}.json" if args.tag else f"{city}.json")
    result = {"city": city, "through": through, "args": vars(args), "dates": {}}
    if args.resume and path.exists():   # keep dates already finished by an interrupted run with the same settings
        result["dates"] = json.load(open(path, encoding="utf-8"))["dates"]
    for T, h in plan:
        Tm = through if T == "latest" else T
        tag = f"{T}:{h}y"
        if tag in result["dates"]:
            log(f"  {city} {tag}: kept from the earlier run")
            continue
        t1 = time.time()
        ds = prepare(rows, Tm, h, has_cond, args.rs_gap)
        log(f"  {city} {tag} (T={Tm}): {len(ds['areas'])} scored areas, {sum(len(a['pairs']) for a in ds['areas'].values())} pairs, periods {ds['periods']}")
        rho = bootstrap_rho(ds, args.boot, random.Random(SEED + h))
        t_rho = time.time() - t1
        t2 = time.time()
        full = full_sample(ds, rho)
        t_full = time.time() - t2
        ev = evaluate(ds, rho, args.splits, SEED + (1000 if h == 5 else 0) + mi(Tm), has_cond, full)
        ev["T"], ev["scored"] = Tm, len(ds["areas"])
        ev["seconds"] = {"rho_bootstrap": round(t_rho, 1), "full_sample": round(t_full, 2), "splits": ev["seconds_splits"]}
        ev["full"] = {k: {c: [round(x[0], 5), round(x[1], 5)] for c, x in v.items() if isinstance(x, tuple)} | {"_n": v["_n"]} for k, v in full.items()}
        tw, treal = todays_weights(ds)
        ev["today"] = {"filled": sum(1 for w in tw.values() if w >= SURE), "with_figure": len(tw), "scored": len(ds["areas"]),
                       "real_spread": round(math.sqrt(treal), 4) if treal else None}
        if T == "latest":
            pubk = {a["key"]: a for a in pub["areas"]}
            fld, wf = ("medianYoY", "change1yWeight") if h == 1 else ("change5y", "change5yWeight")
            match_w = [abs((pubk[k].get(wf) or 0) - round(w, 3)) <= 0.0015 for k, w in tw.items() if k in pubk and pubk[k].get(wf) is not None]
            match_m = [abs(pubk[k][fld] - round((math.exp(full[k]["M"][0]) - 1) * 100, 1)) <= 0.15 for k in full if k in pubk and pubk[k].get(fld) is not None and "M" in full[k]]
            ev["check_vs_published"] = {"weights_match": sum(match_w), "weights_compared": len(match_w),
                                        "change_match": sum(match_m), "change_compared": len(match_m),
                                        "published_filled": sum(1 for a in pub["areas"] if a.get(fld) is not None and (a.get(wf) if a.get(wf) is not None else 1) >= SURE)}
            # sign disagreement among M, X and relaxed R
            trio = [(v["M"][0], v["X"][0], v["Rr"][0]) for v in full.values() if all(c in v for c in ("M", "X", "Rr"))]
            if trio:
                cm = [mean([t[i] for t in trio]) for i in range(3)]
                ev["signs"] = {"areas_with_all_three": len(trio),
                               "raw_not_all_same": sum(1 for t in trio if len({x > 0 for x in t}) > 1),
                               "vs_city_not_all_same": sum(1 for t in trio if len({t[i] - cm[i] > 0 for i in range(3)}) > 1),
                               "M_vs_R_opposite": sum(1 for t in trio if (t[0] > 0) != (t[2] > 0)),
                               "M_vs_X_opposite": sum(1 for t in trio if (t[0] > 0) != (t[1] > 0))}
            cm_all = mean([v["M"][0] for v in full.values() if "M" in v])
            wb = ev["weights"]
            if city == "philadelphia" and h == 1:
                cand_keys = [k for k, v in full.items() if "Rs" in v and "M" in v] or [k for k, v in full.items() if "Rr" in v and "M" in v]
                k1 = max(cand_keys, key=lambda k: abs(full[k]["M"][0] - full[k].get("Rs", full[k].get("Rr"))[0]))
                k2 = min(full, key=lambda k: min(full[k]["_n"][0], full[k]["_n"][1]))
                ev["examples"] = [example(k1, full[k1], wb["M"].get(k1), wb.get("BMXR", {}).get(k1), rho, cm_all) | {"why": "largest gap between M and the sold-twice change"},
                                  example(k2, full[k2], wb["M"].get(k2), wb.get("BMXR", {}).get(k2), rho, cm_all) | {"why": "thinnest scored area"}]
                ev["examples"][0]["weight_BMXpR"] = wb.get("BMXpR", {}).get(k1)
                ev["examples"][1]["weight_BMXpR"] = wb.get("BMXpR", {}).get(k2)
            if h == 5:
                ev["tiers"] = tier_changes(city, full, wb, candidates(has_cond))
            if not args.no_placebo:
                log(f"  {city} {tag}: placebo")
                ev["placebo"] = placebo(ds, rho, has_cond, log)
            if not args.no_planted:
                log(f"  {city} {tag}: planted truth")
                ev["planted"] = planted(ds, rho, has_cond, s_city[h], log)
        result["dates"][tag] = ev
        log(f"  {city} {tag}: done in {time.time() - t1:.0f}s (full sample {t_full:.2f}s, rho {t_rho:.0f}s, splits {ev['seconds_splits']:.0f}s)")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1, default=float)
    log(f"{city}: all done in {time.time() - t0:.0f}s")
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--splits", type=int, default=SPLITS)
    ap.add_argument("--boot", type=int, default=BOOT_RHO)
    ap.add_argument("--rs-gap", type=int, default=12)
    ap.add_argument("--confirm-only", action="store_true")
    ap.add_argument("--no-placebo", action="store_true")
    ap.add_argument("--no-planted", action="store_true")
    ap.add_argument("--tag", default="")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--resume", action="store_true", help="skip dates already in the output JSON")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    if not os.path.exists(os.path.join(args.out, "preregistration.md")):
        sys.exit("preregistration.md must exist in --out before anything is computed")
    if args.report:
        report(args.out)
        return

    def log(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)
    run_city(args.city, args, log)


if __name__ == "__main__":
    main()
