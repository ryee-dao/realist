#!/usr/bin/env python3
"""Buyer-attention study, POST-HOC checks (not pre-registered; reported as such).

  python3 -I tools/ba_posthoc.py <out_dir> <zhvi_zip_3cities.csv.gz>

Is the attention level (S2) just a stand-in for the ZIP's price level (cheaper ZIPs rising more) or for a fixed
ZIP trait? Partial rank correlation of S2 with the outcome given momentum AND ZHVI price level at t-1; same with
the attention level frozen at its 2019 value (a fixed trait); momentum on exactly the S1/S2 ZIP-origins.
"""
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ba_test as bt  # noqa: E402


def resid_multi(a, cs):
    """Residual of a on several regressors (normal equations, tiny systems)."""
    n = len(a)
    X = [[1.0] + [c[i] for c in cs] for i in range(n)]
    k = len(X[0])
    A = [[sum(X[r][i] * X[r][j] for r in range(n)) for j in range(k)] for i in range(k)]
    b = [sum(X[r][i] * a[r] for r in range(n)) for i in range(k)]
    # gaussian elimination
    M = [row[:] + [bb] for row, bb in zip(A, b)]
    for i in range(k):
        piv = max(range(i, k), key=lambda r: abs(M[r][i]))
        M[i], M[piv] = M[piv], M[i]
        if abs(M[i][i]) < 1e-12:
            return None
        for r in range(k):
            if r != i:
                f = M[r][i] / M[i][i]
                M[r] = [x - f * y for x, y in zip(M[r], M[i])]
    beta = [M[i][k] / M[i][i] for i in range(k)]
    return [a[r] - sum(beta[j] * X[r][j] for j in range(k)) for r in range(n)]


def pooled(pairs):
    sab = sum(sum(x * y for x, y in zip(a, b)) for a, b in pairs)
    saa = sum(sum(x * x for x in a) for a, b in pairs)
    sbb = sum(sum(y * y for y in b) for a, b in pairs)
    return sab / math.sqrt(saa * sbb) if saa > 0 and sbb > 0 else None


def main(outdir, zhvi_path):
    H = bt.load_hot(os.path.join(outdir, "hot_3cities.csv"))
    Z = bt.load_zillow(zhvi_path)
    out = {}
    org = bt.split(bt.build(H, Z, "S2", bt.FIRST, bt.LAST), bt.CONF_YEARS)
    s1 = bt.split(bt.build(H, Z, "S1", bt.FIRST, bt.LAST), bt.CONF_YEARS)
    # momentum on the same ZIP-origins as S1/S2: its own ranks are o["cr"]
    st = [bt.ostats({**o, "xr": o["cr"], "rx": [0.0] * len(o["cr"]), "rxr": o["cr"]}, 1) for o in org]
    out["momentum_same_set"] = {"all": bt.agg(st), **{c: bt.agg([s for s, o in zip(st, org) if o["city"] == c])
                                                     for c in bt.CITIES}}
    # level controls
    rows = {"given_mom": [], "given_mom_level": [], "level_alone": [], "frozen2019_given_mom_level": [],
            "s2_given_mom_level_s1": []}
    by_city = {c: {k: [] for k in rows} for c in bt.CITIES}
    corr_level = []
    s1map = {(o["city"], o["t"]): dict(zip(o["zips"], o["xr"])) for o in s1}
    for o in org:
        t = o["t"]
        lvl = bt.pct_ranks([math.log(Z[z][1][t - 1]) for z in o["zips"]])
        fr = [bt.s2(H[z], 2019 * 12 + 12) for z in o["zips"]]     # demand averaged Oct-Dec 2019
        xr, yr, cr = o["xr"], o["yr"], o["cr"]
        corr_level.append(pooled([(bt.resid(xr, [0.5] * len(xr)) if False else [a - 0.5 for a in xr],
                                   [a - 0.5 for a in lvl])]))
        cand = {
            "given_mom": (resid_multi(xr, [cr]), resid_multi(yr, [cr])),
            "given_mom_level": (resid_multi(xr, [cr, lvl]), resid_multi(yr, [cr, lvl])),
            "level_alone": ([-(a - 0.5) for a in lvl], [b - 0.5 for b in yr]),
        }
        idx = [i for i, v in enumerate(fr) if v is not None]
        if len(idx) >= 10:
            frr = bt.pct_ranks([fr[i] for i in idx])
            sub = lambda v: [v[i] for i in idx]  # noqa: E731
            cand["frozen2019_given_mom_level"] = (resid_multi(frr, [sub(cr), sub(lvl)]),
                                                  resid_multi(sub(yr), [sub(cr), sub(lvl)]))
        m1 = s1map.get((o["city"], t))
        if m1 and all(z in m1 for z in o["zips"]):
            s1r = [m1[z] for z in o["zips"]]
            cand["s2_given_mom_level_s1"] = (resid_multi(xr, [cr, lvl, s1r]), resid_multi(yr, [cr, lvl, s1r]))
        for k, v in cand.items():
            if v[0] is not None and v[1] is not None:
                rows[k].append(v)
                by_city[o["city"]][k].append(v)
    out["s2_vs_price_level_rank_corr_median"] = sorted(corr_level)[len(corr_level) // 2]
    out["partials"] = {k: {"all": pooled(v), **{c: pooled(by_city[c][k]) for c in bt.CITIES}, "origins": len(v)}
                       for k, v in rows.items()}
    # year-block bootstrap of the given_mom_level partial (cities jointly)
    rng = random.Random(bt.SEED + 7)
    years = sorted({o["year"] for o in org})
    yr_pairs = {y: [] for y in years}
    k_org = [o for o in org]
    j = 0
    for o in k_org:
        t = o["t"]
        lvl = bt.pct_ranks([math.log(Z[z][1][t - 1]) for z in o["zips"]])
        yr_pairs[o["year"]].append((resid_multi(o["xr"], [o["cr"], lvl]), resid_multi(o["yr"], [o["cr"], lvl])))
    per_year = {y: pooled(v) for y, v in yr_pairs.items()}
    draws = []
    for _ in range(2000):
        pick = []
        for _ in years:
            pick += yr_pairs[years[rng.randrange(len(years))]]
        draws.append(pooled(pick))
    draws.sort()
    out["given_mom_level_per_year"] = per_year
    out["given_mom_level_boot95"] = (bt.quantile(draws, 0.025), bt.quantile(draws, 0.975))
    # discovery-period counterpart
    d = bt.split(bt.build(H, Z, "S2", bt.FIRST, bt.LAST), bt.DISC_YEARS)
    pr = []
    for o in d:
        lvl = bt.pct_ranks([math.log(Z[z][1][o["t"] - 1]) for z in o["zips"]])
        pr.append((resid_multi(o["xr"], [o["cr"], lvl]), resid_multi(o["yr"], [o["cr"], lvl])))
    out["discovery_given_mom_level"] = pooled(pr)
    with open(os.path.join(outdir, "posthoc.json"), "w", encoding="utf-8") as f:
        json.dump(bt.clean(out), f, indent=1)
    print(json.dumps(bt.clean(out), indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
