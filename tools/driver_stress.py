#!/usr/bin/env python3
"""Stress test of the "Price drivers" page: are its effects and accuracy figures as solid as they look?

    python3 tools/driver_stress.py                         # Philadelphia, store/, 200 bootstrap draws
    python3 tools/driver_stress.py --boot 50 --folds 5     # quicker
    python3 tools/driver_stress.py --city nyc              # exits with a note: no characteristics, no model

Audit only. Reads the harvest store the engine builds from (same loading as engine/analytics.py + engine/model.py)
and the published <city>/model.json (to check the refit reproduces it); writes only to --out (default
/home/node/.devstate/realist-training/analysis/drivers): driver_stress.json (every number) and driver_stress.txt
(a readable report). Nothing in the repository or the site data is changed. Standard library only.

What it does
  1. Refits the published model exactly (features + neighbourhood + quarter + "nearby sales", one 3-SD trimmed
     refit) and checks the headline effects against model.json.
  2. Standard errors: the page's HC1 (each sale independent) against cluster-robust CR1 by neighbourhood, by ZIP and
     by parcel; and two bootstraps from per-group sufficient statistics (X'X, X'y per group, trimming and the nearby
     regressor held fixed): sales resampled in random groups (= an ordinary sale bootstrap) and whole neighbourhoods
     resampled (cluster bootstrap).
  3. Benjamini-Hochberg at 5% over the effects the page shows, under each kind of standard error.
  4. Stability: refits on each time half, on cheaper / middle / dearer neighbourhood thirds (by the fitted
     neighbourhood level, not the sale price, so the outcome is not used to select), with no trimming, without the
     nearby-sales term, with a $30k price floor, and without sales whose city record probably post-dates the sale;
     plus drop-one-group variants for overlapping factors (exact, from the fitted inverse).
  5. Accuracy: the page's own backtest reproduced; a recent time split (fit on everything before the last ~6
     months, carry the last two quarters' level forward, as the listing estimate does); grouped k-fold by parcel;
     in-sample for comparison. By home type, by sale-price band (the page's segments) and by estimate band, with
     median sale/estimate per estimate band and per year (calibration).
  6. Leakage and data checks: own-parcel sales among the nearby comparables, repeat sales across the split, the
     assessor's current value, low prices, and how often a "rehabbed / new" rating probably came after the sale.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import random
import sys
import time
from array import array
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import model as M  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/drivers"
LOG11 = math.log(1.1)
SOFT_REL = 1 / 3          # a variant that moves an effect by more than a third of its size...
SOFT_ABS = 1.0            # ...and by more than 1 percentage point makes the size "soft"
FLIP_MIN = 0.5            # an opposite-sign variant counts as a flip only when at least this many % from zero
RESALE_JUMP = math.log(1.5)   # resold within RESALE_DAYS for 1.5x the market-adjusted price: a likely renovation
RESALE_DAYS = 3 * 365
ASSESS_JUMP = 1.5         # assessed value grew 1.5x more than the city's for that sale year: likely improvement
PRICE_FLOOR = 30_000


# ---- small pure helpers (tested in tools/tests/test_driver_stress.py) --------------------------------------------

def p_two_sided(z):
    return math.erfc(abs(z) / math.sqrt(2))


def bh_qvalues(pvals):
    """Benjamini-Hochberg adjusted p-values (q-values), same order as the input."""
    n = len(pvals)
    order = sorted(range(n), key=lambda i: pvals[i])
    q = [0.0] * n
    best = 1.0
    for rank in range(n, 0, -1):
        i = order[rank - 1]
        best = min(best, pvals[i] * n / rank)
        q[i] = best
    return q


def quantile(values, qq):
    s = sorted(values)
    if not s:
        return None
    pos = qq * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def sd(values):
    n = len(values)
    if n < 2:
        return None
    m = sum(values) / n
    return math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1))


def fold_of(key, k, seed=0):
    """Deterministic fold 0..k-1 for a group key (all sales of one parcel land in one fold)."""
    h = hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()
    return int(h[:12], 16) % k


def verdict(pub, q, variants, rel=SOFT_REL, abs_min=SOFT_ABS, flip_min=FLIP_MIN):
    """('solid' | 'direction solid, size soft' | 'not reliable', reasons) for one effect in %.

    q: BH q-value under the cluster bootstrap. variants: {name: effect % or None} from the stability refits."""
    reasons = []
    if q is None or q >= 0.05:
        reasons.append(f"not clearly non-zero after correction (q={q:.3f})" if q is not None else "no q-value")
    flips = [n for n, v in variants.items() if v is not None and pub * v < 0 and abs(v) >= flip_min]
    if flips:
        reasons.append("sign flips in: " + ", ".join(flips))
    if reasons:
        return "not reliable", reasons
    soft = [f"{n} ({v:+.1f})" for n, v in variants.items()
            if v is not None and abs(v - pub) > max(abs_min, rel * abs(pub))]
    if soft:
        return "direction solid, size soft", ["moves > 1/3 in: " + ", ".join(soft)]
    return "solid", []


def resale_flags(sales, jump=RESALE_JUMP, days=RESALE_DAYS):
    """sales: [(parcel, ordinal day, market-adjusted log price, index)]. Returns the set of indices sold again within
    `days` for at least `jump` more (market-adjusted): the earlier sale of a likely renovation or flip."""
    by = defaultdict(list)
    for parcel, day, adj, i in sales:
        if parcel:
            by[parcel].append((day, adj, i))
    out = set()
    for lst in by.values():
        lst.sort()
        for (d0, a0, i0), (d1, a1, _) in zip(lst, lst[1:]):
            if 0 < d1 - d0 <= days and a1 - a0 >= jump:
                out.add(i0)
    return out


def score_ratio(log_pred, y):
    """Median sale / estimate, in % above (+) or below (-) the estimate."""
    errs = [yy - p for p, yy in zip(log_pred, y)]
    return round((math.exp(M.median(errs)) - 1) * 100, 1) if errs else None


# ---- data --------------------------------------------------------------------------------------------------------

def load(store_dir, city, log):
    from engine import analytics
    from engine.characteristics import CITIES, lookup_name
    from engine.store import Store
    cfg = CITIES.get(city)
    if not cfg:
        return None
    store = Store(str(store_dir))
    rows = analytics.load(store, city)
    lookup = store.read_lookup(lookup_name(city))
    history = store.read_lookup(cfg["history"]) if cfg.get("history") else None
    records, dropped = M.records_from(rows, lookup, cfg, history or None)
    info = {r["id"]: (r["parcel"], r["zip"]) for r in rows}
    for r in records:
        r["parcel"], r["zip"] = info.get(r["id"], ("", ""))
    records.sort(key=lambda r: r["date"])
    log(f"  {len(records):,} modelled sales of {len(rows):,}")
    return {"cfg": cfg, "rows": rows, "records": records, "history": history or {}, "dropped": dict(dropped)}


# ---- effects -----------------------------------------------------------------------------------------------------

def col_of(design, driver, level):
    if driver in design.cont:
        return design.cont[driver][0]
    return design.levels.get(driver, {}).get(level)


def eff_pct(design, beta, key):
    """Effect % for (driver, level) from a coefficient vector, None when the design has no such column."""
    driver, level = key
    c = col_of(design, driver, level)
    if c is None or beta is None:
        return None
    b = beta[c] * (LOG11 if driver in design.cont else 1.0)
    return M.pct(b)


def area_spread(model_, beta=None):
    d = model_["design"]
    beta = beta or model_["beta"]
    raw = {a: (beta[c] if c is not None else 0.0) for a in d.area_n for c in [d.area_column(a)]}
    total = sum(d.area_n.values())
    mean = sum(raw[a] * n for a, n in d.area_n.items()) / total
    w = [(raw[a] - mean, n) for a, n in d.area_n.items() if n >= M.MIN_AREA]
    if len(w) < 4:
        return None
    return M.pct(M.weighted_quantile(w, 0.75) - M.weighted_quantile(w, 0.25))


def shown_effects(full, spec):
    """The effects the page shows: each driver's headline (the ranked chart) and every condition-ladder level."""
    out = []
    for r in M.driver_rows(full, spec, {}):
        h = r["headline"]
        if h:
            out.append({"driver": r["name"], "level": h["level"], "where": "ranked chart"})
    eff = M.effects(full)
    for name in ("Interior condition", "Exterior condition"):
        for lv in eff.get(name, []):
            if lv.get("ref") or lv.get("missing"):
                continue
            if not any(e["driver"] == name and e["level"] == lv["level"] for e in out):
                out.append({"driver": name, "level": lv["level"], "where": "condition ladder"})
    return out


def all_levels(full):
    out = []
    for name, rows in M.effects(full).items():
        for lv in rows:
            if not lv.get("ref") and not lv.get("missing"):
                out.append((name, lv["level"]))
    return out


# ---- standard errors ---------------------------------------------------------------------------------------------

def cluster_se(fitted, recs, groups, cols, singletons=False):
    """Diagonal of the CR1 sandwich H (sum_g s_g s_g') H for `cols`; s_g = sum of x_i e_i over the group's kept sales.
    singletons=True gives HC1 (every sale its own group)."""
    d, h, n, p = fitted["design"], fitted["h"], fitted["n"], fitted["design"].p
    hw = [h[c] for c in cols]
    scores = defaultdict(dict) if not singletons else None
    var = [0.0] * len(cols)
    ng = 0
    for i, (r, e, k) in enumerate(zip(recs, fitted["resid"], fitted["keep"])):
        if not k:
            continue
        nz = d.row(r, cache=False)
        if singletons:
            ng += 1
            for j, hc in enumerate(hw):
                u = e * sum(hc[c] * v for c, v in nz)
                var[j] += u * u
            continue
        s = scores[groups[i]]
        for c, v in nz:
            s[c] = s.get(c, 0.0) + v * e
    if not singletons:
        ng = len(scores)
        for s in scores.values():
            items = list(s.items())
            for j, hc in enumerate(hw):
                u = sum(hc[c] * v for c, v in items)
                var[j] += u * u
        factor = ng / max(1, ng - 1) * (n - 1) / max(1, n - p)
    else:
        factor = n / max(1, n - p)
    return [math.sqrt(max(0.0, factor * v)) for v in var], ng


def group_stats(fitted, recs, groups):
    """Per-group X'X (flat p*p) and X'y over the kept sales."""
    d, p = fitted["design"], fitted["design"].p
    a, b = {}, {}
    for r, k, g in zip(recs, fitted["keep"], groups):
        if not k:
            continue
        if g not in a:
            a[g] = array("d", bytes(8 * p * p))
            b[g] = [0.0] * p
        ag, bg, y = a[g], b[g], r["y"]
        nz = d.row(r, cache=False)
        for ca, va in nz:
            bg[ca] += va * y
            base = ca * p
            for cb, vb in nz:
                ag[base + cb] += va * vb
    return a, b


def bootstrap(fitted, recs, groups, cols, draws, seed, log, label):
    """Resample whole groups with replacement; refit from the groups' sufficient statistics. Returns per column the
    list of coefficient draws."""
    p = fitted["design"].p
    t0 = time.time()
    a, b = group_stats(fitted, recs, groups)
    keys = sorted(a)
    log(f"  bootstrap ({label}): {len(keys)} groups, statistics in {time.time() - t0:.0f}s")
    rng = random.Random(seed)
    out = [[] for _ in cols]
    for rep in range(draws):
        w = Counter(rng.choice(keys) for _ in keys)
        A = [0.0] * (p * p)
        B = [0.0] * p
        for g, m in w.items():
            ag, bg = a[g], b[g]
            A = [x + m * y for x, y in zip(A, ag)]
            B = [x + m * y for x, y in zip(B, bg)]
        mat = [A[i * p:(i + 1) * p] for i in range(p)]
        for i in range(1, p):
            mat[i][i] += M.RIDGE
        low = M.cholesky(mat)
        if low is None:
            continue
        beta = M.chol_solve(low, B)
        for j, c in enumerate(cols):
            out[j].append(beta[c])
        if (rep + 1) % 25 == 0:
            log(f"    {label}: {rep + 1}/{draws} draws, {time.time() - t0:.0f}s")
    del a, b
    return out


# ---- fits --------------------------------------------------------------------------------------------------------

def fit(spec, recs, trim=True):
    old = M.TRIM
    if not trim:
        M.TRIM = 1e9
    try:
        return M.fit(M.Design(spec, recs), recs, robust=False)
    finally:
        M.TRIM = old


def published(data, log):
    """The published effects model, rebuilt exactly as engine/model.py analyse() does it."""
    cfg, records = data["cfg"], data["records"]
    spec = cfg["spec"]
    t0 = time.time()
    comps = M.nearby_sales(records)
    base_full = fit(spec, records)
    rec_full = M.with_features(records, **{M.NEARBY["name"]: M.nearby_feature(comps, base_full["resid"])})
    spec_nb = spec + [M.NEARBY]
    full = fit(spec_nb, rec_full)
    log(f"  published model refitted ({full['n']:,} sales, {full['trimmed']:,} trimmed), {time.time() - t0:.0f}s")
    return {"comps": comps, "base_full": base_full, "rec_full": rec_full, "spec_nb": spec_nb, "full": full}


# ---- accuracy ----------------------------------------------------------------------------------------------------

def scores_by(errors, recs, preds_log, label_fns):
    out = {}
    for name, fn in label_fns.items():
        groups = defaultdict(list)
        for e, r, pl in zip(errors, recs, preds_log):
            groups[fn(r, pl)].append(e)
        order = [b[2] for b in M.PRICE_BANDS] if "band" in name else sorted(groups, key=lambda g: -len(groups[g]))
        out[name] = [{"label": g, **M.score(groups[g]),
                      "saleOverEstimate": round((math.exp(-M.median(groups[g])) - 1) * 100, 1)}
                     for g in order if groups.get(g)]
    return out


LABELS = {
    "type": lambda r, pl: r["type"],
    "sale band (page)": lambda r, pl: M.band_of(r["price"]),
    "estimate band": lambda r, pl: M.band_of(math.exp(pl)),
}


def time_split(data, pub, cut, level_n, log, label, floor=None):
    """Fit on sales dated <= cut, predict later ones. Returns scores for 'model' (features + neighbourhood), 'nearby'
    (features + nearby sales, the page's hero number) and the assessor's value set before the sale, on the same sales
    the page would use, plus breakdowns and calibration."""
    cfg, records = data["cfg"], data["records"]
    spec, comps = cfg["spec"], pub["comps"]
    t0 = time.time()
    keep_idx = list(range(len(records))) if floor is None else [i for i, r in enumerate(records) if r["price"] >= floor]
    recs = [records[i] for i in keep_idx]
    if floor is not None:      # comparables restricted to the kept sales: re-index
        pos = {i: j for j, i in enumerate(keep_idx)}
        cps = [[pos[c] for c in comps[i] if c in pos] for i in keep_idx]
    else:
        cps = comps
    n_train = sum(1 for r in recs if r["date"] <= cut)
    train, test = recs[:n_train], recs[n_train:]
    base = fit(spec, train)
    level = sum(M.time_effects(base)[q] for q in base["design"].periods[-level_n:]) / level_n
    near = M.nearby_feature(cps, base["resid"] + [r["y"] - p for r, p in zip(test, M.predict(base, test, period_effect=level))])
    rec_nb = M.with_features(recs, **{M.NEARBY["name"]: near})
    nb = fit(pub["spec_nb"], rec_nb[:n_train])
    nb_level = sum(M.time_effects(nb)[q] for q in nb["design"].periods[-level_n:]) / level_n
    preds = {"model": M.predict(base, test, period_effect=level),
             "nearby": M.predict(nb, rec_nb[n_train:], period_effect=nb_level)}
    have_prior = any(r["prior"] for r in test)
    if have_prior:
        preds["assessor"] = [math.log(r["prior"]) if r["prior"] else None for r in test]
    ppsf = M.ppsf_baseline(train, test, f"{base['design'].periods[-1][:4]}-01-01")
    idx = [i for i, r in enumerate(test) if ppsf[i] is not None and r["value"] and (r["prior"] or not have_prior)]
    sub = [test[i] for i in idx]
    periods = [r["period"] for r in sub]
    out = {"label": label, "cut": cut, "levelQuarters": base["design"].periods[-level_n:], "trainSales": len(train),
           "testSales": len(test), "scored": len(sub), "testFrom": test[0]["date"] if test else None,
           "testTo": test[-1]["date"] if test else None, "methods": {}}
    for k, pr in preds.items():
        pl = [pr[i] for i in idx]
        raw = [p - r["y"] for p, r in zip(pl, sub)]
        aligned, _ = M.align(raw, periods)
        out["methods"][k] = {"forecast": M.score(raw), "aligned": M.score(aligned),
                             "by": scores_by(raw, sub, pl, LABELS) if k != "assessor" else None,
                             "byAligned": scores_by(aligned, sub, pl, LABELS) if k != "assessor" else None}
    # repeat sales across the split, and own-parcel comparables
    train_parcels = {r["parcel"] for r in train if r["parcel"]}
    rep = [j for j, r in enumerate(sub) if r["parcel"] in train_parcels]
    nrep = [j for j in range(len(sub)) if sub[j]["parcel"] not in train_parcels]
    raw_nb = [preds["nearby"][i] - test[i]["y"] for i in idx]
    out["repeatSale"] = {"share": round(len(rep) / max(1, len(sub)) * 100, 1),
                         "nearbyRepeat": M.score([raw_nb[j] for j in rep]),
                         "nearbyFirst": M.score([raw_nb[j] for j in nrep])}
    log(f"  time split {label}: train {len(train):,}, test {len(sub):,}, {time.time() - t0:.0f}s")
    return out, (base, nb, train, test, idx, rec_nb, n_train, cps)


def own_parcel_comps(data, pub, ctx):
    """How many sales have an earlier sale of the same parcel among their nearby comparables, and what removing it
    does to the nearby method's error (in the given time split)."""
    base, nb, train, test, idx, rec_nb, n_train, cps = ctx
    records = data["records"]
    own = [any(records[j]["parcel"] and records[j]["parcel"] == r["parcel"] for j in c) for r, c in zip(records, cps)]
    share_all = sum(own) / len(own) * 100
    resid = [r["y"] - p for r, p in zip(rec_nb, M.predict(base, records, period_effect=M.forecast_level(base, 2)))]
    near_clean = [M.median([resid[j] for j in c if records[j]["parcel"] != r["parcel"]])
                  if sum(1 for j in c if records[j]["parcel"] != r["parcel"]) >= M.NEAR_MIN else None
                  for r, c in zip(records, cps)]
    rec_clean = M.with_features(records, **{M.NEARBY["name"]: near_clean})
    nb2 = fit(pub["spec_nb"], rec_clean[:n_train])
    lvl = sum(M.time_effects(nb2)[q] for q in nb2["design"].periods[-2:]) / 2
    p2 = M.predict(nb2, rec_clean[n_train:], period_effect=lvl)
    sub = [test[i] for i in idx]
    e2 = [p2[i] - test[i]["y"] for i in idx]
    a2, _ = M.align(e2, [r["period"] for r in sub])
    test_own = [own[n_train + i] for i in idx]
    return {"shareAllSales": round(share_all, 1), "shareScored": round(sum(test_own) / max(1, len(test_own)) * 100, 1),
            "withoutOwnParcel": {"forecast": M.score(e2), "aligned": M.score(a2)}}


def kfold(data, k, seed, log):
    """Grouped k-fold by parcel, features + neighbourhood + quarter (the quarter of the sale is known): how well the
    model prices homes it has not seen, in the period it was fitted on."""
    cfg, records = data["cfg"], data["records"]
    spec = cfg["spec"]
    folds = [fold_of(r["parcel"] or r["id"], k, seed) for r in records]
    pred = [None] * len(records)
    t0 = time.time()
    for f in range(k):
        train = [r for r, g in zip(records, folds) if g != f]
        held = [(i, r) for i, (r, g) in enumerate(zip(records, folds)) if g == f]
        m = fit(spec, train)
        for (i, _), pv in zip(held, M.predict(m, [r for _, r in held], period_effect=0.0)):
            pred[i] = pv
        log(f"    fold {f + 1}/{k}, {time.time() - t0:.0f}s")
    errs = [p - r["y"] for p, r in zip(pred, records)]
    by_year = defaultdict(list)
    for e, r in zip(errs, records):
        by_year[r["date"][:4]].append(e)
    return {"k": k, "groupedBy": "parcel", "overall": M.score(errs),
            "by": scores_by(errs, records, pred, LABELS),
            "byYear": [{"year": y, **M.score(v), "saleOverEstimate": round((math.exp(-M.median(v)) - 1) * 100, 1)}
                       for y, v in sorted(by_year.items())]}, pred


# ---- the city record as of today vs at the sale --------------------------------------------------------------------

def history_values(row):
    out = {}
    for part in (row or {}).get("mv", "").split(";"):
        y, _, v = part.partition(":")
        try:
            out[int(y)] = float(v)
        except ValueError:
            pass
    return out


def condition_timing(data, pub):
    """How often a sale's 'rehabbed / new construction' rating probably came after the sale."""
    records, base_full = data["records"], pub["base_full"]
    te = M.time_effects(base_full)
    adj = [(r["parcel"], r["ord"], r["y"] - te.get(r["period"], 0.0), i) for i, r in enumerate(records)]
    resold = resale_flags(adj)
    # assessed-value jump after the sale, beyond the city's for the same sale year
    hist = data["history"]
    ratio = {}
    for i, r in enumerate(records):
        hv = history_values(hist.get(r["parcel"]))
        if not hv:
            continue
        last = max(hv)
        y = int(r["date"][:4])
        if y < last and hv.get(y) and hv[y] >= 10000:
            ratio[i] = hv[last] / hv[y]
    cohort = defaultdict(list)
    for i, v in ratio.items():
        cohort[records[i]["date"][:4]].append(v)
    med = {y: M.median(v) for y, v in cohort.items()}
    jumped = {i for i, v in ratio.items() if v / med[records[i]["date"][:4]] >= ASSESS_JUMP}
    flagged = resold | jumped
    by_level = defaultdict(lambda: Counter())
    for i, r in enumerate(records):
        lv = r["f"].get("Interior condition") or "Not recorded"
        c = by_level[lv]
        c["n"] += 1
        c["resold"] += i in resold
        c["jumped"] += i in jumped
        c["either"] += i in flagged
    rehab_year = defaultdict(lambda: Counter())
    for i, r in enumerate(records):
        if r["f"].get("Interior condition") in ("New construction", "Rehabbed"):
            c = rehab_year[r["date"][:4]]
            c["n"] += 1
            c["either"] += i in flagged
            c["resold"] += i in resold
    pc = lambda a, b: round(a / b * 100, 1) if b else None
    return {
        "rule": f"earlier sale of a parcel resold within {RESALE_DAYS // 365} years for >= 1.5x (market-adjusted), "
                f"or assessed value grew >= {ASSESS_JUMP}x more than the city's median for that sale year",
        "flaggedShare": pc(len(flagged), len(records)),
        "byInteriorLevel": {lv: {"n": c["n"], "resold": pc(c["resold"], c["n"]), "assessJump": pc(c["jumped"], c["n"]),
                                 "either": pc(c["either"], c["n"])} for lv, c in sorted(by_level.items(), key=lambda x: -x[1]["n"])},
        "rehabOrNewByYear": {y: {"n": c["n"], "flagged": pc(c["either"], c["n"]), "resold": pc(c["resold"], c["n"])}
                             for y, c in sorted(rehab_year.items())},
    }, flagged, resold


def overlap(records):
    """How much the overlapping factors coincide."""
    f = [r["f"] for r in records]
    both = Counter((x.get("Interior condition"), x.get("Exterior condition")) for x in f)
    same = sum(n for (a, b), n in both.items() if a and b and a == b)
    rated = sum(n for (a, b), n in both.items() if a and b)
    form_type = Counter((x.get("Building form"), x.get("Home type")) for x in f)
    beds = defaultdict(list)
    for x in f:
        if x.get("Floor area") is not None and x.get("Bedrooms"):
            beds[x["Bedrooms"]].append(math.exp(x["Floor area"]))
    return {"interiorEqualsExterior": round(same / max(1, rated) * 100, 1),
            "formByType": {f"{a} / {b}": n for (a, b), n in form_type.most_common(12)},
            "medianSqftByBedrooms": {k: round(M.median(v)) for k, v in sorted(beds.items())}}


# ---- main --------------------------------------------------------------------------------------------------------

def run(args, log=print):
    t0 = time.time()
    data = load(args.store, args.city, log)
    if data is None:
        msg = (f"{args.city}: no property-characteristics entry in engine/characteristics.py CITIES, so the engine "
               f"builds no model.json and the Price drivers page shows 'not yet available'. Nothing to test.")
        log(msg)
        return {"city": args.city, "note": msg}
    records, cfg = data["records"], data["cfg"]
    report = {"city": args.city, "run": dt.datetime.now().isoformat(timespec="seconds"), "modelled": len(records),
              "dropped": data["dropped"]}

    # 1. the published fit
    pub = published(data, log)
    full, rec_full, spec_nb = pub["full"], pub["rec_full"], pub["spec_nb"]
    d = full["design"]
    shown = shown_effects(full, spec_nb)
    keys = [(e["driver"], e["level"]) for e in shown]
    cols = [col_of(d, *k) for k in keys]
    page = None
    mj = ROOT / "web" / "public" / "data" / args.city / "model.json"
    if mj.exists():
        page = json.load(open(mj, encoding="utf-8"))
        ph = {dv["name"]: dv["headline"]["pct"] for dv in page["drivers"] if dv.get("headline")}
        report["reproduced"] = {k[0]: {"page": ph.get(k[0]), "refit": eff_pct(d, full["beta"], k)}
                                for k, e in zip(keys, shown) if e["where"] == "ranked chart"}
        report["reproduced"]["Neighbourhood"] = {"page": ph.get("Neighbourhood"), "refit": area_spread(full)}

    # 2. standard errors
    log("  standard errors")
    hc1, _ = cluster_se(full, rec_full, None, cols, singletons=True)
    se_area, g_area = cluster_se(full, rec_full, [r["area"] for r in rec_full], cols)
    se_zip, g_zip = cluster_se(full, rec_full, [r["zip"] or r["area"] for r in rec_full], cols)
    se_parcel, g_parcel = cluster_se(full, rec_full, [r["parcel"] or r["id"] for r in rec_full], cols)
    rng = random.Random(args.seed)
    rand_groups = [rng.randrange(args.groups) for _ in rec_full]
    boot_sale = bootstrap(full, rec_full, rand_groups, cols, args.boot, args.seed, log, "sales")
    boot_area = bootstrap(full, rec_full, [r["area"] for r in rec_full], cols, args.boot, args.seed + 1, log, "neighbourhoods")

    # 4. variants
    log("  variants")
    variants, confound = {}, {}
    median_date = records[len(records) // 2]["date"]
    halves = {"first half": [r for r in rec_full if r["date"] <= median_date],
              "second half": [r for r in rec_full if r["date"] > median_date]}
    _, raw_area, mean_area = M.area_premiums(full)
    w = sorted(((raw_area[a] - mean_area, n, a) for a, n in d.area_n.items()))
    total = sum(n for _, n, _ in w)
    third, acc = {}, 0
    for v, n, a in w:
        third[a] = min(2, int(acc / total * 3))
        acc += n
    thirds = {name: [r for r in rec_full if third.get(r["area"]) == t]
              for t, name in enumerate(("cheaper areas", "middle areas", "dearer areas"))}
    cond_t, flagged, resold = condition_timing(data, pub)
    subsets = {**halves, **thirds,
               f"price >= ${PRICE_FLOOR // 1000}k": [r for r in rec_full if r["price"] >= PRICE_FLOOR],
               "record likely after sale removed": [r for i, r in enumerate(rec_full) if i not in flagged],
               "sales before a big resale removed": [r for i, r in enumerate(rec_full) if i not in resold]}
    fits = {}
    for name, recs in subsets.items():
        fits[name] = fit(spec_nb, recs)
        log(f"    {name}: {fits[name]['n']:,} sales, {time.time() - t0:.0f}s")
    fits["no trimming"] = fit(spec_nb, rec_full, trim=False)
    fits["no nearby-sales term"] = pub["base_full"]
    for name, m in fits.items():
        variants[name] = {"effects": [eff_pct(m["design"], m["beta"], k) for k in keys], "n": m["n"],
                          "spread": area_spread(m)}
    restricted = {"no neighbourhood term": d.groups["Neighbourhood"],
                  "no neighbourhood, no nearby": d.groups["Neighbourhood"] + d.groups[M.NEARBY["name"]]}
    for g in ("Bedrooms", "Bathrooms", "Stories", "Home type", "Building form", "Interior condition",
              "Exterior condition", "Quality grade", "Age at sale", "Floor area"):
        if d.groups.get(g):
            restricted[f"without {g}"] = d.groups[g]
    restricted["without bedrooms, bathrooms, stories"] = sum((d.groups.get(g, []) for g in ("Bedrooms", "Bathrooms", "Stories")), [])
    for name, gcols in restricted.items():
        b = M.restricted(full, gcols)
        confound[name] = [eff_pct(d, b, k) if col_of(d, *k) not in gcols else None for k in keys]

    # 3. multiple comparisons
    beta_pub = [full["beta"][c] for c in cols]
    def qset(ses):
        ps = [p_two_sided(b / s) if s else 1.0 for b, s in zip(beta_pub, ses)]
        return ps, bh_qvalues(ps)
    boot_sd_sale = [sd(v) for v in boot_sale]
    boot_sd_area = [sd(v) for v in boot_area]
    ses = {"HC1 (page)": hc1, f"CR1 neighbourhood ({g_area})": se_area, f"CR1 ZIP ({g_zip})": se_zip,
           f"CR1 parcel ({g_parcel:,})": se_parcel, "bootstrap sales": boot_sd_sale, "bootstrap neighbourhoods": boot_sd_area}
    mc = {}
    for name, s in ses.items():
        ps, qs = qset(s)
        mc[name] = {"clear": sum(1 for q in qs if q < 0.05), "of": len(qs), "q": qs, "p": ps}

    effects_out = []
    q_area = mc["bootstrap neighbourhoods"]["q"]
    stab_names = [n for n in variants if n != "price >= $30k"] + ["price >= $30k"]
    for j, (k, e) in enumerate(zip(keys, shown)):
        pubv = eff_pct(d, full["beta"], k)
        scale = LOG11 if k[0] in d.cont else 1.0
        ci = lambda draws: [M.pct(quantile(draws, 0.025) * scale), M.pct(quantile(draws, 0.975) * scale)] if draws else None
        var = {n: variants[n]["effects"][j] for n in stab_names}
        if k[0] == M.NEARBY["name"]:
            var.pop("no nearby-sales term", None)
        v, why = verdict(pubv, q_area[j], var)
        effects_out.append({
            "driver": k[0], "level": k[1], "where": e["where"], "n": d.counts[k[0]].get(k[1], d.counts[k[0]].get("recorded")),
            "pct": pubv, "hc1": [M.pct((beta_pub[j] - M.Z * hc1[j]) * scale), M.pct((beta_pub[j] + M.Z * hc1[j]) * scale)],
            "cr1Area": [M.pct((beta_pub[j] - M.Z * se_area[j]) * scale), M.pct((beta_pub[j] + M.Z * se_area[j]) * scale)],
            "bootSales": ci(boot_sale[j]), "bootAreas": ci(boot_area[j]),
            "seRatioAreaVsHC1": round(boot_sd_area[j] / hc1[j], 1) if hc1[j] and boot_sd_area[j] else None,
            "qArea": q_area[j], "variants": var,
            "confounding": {n: v2[j] for n, v2 in confound.items()},
            "verdict": v, "why": why})
    report["effects"] = effects_out
    report["neighbourhoodSpread"] = {"published": area_spread(full), **{n: variants[n]["spread"] for n in variants}}
    report["multipleComparisons"] = {n: {"clear": v["clear"], "of": v["of"]} for n, v in mc.items()}
    levels = all_levels(full)
    report["allLevelsCount"] = len(levels)
    report["fit"] = {"n": full["n"], "trimmed": full["trimmed"], "r2": round(full["r2"], 3), "p": d.p}
    report["conditionTiming"] = cond_t
    report["overlap"] = overlap(records)

    # 5. accuracy
    log("  accuracy")
    acc = {}
    acc["page backtest (reproduced)"], _ = time_split(data, pub, M.TRAIN_END, 4, log, "page: fit through 2024, 2024 level")
    latest = dt.date.fromisoformat(records[-1]["date"])
    back = latest - dt.timedelta(days=182)
    q_start = dt.date(back.year, 3 * ((back.month - 1) // 3) + 1, 1)
    cut = (q_start - dt.timedelta(days=1)).isoformat()
    acc["recent 6 months"], ctx = time_split(data, pub, cut, 2, log, f"fit through {cut}, last 2 quarters' level")
    acc["recent 6 months"]["ownParcelComps"] = own_parcel_comps(data, pub, ctx)
    acc[f"recent 6 months, price >= ${PRICE_FLOOR // 1000}k"], _ = time_split(
        data, pub, cut, 2, log, f"as above, sales >= ${PRICE_FLOOR:,} only", floor=PRICE_FLOOR)
    log("  k-fold")
    acc["kfold"], _ = kfold(data, args.folds, args.seed, log)
    ins = [-e for e in pub["base_full"]["resid"]]
    acc["in-sample (features + neighbourhood, all sales)"] = M.score(ins)
    acc["in-sample (published nearby fit, all sales)"] = M.score([-e for e in full["resid"]])
    if page:
        acc["page shows"] = {m["id"]: {"aligned": m["aligned"], "forecast": m["forecast"]} for m in page["backtest"]["methods"]}
        acc["page shows by band"] = [{"label": b["label"], "n": b["n"], "model": b["model"]["mdape"],
                                      "nearby": b["nearby"]["mdape"], "modelBias": b["model"]["bias"]} for b in page["backtest"]["byBand"]]
    report["accuracy"] = acc

    # data checks
    rows = data["rows"]
    lows = Counter("10-20k" if r["price"] < 20000 else "20-30k" if r["price"] < 30000 else "30-50k" for r in rows if r["price"] < 50000)
    by_parcel = defaultdict(list)
    for r in records:
        if r["parcel"]:
            by_parcel[r["parcel"]].append(r["ord"])
    quick = sum(1 for v in by_parcel.values() for a, b in zip(sorted(v), sorted(v)[1:]) if b - a <= 90)
    cur_eq = [r for r in records if r["date"] >= "2025-01-01" and r["value"]]
    report["dataChecks"] = {
        "lowPrices": dict(lows), "lowPriceShare": round(sum(lows.values()) / len(rows) * 100, 1),
        "resoldWithin90Days": quick,
        "currentValueWithin2pctOfPrice(2025+ sales)": round(sum(1 for r in cur_eq if abs(r["value"] / r["price"] - 1) <= 0.02) / max(1, len(cur_eq)) * 100, 1),
        "priorValueWithin2pctOfPrice(2025+ sales)": round(sum(1 for r in cur_eq if r["prior"] and abs(r["prior"] / r["price"] - 1) <= 0.02) / max(1, len(cur_eq)) * 100, 1),
    }
    report["seconds"] = round(time.time() - t0)
    return report


def text_report(rep):
    if "note" in rep:
        return rep["note"] + "\n"
    L = []
    w = L.append
    w(f"PRICE DRIVERS STRESS TEST - {rep['city']} - {rep['run']}  ({rep['modelled']:,} modelled sales, fit n={rep['fit']['n']:,}, trimmed {rep['fit']['trimmed']:,})")
    if rep.get("reproduced"):
        w("\nRefit vs page headline (%): " + "; ".join(f"{k} {v['page']} / {v['refit']}" for k, v in rep["reproduced"].items()))
    w("\nMULTIPLE COMPARISONS (BH 5%) over the effects shown:")
    for k, v in rep["multipleComparisons"].items():
        w(f"  {k:32s} {v['clear']}/{v['of']} clear")
    w(f"  (all non-reference levels in the model: {rep['allLevelsCount']})")
    w("\nEFFECTS  (pct; 95% CI under HC1 [page] vs neighbourhood bootstrap; SE ratio; q; verdict)")
    for e in rep["effects"]:
        w(f"  {e['driver'][:20]:20s} {e['level'][:22]:22s} {e['pct']:+6.1f}  HC1 {e['hc1'][0]:+.1f}..{e['hc1'][1]:+.1f}"
          f"  boot-area {e['bootAreas'][0]:+.1f}..{e['bootAreas'][1]:+.1f}  CR1-area {e['cr1Area'][0]:+.1f}..{e['cr1Area'][1]:+.1f}  x{e['seRatioAreaVsHC1']}  q={e['qArea']:.3g}  -> {e['verdict']}")
        w("      variants: " + ", ".join(f"{n}={'-' if v is None else f'{v:+.1f}'}" for n, v in e["variants"].items()))
        w("      confounding: " + ", ".join(f"{n}={'-' if v is None else f'{v:+.1f}'}" for n, v in e["confounding"].items()))
        for why in e["why"]:
            w("      * " + why)
    w("\nNeighbourhood spread (upper vs lower quartile area, %): " + ", ".join(f"{k}={v}" for k, v in rep["neighbourhoodSpread"].items()))
    w("\nACCURACY (typical = median absolute % error; bias = median log error, + = estimate high)")
    for name, a in rep["accuracy"].items():
        if isinstance(a, dict) and "methods" in a:
            w(f"  {name}: {a['label']}; scored {a['scored']:,} sales {a['testFrom']}..{a['testTo']}")
            for m, s in a["methods"].items():
                w(f"    {m:9s} forecast {s['forecast']['mdape']}% (bias {s['forecast']['bias']}%), aligned {s['aligned']['mdape']}%")
                if s.get("by"):
                    for seg, rows in s["by"].items():
                        w(f"      {seg}: " + "; ".join(f"{r['label']} n={r['n']} err {r['mdape']}% sale/est {r['saleOverEstimate']:+}%" for r in rows))
                    rows = s["byAligned"]["estimate band"]
                    w("      estimate band, quarter level matched: " + "; ".join(f"{r['label']} err {r['mdape']}% sale/est {r['saleOverEstimate']:+}%" for r in rows))
            if a.get("repeatSale"):
                rs = a["repeatSale"]
                w(f"    repeat sales of a parcel already in training: {rs['share']}% (nearby err {rs['nearbyRepeat']['mdape']}% vs {rs['nearbyFirst']['mdape']}%)")
            if a.get("ownParcelComps"):
                o = a["ownParcelComps"]
                w(f"    own-parcel earlier sale among comparables: {o['shareAllSales']}% of sales ({o['shareScored']}% scored); "
                  f"without it nearby forecast {o['withoutOwnParcel']['forecast']['mdape']}%, aligned {o['withoutOwnParcel']['aligned']['mdape']}%")
        elif name == "kfold":
            w(f"  k-fold by parcel (k={a['k']}, quarter known): {a['overall']}")
            for seg, rows in a["by"].items():
                w(f"      {seg}: " + "; ".join(f"{r['label']} n={r['n']} err {r['mdape']}% sale/est {r['saleOverEstimate']:+}%" for r in rows))
            w("      by year: " + "; ".join(f"{r['year']} err {r['mdape']}% sale/est {r['saleOverEstimate']:+}%" for r in a["byYear"]))
        else:
            w(f"  {name}: {json.dumps(a)[:600]}")
    w("\nCONDITION RECORD TIMING: " + rep["conditionTiming"]["rule"])
    w(f"  flagged {rep['conditionTiming']['flaggedShare']}% of sales")
    for lv, c in rep["conditionTiming"]["byInteriorLevel"].items():
        w(f"    {lv:22s} n={c['n']:6d} resold-up {c['resold']}%  assess-jump {c['assessJump']}%  either {c['either']}%")
    w("  rehabbed/new rated sales flagged, by sale year: " + ", ".join(f"{y} {c['flagged']}% / resold-up {c['resold']}% (n={c['n']})" for y, c in rep["conditionTiming"]["rehabOrNewByYear"].items()))
    w("\nOVERLAP: " + json.dumps(rep["overlap"]))
    w("DATA CHECKS: " + json.dumps(rep["dataChecks"]))
    w(f"\n({rep['seconds']}s)")
    return "\n".join(L) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--store", default=str(ROOT / "store"))
    p.add_argument("--city", default="philadelphia")
    p.add_argument("--out", default=OUT)
    p.add_argument("--boot", type=int, default=200, help="bootstrap draws (each kind)")
    p.add_argument("--groups", type=int, default=200, help="random groups for the sale bootstrap")
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--seed", type=int, default=7)
    args = p.parse_args(argv)
    log = lambda m: print(m, flush=True)
    rep = run(args, log)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = "driver_stress" if args.city == "philadelphia" else f"driver_stress_{args.city}"
    with open(out / f"{stem}.json", "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    txt = text_report(rep)
    with open(out / f"{stem}.txt", "w", encoding="utf-8") as f:
        f.write(txt)
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
