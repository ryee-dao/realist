#!/usr/bin/env python3
"""Our own all-homes price index from recorded sales, and the momentum test on it (analysis only; stdlib only).

Pre-registration: /home/node/.devstate/realist-training/analysis/own-index/preregistration.md (Part 2).
Reads the store and the engine's feature code read-only; writes only under OUT.

  python3 tools/own_index_phl.py prep philadelphia    # sales + basket with features -> OUT/work (streams the store)
  python3 tools/own_index_phl.py build philadelphia   # TD / IMP / RS / MED indexes, split-half reliability, Zillow agreement
  python3 tools/own_index_phl.py test philadelphia [B] [RUNS]   # C3: four cells, nulls, placebo, power
  python3 tools/own_index_phl.py verdict              # Holm across C1, C2, C3 (Philadelphia) and the verdicts

Chicago runs the same commands (secondary, descriptive; features from the sales rows and the parcels lookup).
"""
import csv
import gzip
import json
import math
import os
import random
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import own_index as oi  # noqa: E402

OUT = oi.OUT
WORK = os.path.join(OUT, "work")
SEED = oi.SEED
TRIM = 3.0
MIN_N = {"annual": 20, "half": 10}
MIN_HALF = 5            # a split-half cell needs this many sales (or RS half-pairs) in each half
SPLITS = 5
E_MONTH = {"philadelphia": "2026-07", "chicago": "2026-04"}   # the engine's last complete month (momentum audit prep)
RS_MIN_MONTHS, RS_MAX_LOG_RATE, RS_MAX_SALES = 12, math.log(1.4), 5
CONDITION_DRIVERS = ("Interior condition", "Exterior condition")
NUMERIC = ("Floor area", "Lot size")   # log sizes; every other driver is categorical
_INTERN = {}


def xl(x):
    """Sparse row as a list of (col, value): x = (interned tuple of categorical columns, tuple of (col, value))."""
    return [(c, 1.0) for c in x[0]] + list(x[1])
FIRST_YEAR = 2019


# ------------------------------------------------------------------------------------------------ periods
def periods(city):
    """(annual years, half-year count): complete periods only, from Jan 2019 to the last complete month."""
    e = oi.mi(E_MONTH[city])
    years = [y for y in range(FIRST_YEAR, 2030) if y * 12 + 11 <= e]
    nh = sum(1 for h in range(40) if FIRST_YEAR * 12 + 6 * h + 5 <= e)
    return years, nh


def period_of(m, kind):
    """Month index -> period index (annual: years since 2019; half: half-years since 2019H1)."""
    return m // 12 - FIRST_YEAR if kind == "annual" else (m - FIRST_YEAR * 12) // 6


def period_end(p, kind):
    """Last month index of a period."""
    return (FIRST_YEAR + p) * 12 + 11 if kind == "annual" else FIRST_YEAR * 12 + 6 * p + 5


def period_months(p, kind):
    a = (FIRST_YEAR + p) * 12 if kind == "annual" else FIRST_YEAR * 12 + 6 * p
    return list(range(a, a + (12 if kind == "annual" else 6)))


def nper(city, kind):
    years, nh = periods(city)
    return len(years) if kind == "annual" else nh


# ------------------------------------------------------------------------------------------------ prep
def _band(v, edges, labels):
    for e, l in zip(edges, labels):
        if v < e:
            return l
    return labels[-1]


def chicago_features(sale, ch):
    def ti(x):
        try:
            v = int(float(x))
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None
    sqft = ti(sale.get("sqft")) or ti(ch.get("sqft"))
    yb = ti(sale.get("yb")) or ti(ch.get("yb"))
    beds = ti(sale.get("beds")) or ti(ch.get("beds"))
    year = int(sale["date"][:4])
    age = year - yb if yb and 1800 <= yb <= year + 1 else None
    return {
        "Floor area": math.log(sqft) if sqft and 200 <= sqft <= 20000 else None,
        "Age at sale": _band(max(age, 0), [5, 20, 50, 75, 100, 125],
                             ["Under 5 yrs", "5-19 yrs", "20-49 yrs", "50-74 yrs", "75-99 yrs", "100-124 yrs", "125+ yrs"])
        if age is not None else None,
        "Bedrooms": (str(beds) if beds < 5 else "5+") if beds and beds <= 20 else None,
        "Home type": sale["type"] or None,
    }


def cmd_prep(city):
    """One row per sale and one per basket home: id/parcel, month, ln price, area, ZIP, type, feature values."""
    os.makedirs(WORK, exist_ok=True)
    if city == "philadelphia":
        from engine.characteristics import CITIES as CH, PHL_COLUMNS
        feat = CH["philadelphia"]["features"]
        spec = [g["name"] for g in CH["philadelphia"]["spec"]]
        look = {}
        with gzip.open(os.path.join(oi.STORE, "_lookups", "philadelphia_characteristics.csv.gz"), "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                look[r["key"]] = {c: r.get(c, "") for c in PHL_COLUMNS}
        nb = oi.read_lookup("philadelphia_neighborhood", ["area"])
        area_of = lambda r: (nb.get(r["parcel"], ("",))[0] + "|") if nb.get(r["parcel"], ("",))[0] else ""
    else:
        feat = chicago_features
        spec = ["Floor area", "Age at sale", "Bedrooms", "Home type"]
        look = {}
        with gzip.open(os.path.join(oi.STORE, "_lookups", "chicago_parcels.csv.gz"), "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                look[r["key"]] = {"sqft": r["sqft"], "yb": r["yb"], "beds": r["beds"]}
        area_of = lambda r: f"{r['area']}|{r['group']}" if r["area"] else ""
    cols = ["id", "date", "price", "type", "zip", "area", "group", "sqft", "year_built", "beds", "parcel", "address"]
    e = E_MONTH[city]
    latest = {}
    n_out = Counter()
    path = os.path.join(WORK, f"sales_{city}.csv.gz")
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fo:
        w = csv.writer(fo)
        w.writerow(["kind", "parcel", "m", "y", "area", "zip", "type", "address"] + spec)
        for t in oi.iter_sales(city, cols):
            r = dict(zip(cols, t))
            if r["date"][:7] > e or r["date"][:4] < str(FIRST_YEAR):
                n_out["outside months"] += 1
                continue
            price = int(r["price"])
            a = area_of(r)
            ch = look.get(r["parcel"])
            if price <= 0 or ch is None and city == "philadelphia":
                n_out["no record"] += 1
                continue
            sale = {"sqft": oi_int(r["sqft"]), "yb": oi_int(r["year_built"]), "beds": oi_int(r["beds"]),
                    "date": r["date"], "type": r["type"]}
            f = feat(sale, ch or {})
            w.writerow(["s", r["parcel"], oi.mi(r["date"]), round(math.log(price), 6), a, r["zip"][:5], r["type"],
                        r["address"]] + ["" if f.get(k) is None else (round(f[k], 5) if isinstance(f[k], float) else f[k])
                                         for k in spec])
            n_out["sales"] += 1
            if r["parcel"]:
                prev = latest.get(r["parcel"])
                if prev is None or r["date"] > prev[0]:
                    latest[r["parcel"]] = (r["date"], r["type"], a, r["zip"][:5], r["sqft"], r["year_built"], r["beds"])
        # basket: every parcel that sold since 2019, characteristics as of mid-2022 (latest sale's type, area, ZIP)
        for parcel, (d, typ, a, z, sq, yb, beds) in latest.items():
            ch = look.get(parcel)
            if ch is None and city == "philadelphia":
                continue
            sale = {"sqft": oi_int(sq), "yb": oi_int(yb), "beds": oi_int(beds), "date": "2022-07-01", "type": typ}
            f = feat(sale, ch or {})
            w.writerow(["b", parcel, oi.mi("2022-07"), "", a, z, typ, ""] +
                       ["" if f.get(k) is None else (round(f[k], 5) if isinstance(f[k], float) else f[k]) for k in spec])
            n_out["basket"] += 1
    print(city, dict(n_out), "->", path)


def oi_int(x):
    try:
        v = int(float(x))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------ loading + design
class Data:
    """Sales and basket rows in compact form. x = sparse [(col, val)] over the encoded drivers."""

    def __init__(self, city, with_condition=False):
        self.city = city
        path = os.path.join(WORK, f"sales_{city}.csv.gz")
        raw_s, raw_b = [], []
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            head = next(rd)
            self.drivers = [d for d in head[8:] if with_condition or d not in CONDITION_DRIVERS]
            di = [head.index(d) for d in self.drivers]
            for r in rd:
                vals = tuple(r[i] for i in di)
                it = sys.intern
                if r[0] == "s":
                    raw_s.append((r[1], int(r[2]), float(r[3]), it(r[4]), it(r[5]), it(r[6]), r[7], vals))
                else:
                    raw_b.append((r[1], it(r[4]), it(r[5]), vals))
        # encoding: log drivers (numeric) -> value column (+ missing column); categorical -> one column per level with
        # >= 20 sales, the most common level is the reference; "" is its own level ("Not recorded")
        self.cols = []
        self.enc = []
        for j, d in enumerate(self.drivers):
            vals = [s[7][j] for s in raw_s]
            numeric = d in NUMERIC
            if numeric:
                have = [float(v) for v in vals if v != ""]
                centre = sum(have) / len(have) if have else 0.0
                c0 = len(self.cols); self.cols.append(d)
                cm = None
                if len(vals) - len(have) >= 20:
                    cm = len(self.cols); self.cols.append(d + ": not recorded")
                self.enc.append(("num", c0, cm, centre))
            else:
                cnt = Counter(vals)
                ref = cnt.most_common(1)[0][0]
                lv = {}
                for v, n in sorted(cnt.items()):
                    if v != ref and n >= 20:
                        lv[v] = len(self.cols); self.cols.append(f"{d}: {v or 'not recorded'}")
                self.enc.append(("cat", lv))
        self.k = len(self.cols)
        self.sales = [(s[0], s[1], s[2], s[3], s[4], s[5], s[6], self.encode(s[7])) for s in raw_s]
        self.basket = [(b[0], b[1], b[2], self.encode(b[3])) for b in raw_b]
        del raw_s, raw_b
        # split halves by parcel (sales without a parcel by their own row number)
        self.halves = []
        for sp in range(SPLITS):
            rng = random.Random(SEED + 100 + sp)
            par = {}
            h = []
            for i, s in enumerate(self.sales):
                key = s[0] or f"row{i}"
                if key not in par:
                    par[key] = rng.random() < 0.5
                h.append(par[key])
            self.halves.append(h)

    def encode(self, vals):
        cats, nums = [], []
        for (e, v) in zip(self.enc, vals):
            if e[0] == "num":
                if v == "":
                    if e[2] is not None:
                        cats.append(e[2])
                else:
                    nums.append((e[1], float(v) - e[3]))
            else:
                c = e[1].get(v)
                if c is not None:
                    cats.append(c)
        cats = tuple(cats)
        return (_INTERN.setdefault(cats, cats), tuple(nums))


def _isnum(v):
    try:
        float(v)
        return True
    except ValueError:
        return False


def unit_of(s, unit):
    return s[3] if unit == "area" else s[4]


def solve(A, b):
    """Gaussian elimination with partial pivoting and a tiny ridge."""
    n = len(b)
    m = [A[i][:] + [b[i]] for i in range(n)]
    for i in range(n):
        m[i][i] += 1e-8
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            continue
        m[c], m[piv] = m[piv], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                row_c = m[c]
                row_r = m[r]
                for k in range(c, n + 1):
                    row_r[k] -= f * row_c[k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        if abs(m[r][r]) < 1e-12:
            continue
        x[r] = (m[r][n] - sum(m[r][k] * x[k] for k in range(r + 1, n))) / m[r][r]
    return x


def gram(data, keep, by_year=False):
    """Sum x x' and x y over kept sales (dense k x k), optionally per calendar year."""
    k = data.k
    out = {}
    for i, s in enumerate(data.sales):
        if not keep[i]:
            continue
        key = s[1] // 12 if by_year else 0
        if key not in out:
            out[key] = ([[0.0] * k for _ in range(k)], [0.0] * k)
        G, h = out[key]
        y = s[2]
        x = xl(s[7])
        for (a, va) in x:
            Ga = G[a]
            h[a] += va * y
            for (b, vb) in x:
                Ga[b] += va * vb
    return out


def cell_sums(data, keep, unit, kind, mask=None):
    """{(unit, period): [n, sum y, {col: sum x}]} over kept sales (and mask)."""
    cs = {}
    for i, s in enumerate(data.sales):
        if not keep[i] or (mask is not None and not mask[i]):
            continue
        u = unit_of(s, unit)
        if not u:
            continue
        c = (u, period_of(s[1], kind))
        e = cs.get(c)
        if e is None:
            e = cs[c] = [0, 0.0, defaultdict(float)]
        e[0] += 1
        e[1] += s[2]
        sx = e[2]
        for (a, v) in xl(s[7]):
            sx[a] += v
    return cs


def within_beta(G, h, cs, k):
    """beta from the within-cell normal equations: (G - sum_c sx sx'/n) b = h - sum_c sx sy/n."""
    A = [row[:] for row in G]
    b = h[:]
    for (n, sy, sx) in cs.values():
        items = list(sx.items())
        for (a, va) in items:
            b[a] -= va * sy / n
            Aa = A[a]
            for (c, vc) in items:
                Aa[c] -= va * vc / n
    return solve(A, b)


def levels_from(cs, beta):
    """Cell level = mean y - mean x' beta (the cell effect), with n."""
    return {c: (sy / n - sum(v * beta[a] for a, v in sx.items()) / n, n) for c, (n, sy, sx) in cs.items()}


def td_fit(data, unit, kind, keep0=None, log=print):
    """Time-dummy hedonic with unit-by-period effects; one trim refit (|resid| > TRIM robust SD). Returns
    (beta, levels {cell: (level, n)}, keep flags)."""
    keep = keep0[:] if keep0 else [True] * len(data.sales)
    G = gram(data, keep)[0]
    cs = cell_sums(data, keep, unit, kind)
    beta = within_beta(*G, cs, data.k)
    lev = levels_from(cs, beta)
    res = []
    for i, s in enumerate(data.sales):
        if keep[i] and unit_of(s, unit):
            c = (unit_of(s, unit), period_of(s[1], kind))
            res.append((i, s[2] - lev[c][0] - sum(v * beta[a] for a, v in xl(s[7]))))
    med = oi.median([r for _, r in res])
    mad = 1.4826 * oi.median([abs(r - med) for _, r in res])
    drop = {i for i, r in res if abs(r - med) > TRIM * mad}
    keep = [keep[i] and i not in drop for i in range(len(keep))]
    log(f"   td {unit}/{kind}: trimmed {len(drop)} of {len(res)}")
    G = gram(data, keep)[0]
    cs = cell_sums(data, keep, unit, kind)
    beta = within_beta(*G, cs, data.k)
    return beta, levels_from(cs, beta), keep


def imp_levels(data, unit, kind, keep, mask=None, betas=None):
    """Imputation index, fixed basket: level = cell mean y + (basket mean x - cell mean x)' beta_year, beta re-fitted
    per calendar year with unit-by-period effects inside the year. Returns (levels, betas)."""
    if betas is None:
        grams = gram(data, keep, by_year=True)
        betas = {}
        for yr, (G, h) in grams.items():
            keep_y = [keep[i] and data.sales[i][1] // 12 == yr for i in range(len(keep))]
            cs_y = cell_sums(data, keep_y, unit, kind)
            betas[yr] = within_beta(G, h, cs_y, data.k)
    bx = defaultdict(lambda: [0, defaultdict(float)])
    for (parcel, a, z, x) in data.basket:
        u = a if unit == "area" else z
        if not u:
            continue
        e = bx[u]
        e[0] += 1
        for c, v in xl(x):
            e[1][c] += v
    cs = cell_sums(data, keep, unit, kind, mask)
    out = {}
    for (u, p), (n, sy, sx) in cs.items():
        if u not in bx:
            continue
        yr = (period_end(p, kind)) // 12
        beta = betas.get(yr)
        if beta is None:
            continue
        nb, sb = bx[u]
        adj = sum(beta[c] * sb.get(c, 0.0) / nb for c in range(data.k)) - sum(beta[c] * v / n for c, v in sx.items())
        out[(u, p)] = (sy / n + adj, n)
    return out, betas


def med_levels(data, unit, kind, mask=None):
    by = defaultdict(list)
    for i, s in enumerate(data.sales):
        if mask is not None and not mask[i]:
            continue
        u = unit_of(s, unit)
        if u:
            by[(u, period_of(s[1], kind))].append(s[2])
    return {c: (oi.median(v), len(v)) for c, v in by.items()}


# ---- repeat sales
def unit_addr(address):
    a = address.lower()
    for sep in ("#", ","):
        if sep in a:
            return "".join(ch for ch in a.rsplit(sep, 1)[1] if ch.isalnum())
    return ""


def rs_pairs(data):
    """Same-parcel pairs (engine filters as the momentum audit's prep): (sale index of 2nd, m1, m2, dlogp)."""
    byp = defaultdict(list)
    for i, s in enumerate(data.sales):
        if s[0] and s[5] != "Condo":
            byp[s[0]].append((s[1], s[2], i, s[6]))
    pairs = []
    for sales in byp.values():
        if len(sales) < 2:
            continue
        sales.sort()
        clean = []
        for x in sales:
            if clean and abs(x[1] - clean[-1][1]) < 1e-9 and x[0] - clean[-1][0] <= 3:
                continue
            clean.append(x)
        if len(clean) < 2 or len(clean) > RS_MAX_SALES:
            continue
        if len({unit_addr(x[3]) for x in clean}) > 1:
            continue
        if any(b[0] - a[0] < 6 for a, b in zip(clean, clean[1:])):
            continue
        for a, b in zip(clean, clean[1:]):
            gap = b[0] - a[0]
            if gap < RS_MIN_MONTHS:
                continue
            y = b[1] - a[1]
            if abs(y) / (gap / 12) > RS_MAX_LOG_RATE:
                continue
            pairs.append((b[2], a[0], b[0], y))
    return pairs


def bmn(pairs, np_):
    """pairs (t1, t2, y) -> log levels per period (None where no sales) and half-pair counts."""
    half = [0] * np_
    for t1, t2, _ in pairs:
        half[t1] += 1; half[t2] += 1
    used = [t for t in range(np_) if half[t]]
    if len(used) < 2:
        return [None] * np_, half
    free = used[1:]
    col = {t: i for i, t in enumerate(free)}
    k = len(free)
    A = [[0.0] * k for _ in range(k)]
    bb = [0.0] * k
    for t1, t2, y in pairs:
        if t1 == t2:
            continue
        i, j = col.get(t2), col.get(t1)
        if i is not None:
            A[i][i] += 1; bb[i] += y
        if j is not None:
            A[j][j] += 1; bb[j] -= y
        if i is not None and j is not None:
            A[i][j] -= 1; A[j][i] -= 1
    beta = solve(A, bb)
    lv = [None] * np_
    lv[used[0]] = 0.0
    for t, i in col.items():
        lv[t] = beta[i]
    return lv, half


def rs_levels(data, pairs, unit, kind, mask=None):
    np_ = nper(data.city, kind)
    by = defaultdict(list)
    for (i2, m1, m2, y) in pairs:
        if mask is not None and not mask[i2]:
            continue
        u = unit_of(data.sales[i2], unit)
        t1, t2 = period_of(m1, kind), period_of(m2, kind)
        if u and 0 <= t1 < np_ and 0 <= t2 < np_:
            by[u].append((t1, t2, y))
    out = {}
    for u, ps in by.items():
        if len(ps) < 20:
            continue
        lv, half = bmn(ps, np_)
        for t in range(np_):
            if lv[t] is not None:
                out[(u, t)] = (lv[t], half[t])
    return out


# ------------------------------------------------------------------------------------------------ reliability
def changes(levels, kind, np_, min_n):
    """{window end p: {unit: change}} for 12-month changes: annual L(p)-L(p-1), half L(p)-L(p-2)."""
    lag = 1 if kind == "annual" else 2
    units = {u for (u, _) in levels}
    out = {}
    for p in range(lag, np_):
        d = {}
        for u in units:
            a, b = levels.get((u, p - lag)), levels.get((u, p))
            if a and b and a[1] >= min_n and b[1] >= min_n:
                d[u] = 100 * (b[0] - a[0])
        out[p] = d
    return out


def pearson(x, y):
    n = len(x)
    if n < 5:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x); syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def zmean(rs):
    rs = [max(-0.999, min(0.999, r)) for r in rs if r is not None]
    if not rs:
        return None
    return math.tanh(sum(math.atanh(r) for r in rs) / len(rs))


def split_rel(full, halves_levels, kind, np_, min_n):
    """Split-half reliability of 12-month changes: per window and split, Pearson (and rank) correlation across units of
    half A vs half B change, units = those with full-sample cells >= min_n and half cells >= MIN_HALF."""
    fullch = changes(full, kind, np_, min_n)
    r_all, rr_all, per_w = [], [], defaultdict(list)
    nunits = []
    for (A, Bh) in halves_levels:
        ca, cb = changes(A, kind, np_, MIN_HALF), changes(Bh, kind, np_, MIN_HALF)
        for p, d in fullch.items():
            us = [u for u in d if u in ca.get(p, {}) and u in cb.get(p, {})]
            x = [ca[p][u] for u in us]; y = [cb[p][u] for u in us]
            r = pearson(x, y)
            rr = pearson(oi.pct_ranks(x), oi.pct_ranks(y)) if len(us) >= 5 else None
            r_all.append(r); rr_all.append(rr); per_w[p].append(r)
            nunits.append(len(us))
    r = zmean(r_all)
    rr = zmean(rr_all)
    sb = lambda v: None if v is None else (2 * v / (1 + v) if v > -1 else None)
    return {"half_r": oi.r3(r), "R": oi.r3(sb(r)), "half_rank_r": oi.r3(rr), "R_rank": oi.r3(sb(rr)),
            "units_median": oi.median(nunits), "by_window": {p: oi.r3(zmean(v)) for p, v in sorted(per_w.items())}}


def zillow_period_level(s, p, kind):
    v = [s[m] for m in period_months(p, kind) if m in s]
    return sum(v) / len(v) if len(v) == len(period_months(p, kind)) else None


def agreement(full, kind, np_, min_n, zser):
    """Correlation across units of the own 12-month change with Zillow's over the same periods (zser: unit -> series)."""
    lag = 1 if kind == "annual" else 2
    ch = changes(full, kind, np_, min_n)
    rs, ns = [], []
    for p, d in ch.items():
        us, x, y = [], [], []
        for u, v in d.items():
            s = zser.get(u)
            if s is None:
                continue
            a, b = zillow_period_level(s, p - lag, kind), zillow_period_level(s, p, kind)
            if a is None or b is None:
                continue
            x.append(v); y.append(100 * (b - a))
        rs.append(pearson(x, y)); ns.append(len(x))
    return {"r": oi.r3(zmean(rs)), "units_median": oi.median(ns), "by_window": [oi.r3(r) for r in rs]}


def zillow_maps(city):
    """unit kind -> {unit: Zillow series}: ZIP -> ZIP series; area -> matched neighbourhood (else main ZIP); and
    area-matched-only."""
    nb = oi.load_zillow(oi.NBHD, "nbhd")[city]
    zp = oi.load_zillow(oi.ZMID, "zip")[city]
    m = oi.load_matches()[city]["areas"]
    area, area_m = {}, {}
    for k, a in m.items():
        if a["tier"] in ("exact", "words", "part") and len(a["zillow"]) == 1 and a["zillow"][0] in nb:
            area[k] = area_m[k] = nb[a["zillow"][0]]
        elif a.get("main_zip") in zp:
            area[k] = zp[a["main_zip"]]
    return {"zip": zp, "area": area, "area_matched": area_m}


# ------------------------------------------------------------------------------------------------ build
def cmd_build(city):
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    data = Data(city)
    P(f"== {city}: sales {len(data.sales)}, basket homes {len(data.basket)}, columns {data.k}, drivers {data.drivers}")
    zmaps = zillow_maps(city)
    pairs = rs_pairs(data)
    P(f"   repeat-sale pairs {len(pairs)}")
    out = {"levels": {}, "reliability": {}, "agreement": {}, "meta": {"sales": len(data.sales), "pairs": len(pairs),
                                                                       "cols": data.cols}}
    for unit in ("zip", "area"):
        for kind in ("annual", "half"):
            np_ = nper(city, kind)
            mn = MIN_N[kind]
            beta, td, keep = td_fit(data, unit, kind, log=P)
            imp, betas = imp_levels(data, unit, kind, keep)
            med = med_levels(data, unit, kind)
            rs = rs_levels(data, pairs, unit, kind)
            variants = {"TD": td, "IMP": imp, "RS": rs, "MED": med}
            for name, lev in variants.items():
                halves = []
                for h in data.halves:
                    ma = [keep[i] and h[i] for i in range(len(h))]
                    mb = [keep[i] and not h[i] for i in range(len(h))]
                    if name == "TD":
                        halves.append((levels_from(cell_sums(data, keep, unit, kind, ma), beta),
                                       levels_from(cell_sums(data, keep, unit, kind, mb), beta)))
                    elif name == "IMP":
                        halves.append((imp_levels(data, unit, kind, keep, ma, betas)[0],
                                       imp_levels(data, unit, kind, keep, mb, betas)[0]))
                    elif name == "MED":
                        halves.append((med_levels(data, unit, kind, h), med_levels(data, unit, kind, [not v for v in h])))
                    else:
                        halves.append((rs_levels(data, pairs, unit, kind, h),
                                       rs_levels(data, pairs, unit, kind, [not v for v in h])))
                min_use = mn if name != "RS" else 10
                rel = split_rel(lev, halves, kind, np_, min_use)
                key = f"{name}|{unit}|{kind}"
                out["reliability"][key] = rel
                zs = zmaps["zip"] if unit == "zip" else zmaps["area"]
                ag = agreement(lev, kind, np_, min_use, zs)
                if unit == "area":
                    ag["matched_only"] = agreement(lev, kind, np_, min_use, zmaps["area_matched"])
                out["agreement"][key] = ag
                out["levels"][key] = {f"{u}#{p}": [round(v[0], 6), v[1]] for (u, p), v in lev.items()}
                P(f"   {key:22s} reliability R {rel['R']} (half r {rel['half_r']}, rank R {rel['R_rank']}, units "
                  f"~{rel['units_median']}) | agreement with Zillow r {ag['r']} (units ~{ag['units_median']})"
                  + (f", matched-only {ag['matched_only']['r']} (~{ag['matched_only']['units_median']})" if unit == "area" else ""))
    # sensitivity: condition in + the earlier sale of a parcel resold within 3 years out (engine rule), TD only
    del data
    data2 = Data(city, with_condition=True) if city == "philadelphia" else None
    if data2 is not None:
        flag = set()
        byp = defaultdict(list)
        for i, s in enumerate(data2.sales):
            if s[0]:
                byp[s[0]].append((s[1], i))
        for lst in byp.values():
            lst.sort()
            for (m0, i0), (m1, _) in zip(lst, lst[1:]):
                if 0 < m1 - m0 <= 36:
                    flag.add(i0)
        keep0 = [i not in flag for i in range(len(data2.sales))]
        for unit in ("zip", "area"):
            for kind in ("annual", "half"):
                np_ = nper(city, kind)
                beta, td, keep = td_fit(data2, unit, kind, keep0=keep0, log=P)
                halves = [(levels_from(cell_sums(data2, keep, unit, kind, [keep[i] and h[i] for i in range(len(h))]), beta),
                           levels_from(cell_sums(data2, keep, unit, kind, [keep[i] and not h[i] for i in range(len(h))]), beta))
                          for h in data2.halves]
                rel = split_rel(td, halves, kind, np_, MIN_N[kind])
                key = f"TDcond|{unit}|{kind}"
                out["reliability"][key] = rel
                ag = agreement(td, kind, np_, MIN_N[kind], zmaps["zip"] if unit == "zip" else zmaps["area"])
                out["agreement"][key] = ag
                out["levels"][key] = {f"{u}#{p}": [round(v[0], 6), v[1]] for (u, p), v in td.items()}
                P(f"   {key:22s} reliability R {rel['R']} (rank R {rel['R_rank']}) | agreement r {ag['r']}; "
                  f"left out as quick resales: {len(flag)}")
    del data2
    # period choice (pre-registered): annual unless half-year ZIP TD reliability >= 0.8 x annual
    ra, rh = out["reliability"]["TD|zip|annual"]["R"], out["reliability"]["TD|zip|half"]["R"]
    choice = "half" if (ra is not None and rh is not None and rh >= 0.8 * ra) else "annual"
    out["period_choice"] = {"annual_R": ra, "half_R": rh, "choice": choice}
    P(f"   period choice: annual R {ra}, half-year R {rh} -> {choice}")
    # cells per unit (distinct readings own index could give)
    for unit in ("zip", "area"):
        for kind in ("annual", "half"):
            lev = out["levels"][f"TD|{unit}|{kind}"]
            np_ = nper(city, kind)
            last = np_ - 1
            ok = sum(1 for k, v in lev.items() if k.endswith(f"#{last}") and v[1] >= MIN_N[kind]
                     and lev.get(k.replace(f"#{last}", f"#{last - (1 if kind == 'annual' else 2)}"), [0, 0])[1] >= MIN_N[kind])
            out.setdefault("latest_units", {})[f"{unit}|{kind}"] = ok
            P(f"   units with a 12-month TD change at the latest {kind} window ({unit}): {ok}")
    json.dump(out, open(os.path.join(OUT, f"index_{city}.json"), "w"))
    open(os.path.join(OUT, f"index_{city}_summary.txt"), "w").write("\n".join(lines) + "\n")


# ------------------------------------------------------------------------------------------------ C3 test
class UStat:
    """One unit's rows over origins: rank sums (for the pooled correlation) and per-origin fifth membership."""
    __slots__ = ("n", "s", "c", "tb_rows", "unit")

    def __init__(self, unit, k):
        self.unit = unit
        self.n = 0
        self.s = [0.0] * k
        self.c = [[0.0] * k for _ in range(k)]
        self.tb_rows = []

    def add(self, ranks, tb):
        self.n += 1
        for a in range(len(ranks)):
            self.s[a] += ranks[a]
            for b in range(len(ranks)):
                self.c[a][b] += ranks[a] * ranks[b]
        self.tb_rows.append(tb)


def tb_units(units, sig, out):
    """Top-minus-bottom fifth (pp) of outcome column `out` by signal column `sig`, per origin, mean over origins."""
    by = defaultdict(lambda: ([], []))
    for u in units:
        for (origin, ranks, raw) in u.tb_rows:
            if ranks[sig] > 0.8:
                by[origin][0].append(raw[out])
            elif ranks[sig] <= 0.2:
                by[origin][1].append(raw[out])
    v = [sum(t) / len(t) - sum(b) / len(b) for t, b in by.values() if t and b]
    return sum(v) / len(v) if v else None


def c3_rows(levels, kind, np_, min_n, zser, unit_ok=None):
    """Per origin p: rows (unit, [S_own, S_zil, O_own, O_zil]) with all four defined."""
    lag = 1 if kind == "annual" else 2
    rows = defaultdict(list)
    units = {u for (u, _) in levels}
    for p in range(lag, np_):
        if kind == "annual":
            o1, o2 = p + 1, p + 2
        else:
            o1, o2 = p + 1, p + 3
        if o2 >= np_:
            continue
        T = period_end(p, kind)
        if T + 15 > oi.LAST:
            continue
        for u in units:
            if unit_ok is not None and u not in unit_ok:
                continue
            cells = [levels.get((u, q)) for q in (p - lag, p, o1, o2)]
            if any(c is None or c[1] < min_n for c in cells):
                continue
            s = zser.get(u)
            if s is None or any(m not in s for m in (T - 12, T, T + 3, T + 15)):
                continue
            rows[p].append((u, [100 * (cells[1][0] - cells[0][0]), 100 * (s[T] - s[T - 12]),
                                100 * (cells[3][0] - cells[2][0]), 100 * (s[T + 15] - s[T + 3])]))
    return {p: r for p, r in rows.items() if len(r) >= 8}


def ustats(rows, shuffle_col=None, rng=None):
    units = {}
    for p, rs in rows.items():
        cols = [[r[1][j] for r in rs] for j in range(4)]
        if shuffle_col is not None:
            rng.shuffle(cols[shuffle_col])
        ranks = [oi.pct_ranks(c) for c in cols]
        for i, (u, _) in enumerate(rs):
            st = units.get(u)
            if st is None:
                st = units[u] = UStat(u, 4)
            rk = [ranks[j][i] for j in range(4)]
            st.add(rk, (p, rk, [cols[j][i] for j in range(4)]))
    return list(units.values())


CELLS = {"c own->own": (0, 2), "d1 zillow->own": (1, 2), "d2 own->zillow": (0, 3), "a zillow->zillow": (1, 3)}


def levels_of(out, key):
    return {(k.rsplit("#", 1)[0], int(k.rsplit("#", 1)[1])): (v[0], v[1]) for k, v in out["levels"][key].items()}


def label_shuffle_td(data, keep, beta, unit, kind, rng):
    """TD levels with the sales' unit labels shuffled within period (b fixed): every unit then shares one trend."""
    byp = defaultdict(list)
    for i, s in enumerate(data.sales):
        if keep[i] and unit_of(s, unit):
            byp[period_of(s[1], kind)].append(i)
    cs = {}
    for p, idx in byp.items():
        labels = [unit_of(data.sales[i], unit) for i in idx]
        rng.shuffle(labels)
        for i, u in zip(idx, labels):
            s = data.sales[i]
            e = cs.get((u, p))
            if e is None:
                e = cs[(u, p)] = [0, 0.0, defaultdict(float)]
            e[0] += 1; e[1] += s[2]
            for a, v in xl(s[7]):
                e[2][a] += v
    return levels_from(cs, beta)


def cmd_test(city, B=2000, RUNS=200):
    rng = random.Random(SEED + 7)
    built = json.load(open(os.path.join(OUT, f"index_{city}.json")))
    choice = built["period_choice"]["choice"]
    zmaps = zillow_maps(city)
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    R = {"choice": choice, "cells": {}}
    P(f"== {city} C3: own-index momentum, four cells (primary: TD, ZIP level, {choice} periods)")
    rel = built["reliability"]
    designs = []
    for unit in ("zip", "area"):
        for kind in ("annual", "half"):
            for name in ("TD", "IMP", "RS", "MED", "TDcond"):
                if f"{name}|{unit}|{kind}" in built["levels"]:
                    designs.append((name, unit, kind))
    for (name, unit, kind) in designs:
        key = f"{name}|{unit}|{kind}"
        lev = levels_of(built, key)
        np_ = nper(city, kind)
        mn = MIN_N[kind] if name != "RS" else 10
        zs = zmaps["zip"] if unit == "zip" else zmaps["area"]
        rows = c3_rows(lev, kind, np_, mn, zs)
        if not rows:
            P(f"-- {key}: no origins")
            continue
        us = ustats(rows)
        nrows = sum(u.n for u in us)
        res = {"origins": {oi.mstr(period_end(p, kind)): len(r) for p, r in sorted(rows.items())}, "n": nrows,
               "units": len(us), "fisher_mde": oi.r3(oi.fisher_mde(nrows))}
        primary = (name == "TD" and unit == "zip" and kind == choice)
        Bx = B if (name == "TD" or primary) else 500
        for cname, (a, b) in CELLS.items():
            bs = oi.boot([us], lambda x: oi.rho(x, a, b), Bx, rng)
            tb = oi.boot([us], lambda x: tb_units(x, a, b), Bx, rng)
            res[cname] = {"rho": bs, "tb_pp": tb, "detectable_2p8se": oi.r3(2.8 * bs["se"]) if bs["se"] else None}
        Rr = rel[key]["R"]
        Rr = max(0.0, Rr) if Rr is not None else None
        ra = res["a zillow->zillow"]["rho"]["point"]
        res["expected"] = {"c": oi.r3(ra * Rr) if Rr is not None else None,
                           "d1": oi.r3(ra * math.sqrt(Rr)) if Rr is not None else None, "R": Rr}
        if unit == "area":
            mo = zmaps["area_matched"]
            rows_m = {p: [r for r in rs if r[0] in mo] for p, rs in rows.items()}
            rows_m = {p: rs for p, rs in rows_m.items() if len(rs) >= 8}
            if rows_m:
                um = ustats(rows_m)
                res["matched_only"] = {c: oi.r3(oi.rho(um, a, b)) for c, (a, b) in CELLS.items()}
                res["matched_only"]["n"] = sum(u.n for u in um)
        R["cells"][key] = res
        P(f"-- {key}{' (PRIMARY)' if primary else ''}: rows {nrows}, units {len(us)}, origins {res['origins']}")
        for cname in CELLS:
            r = res[cname]
            P(f"     {cname:18s} rho {oi.fmt(r['rho'])} tb {oi.fmt(r['tb_pp'], 2)} pp; detectable 2.8se "
              f"{r['detectable_2p8se']} Fisher {res['fisher_mde']}")
        P(f"     expected under Zillow's momentum (a x reliability): c {res['expected']['c']}, d1 {res['expected']['d1']} "
          f"(R {Rr})" + (f"; matched-neighbourhood areas only {res['matched_only']}" if "matched_only" in res else ""))
    # nulls and placebo on the primary design
    key = f"TD|zip|{choice}"
    kind = choice
    np_ = nper(city, kind)
    lev = levels_of(built, key)
    rows = c3_rows(lev, kind, np_, MIN_N[kind], zmaps["zip"])
    P(f"\n== nulls on the primary design {key}")
    # placebo: own signal (c) and Zillow signal (d1) shuffled within origin
    fp = {"c": 0, "d1": 0}
    null = {"c": [], "d1": []}
    for run in range(RUNS):
        prng = random.Random(SEED + 500 + run)
        for cname, (col, (a, b)) in (("c", (0, CELLS["c own->own"])), ("d1", (1, CELLS["d1 zillow->own"]))):
            us = ustats(rows, shuffle_col=col, rng=prng)
            bs = oi.boot([us], lambda x: oi.rho(x, a, b), 300, prng)
            null[cname].append(bs["point"])
            fp[cname] += bs["point"] >= oi.BAR and bs["lo"] > 0 and bs["p"] < 0.05
    R["placebo"] = {k: {"false_pass": v / RUNS, "mean": oi.r3(sum(null[k]) / RUNS),
                        "lo": oi.r3(sorted(null[k])[int(0.025 * RUNS)]), "hi": oi.r3(sorted(null[k])[int(0.975 * RUNS)])}
                    for k, v in fp.items()}
    P(f"   placebo (signal shuffled within origin, {RUNS} runs): {R['placebo']}")
    # mechanical null: unit labels shuffled within period (TD, b fixed), c cell
    data = Data(city)
    unit = "zip"
    beta, _, keep = td_fit(data, unit, kind, log=lambda *a: None)
    nl = []
    for run in range(RUNS):
        prng = random.Random(SEED + 900 + run)
        lv = label_shuffle_td(data, keep, beta, unit, kind, prng)
        rws = c3_rows(lv, kind, np_, MIN_N[kind], zmaps["zip"])
        if rws:
            nl.append(oi.rho(ustats(rws), 0, 2))
    nl.sort()
    R["label_null_c"] = {"runs": len(nl), "mean": oi.r3(sum(nl) / len(nl)), "lo": oi.r3(nl[int(0.025 * len(nl))]),
                         "hi": oi.r3(nl[int(0.975 * len(nl))])} if nl else None
    P(f"   mechanical null (labels shuffled within period): {R['label_null_c']}")
    # power: smallest true rho detected (rho >= 0.15, interval excl. 0, p < 0.05/5) in >= 80% of runs, real counts
    counts = [len(r) for _, r in sorted(rows.items())]
    nunits = len({u for rs in rows.values() for u, _ in rs})
    prng = random.Random(SEED + 77)
    curve = {}
    for r in [round(0.025 * i, 3) for i in range(1, 21)]:
        ok = 0
        for _ in range(RUNS):
            # persistent unit effects are not simulated: rows independent across origins (optimistic)
            sim = {}
            for p, n in enumerate(counts):
                X = [prng.gauss(0, 1) for _ in range(n)]
                Y = [r * x + math.sqrt(1 - r * r) * prng.gauss(0, 1) for x in X]
                sim[p] = [(f"u{i % nunits}", [X[i], 0.0, Y[i], 0.0]) for i in range(n)]
            us = ustats(sim)
            bs = oi.boot([us], lambda x: oi.rho(x, 0, 2), 300, prng)
            ok += bs["point"] >= oi.BAR and bs["lo"] > 0 and bs["p"] < 0.05 / 5
        curve[r] = ok / RUNS
        if curve[r] >= 0.8:
            break
    R["power"] = {"mde": next((r for r, s in curve.items() if s >= 0.8), None), "curve": curve}
    P(f"   power (true rho in own-index changes; pass = rho >= 0.15, CI excl. 0, p < 0.01): {R['power']}")
    json.dump(R, open(os.path.join(OUT, f"c3_{city}.json"), "w"), indent=1, default=str)
    open(os.path.join(OUT, f"c3_{city}_summary.txt"), "w").write("\n".join(lines) + "\n")


# ------------------------------------------------------------------------------------------------ verdicts
def cmd_verdict():
    z = json.load(open(os.path.join(OUT, "zillow_results.json")))
    c3 = json.load(open(os.path.join(OUT, "c3_philadelphia.json")))
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a, flush=True))
    out = {}
    g = "all|g3"
    for city in oi.CITIES:
        fam = {}
        c1 = z["C1"][g].get(city)
        if c1:
            fam["C1_partial"] = c1["partial"]["p"] if c1["partial"]["point"] > 0 else 1.0
        c2 = z["C2"][g].get(city)
        if c2:
            fam["C2_i"] = c2["rho"]["p"] if c2["rho"]["point"] > 0 else 1.0
            fam["C2_imp"] = c2["p_imp"]
        if city == "philadelphia":
            prim = f"TD|zip|{c3['choice']}"
            cc = c3["cells"][prim]
            fam["C3_c"] = cc["c own->own"]["rho"]["p"] if cc["c own->own"]["rho"]["point"] > 0 else 1.0
            fam["C3_d1"] = cc["d1 zillow->own"]["rho"]["p"] if cc["d1 zillow->own"]["rho"]["point"] > 0 else 1.0
        adj = oi.holm(fam)
        out[city] = {"raw": fam, "holm": adj}
        P(f"{city}: raw p {fam}; Holm {adj}")
    # C1
    c1p = [c for c in oi.CITIES if z["C1"][g].get(c) and z["C1"][g][c]["partial"]["point"] >= 0.10
           and out[c]["holm"]["C1_partial"] < 0.05]
    sp = sum(1 for v in z["C1"][g]["subperiods"]["pooled"].values() if v is not None and v > 0)
    c1_ok = len(c1p) >= 2 and sp >= 2
    g12 = z["C1"]["all|g12"]
    c1_real = c1_ok and all(g12.get(c) and g12[c]["partial"]["lo"] > 0 for c in c1p)
    out["C1"] = {"cities": c1p, "subperiods_positive": sp, "pass": c1_ok, "survives_gap12": c1_real}
    P(f"C1 neighbourhood beyond ZIP: cities passing {c1p}, sub-periods positive {sp} -> "
      f"{'PASS' if c1_ok else 'FAIL'}" + (f"; at gap 12 {'holds' if c1_real else 'does not hold'}" if c1_ok else ""))
    # C2
    ci = [c for c in oi.CITIES if z["C2"][g].get(c) and z["C2"][g][c]["rho"]["point"] >= oi.BAR
          and z["C2"][g][c]["rho"]["lo"] > 0 and out[c]["holm"]["C2_i"] < 0.05]
    sp2 = sum(1 for v in z["C2"][g]["subperiods"]["pooled"].values() if v is not None and v > 0)
    ciii = [c for c in oi.CITIES if z["C2"][g].get(c) and out[c]["holm"]["C2_imp"] < 0.05]
    verdict = ("adds to momentum" if len(ci) >= 2 and sp2 >= 2 and len(ciii) >= 2 else
               "a signal, but nothing beyond momentum" if len(ci) >= 2 and sp2 >= 2 else "nothing")
    out["C2"] = {"rule_i_cities": ci, "subperiods_positive": sp2, "rule_iii_cities": ciii, "verdict": verdict,
                 "direction": z["C2"]["discovery"]["direction"]}
    P(f"C2 tier divergence: (i) {ci}, (ii) sub-periods positive {sp2}, (iii) {ciii} -> {verdict}")
    # C3
    prim = f"TD|zip|{c3['choice']}"
    cc = c3["cells"][prim]
    conf = [k for k, ck in (("c", "c own->own"), ("d1", "d1 zillow->own"))
            if cc[ck]["rho"]["point"] >= oi.BAR and cc[ck]["rho"]["lo"] > 0 and out["philadelphia"]["holm"][f"C3_{k}"] < 0.05]
    contra = all(cc[ck]["rho"]["hi"] is not None and cc["expected"][k] is not None and cc[ck]["rho"]["hi"] < cc["expected"][k]
                 for k, ck in (("c", "c own->own"), ("d1", "d1 zillow->own")))
    v3 = "confirms" if conf else ("contradicts" if contra else "inconclusive")
    out["C3"] = {"primary": prim, "confirming_cells": conf, "contradicts": contra, "verdict": v3,
                 "expected": cc["expected"], "power_mde": c3.get("power", {}).get("mde")}
    P(f"C3 own-index momentum (Philadelphia, {prim}): confirming cells {conf}; contradicts {contra} -> {v3}; "
      f"expected c {cc['expected']['c']}, d1 {cc['expected']['d1']}; detectable (80% power) {out['C3']['power_mde']}")
    json.dump(out, open(os.path.join(OUT, "verdicts.json"), "w"), indent=1)
    open(os.path.join(OUT, "verdicts.txt"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "prep":
        cmd_prep(sys.argv[2])
    elif cmd == "build":
        cmd_build(sys.argv[2])
    elif cmd == "test":
        cmd_test(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 2000, int(sys.argv[4]) if len(sys.argv) > 4 else 200)
    elif cmd == "verdict":
        cmd_verdict()
    else:
        print(__doc__)
