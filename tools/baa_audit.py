#!/usr/bin/env python3
"""Independent audit of the buyer-attention result (analysis only; changes nothing in the engine or site).

  python3 -I tools/baa_audit.py <buyer-attention dir> <zhvi_zip_3cities.csv.gz> <out_dir>

Pre-registration: <out_dir>/preregistration.md. Written from scratch (does not import ba_test) so the
reproduction is independent. Writes <out_dir>/audit.json and <out_dir>/audit.txt.
"""
import csv
import gzip
import json
import math
import os
import random
import sys
import time
from collections import defaultdict

SEED = 20261202
CITIES = ("philadelphia", "nyc", "chicago")
ZCITY = {("PA", "Philadelphia"): "philadelphia", ("IL", "Chicago"): "chicago", ("NY", "New York"): "nyc"}
FIRST, LAST = 2018 * 12 + 10, 2025 * 12 + 6
CONF = (2022, 2023, 2024, 2025)
NPERM = int(os.environ.get("BAA_NPERM", "2000"))
NBOOT = int(os.environ.get("BAA_NBOOT", "2000"))
NCLUST = int(os.environ.get("BAA_NCLUST", "1000"))
LOG = []


def say(*a):
    s = " ".join(str(x) for x in a)
    LOG.append(s)
    print(s, flush=True)


def mi(y, m):
    return y * 12 + m - 1


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ loading (independent of ba_test)
def load_zhvi(path):
    Z = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        cols = [(j, mi(int(h[:4]), int(h[5:7]))) for j, h in enumerate(head) if h[:4].isdigit()]
        s, c, n = head.index("State"), head.index("City"), head.index("RegionName")
        tiers = [h for h in head if "tier" in h.lower()]
        for row in r:
            city = ZCITY.get((row[s], row[c]))
            if city:
                Z[row[n].zfill(5)] = (city, {t: float(row[j]) for j, t in cols if row[j] != ""})
    return Z, tiers


def load_hot(path):
    H = defaultdict(dict)
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            m = r["month_date_yyyymm"]
            H[r["postal_code"]][mi(int(m[:4]), int(m[4:6]))] = {
                "vs": num(r["page_view_count_per_property_vs_us"]), "d": num(r["demand_score"]),
                "flag": r["quality_flag"] == "1", "dom": num(r["median_days_on_market"]),
                "lp": num(r["median_listing_price"])}
    return H


def s2(h, t):
    v = [h[m]["d"] for m in (t - 1, t - 2, t - 3) if m in h and h[m]["d"] is not None]
    return sum(v) / 3 if len(v) == 3 else None


def s1ok(h, t):
    for m in (t - 1, t - 2, t - 3):
        a, b = h.get(m), h.get(m - 12)
        if not a or not b or not a["vs"] or not b["vs"] or a["vs"] <= 0 or b["vs"] <= 0:
            return False
    return True


def lvs(h, t):
    v = [math.log(h[m]["vs"]) for m in (t - 1, t - 2, t - 3) if m in h and h[m]["vs"] and h[m]["vs"] > 0]
    return sum(v) / 3 if len(v) == 3 else None


def lg(p, a, b):
    return 100 * math.log(p[a] / p[b]) if a in p and b in p and p[a] > 0 and p[b] > 0 else None


def median(xs):
    s = sorted(xs)
    n = len(s)
    return None if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def ranks(xs):
    n = len(xs)
    o = sorted(range(n), key=lambda i: xs[i])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and xs[o[j + 1]] == xs[o[i]]:
            j += 1
        for k in range(i, j + 1):
            r[o[k]] = ((i + j) / 2 + 0.5) / n
        i = j + 1
    return r


def resid(a, cs):
    """Least-squares residual of a on the columns cs (plus intercept)."""
    n = len(a)
    if not cs:
        m = sum(a) / n
        return [x - m for x in a]
    X = [[1.0] + [c[i] for c in cs] for i in range(n)]
    k = len(X[0])
    M = [[sum(X[r][i] * X[r][j] for r in range(n)) for j in range(k)] + [sum(X[r][i] * a[r] for r in range(n))]
         for i in range(k)]
    for i in range(k):
        p = max(range(i, k), key=lambda q: abs(M[q][i]))
        M[i], M[p] = M[p], M[i]
        if abs(M[i][i]) < 1e-12:
            return None
        for q in range(k):
            if q != i:
                f = M[q][i] / M[i][i]
                M[q] = [x - f * y for x, y in zip(M[q], M[i])]
    b = [M[i][k] / M[i][i] for i in range(k)]
    return [a[r] - sum(b[j] * X[r][j] for j in range(k)) for r in range(n)]


def fifth(rk, y):
    top = [b for a, b in zip(rk, y) if a > 0.8]
    bot = [b for a, b in zip(rk, y) if a <= 0.2]
    return sum(top) / len(top) - sum(bot) / len(bot) if top and bot else None


# ------------------------------------------------------------------ panel
def build_panel(H, Z, start, end, need_s1=True):
    """Per city-origin rows: dict with every quantity any check needs (None where missing)."""
    zips = defaultdict(list)
    for z, (c, _) in Z.items():
        zips[c].append(z)
    out = []
    for t in range(start, end + 1):
        for city in CITIES:
            raw = {}
            for z in zips[city]:
                v = lg(Z[z][1], t + 15, t + 3)
                if v is not None:
                    raw[z] = v
            if not raw:
                continue
            cm = median(list(raw.values()))
            rows = []
            for z in sorted(raw):
                p = Z[z][1]
                if t - 1 not in p or t - 13 not in p:
                    continue
                h = H.get(z)
                if not h:
                    continue
                x = s2(h, t)
                if x is None or (need_s1 and not s1ok(h, t)):
                    continue
                rows.append({
                    "z": z, "s2": x, "F": raw[z] - cm, "mom": 100 * (p[t - 1] / p[t - 13] - 1),
                    "P12": lg(p, t - 1, t - 13),
                    "PRE": (lg(p, mi(2021, 12), mi(2017, 12)) or 0) / 4 if lg(p, mi(2021, 12), mi(2017, 12)) is not None else None,
                    "FAR": lg(p, mi(2017, 12), mi(2011, 12)) / 6 if lg(p, mi(2017, 12), mi(2011, 12)) is not None else None,
                    "g3": lg(p, t - 1, t - 37), "g4": lg(p, t - 1, t - 49), "g5": lg(p, t - 1, t - 61),
                    "lvl": math.log(p[t - 1]) if p[t - 1] > 0 else None,
                    "flag": any(h.get(m, {}).get("flag", False) for m in (t - 1, t - 2, t - 3)),
                    "lvs": lvs(h, t),
                    "dom": h.get(t - 1, {}).get("dom"), "lp": h.get(t - 1, {}).get("lp"),
                    "zhvi": p[t - 1],
                })
            if len(rows) >= 10:
                out.append({"city": city, "t": t, "year": t // 12, "rows": rows})
    return out


# ------------------------------------------------------------------ evaluation
def origin_stat(rows, xk, yk="F", ctrl=(), xmap=None):
    """Per-origin tuple for pooling. xmap: optional {zip: x} replacing rows' x (permutation)."""
    use = []
    for r in rows:
        x = (xmap.get(r["z"]) if xmap is not None else r[xk]) if not callable(xk) else xk(r)
        if x is None or r[yk] is None or any(r[c] is None for c in ctrl):
            continue
        use.append((x, r[yk], [r[c] for c in ctrl]))
    if len(use) < 10:
        return None
    xr = ranks([u[0] for u in use])
    yr = ranks([u[1] for u in use])
    y = [u[1] for u in use]
    cr = [ranks([u[2][j] for u in use]) for j in range(len(ctrl))]
    rx, ry = resid(xr, cr), resid(yr, cr)
    if rx is None or ry is None:
        return None
    xc = [a - 0.5 for a in xr]
    yc = [b - 0.5 for b in yr]
    return (sum(a * a for a in xc), sum(b * b for b in yc), sum(a * b for a, b in zip(xc, yc)), fifth(xr, y),
            sum(a * a for a in rx), sum(b * b for b in ry), sum(a * b for a, b in zip(rx, ry)), fifth(ranks(rx), y),
            len(use))


def agg(sts):
    sts = [s for s in sts if s is not None]
    if not sts:
        return None
    a = [sum(s[i] for s in sts) for i in (0, 1, 2, 4, 5, 6)]
    g = [s[3] for s in sts if s[3] is not None]
    ag = [s[7] for s in sts if s[7] is not None]
    return {"rho": a[2] / math.sqrt(a[0] * a[1]) if a[0] > 0 and a[1] > 0 else None,
            "gap": sum(g) / len(g) if g else None,
            "partial": a[5] / math.sqrt(a[3] * a[4]) if a[3] > 0 and a[4] > 0 else None,
            "adj_gap": sum(ag) / len(ag) if ag else None, "origins": len(sts), "points": sum(s[8] for s in sts)}


def evaluate(org, xk="s2", yk="F", ctrl=(), by=True):
    st = [(o, origin_stat(o["rows"], xk, yk, ctrl)) for o in org]
    res = {"all": agg([s for _, s in st])}
    if by:
        for c in CITIES:
            res[c] = agg([s for o, s in st if o["city"] == c])
    return res, st


def conf(org):
    return [o for o in org if o["year"] in CONF]


def r3(v):
    if isinstance(v, float):
        return round(v, 3)
    if isinstance(v, dict):
        return {str(k): r3(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [r3(x) for x in v]
    return v


def q(sorted_xs, p):
    pos = p * (len(sorted_xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


def short(res):
    a = res["all"]
    return {k: a[k] for k in ("rho", "gap", "partial", "adj_gap", "points")} | {
        c: {k: res[c][k] for k in ("rho", "gap", "partial", "adj_gap")} for c in CITIES if c in res and res[c]}


# ------------------------------------------------------------------ main
def main(badir, zhvi, outdir):
    t0 = time.time()
    rng = random.Random(SEED)
    Z, tiers = load_zhvi(zhvi)
    H = load_hot(os.path.join(badir, "hot_3cities.csv"))
    R = {"seed": SEED, "tier_columns_in_zhvi_file": tiers}
    panel = build_panel(H, Z, FIRST, LAST)
    C = conf(panel)

    # 0. reproduction
    base, _ = evaluate(C, ctrl=("mom",))
    R["0_reproduction"] = short(base)
    say("0 reproduction (expect gap 3.774, adj_gap 2.738, rho 0.367, partial 0.275, points 10569):", r3(short(base)))
    s1base, _ = evaluate([o for o in panel if o["year"] < 2022], ctrl=("mom",))
    R["0_discovery"] = short(s1base)
    say("0 discovery S2:", r3(short(s1base)))

    # 1. fixed-trait: past vs future on identical ZIP-origins
    sub = [{**o, "rows": [r for r in o["rows"] if r["PRE"] is not None and r["FAR"] is not None]} for o in C]
    t1 = {}
    for yk in ("F", "P12", "PRE", "FAR"):
        t1[yk] = short(evaluate(sub, yk=yk)[0])
    # extra (not pre-registered): attention frozen at its earliest window (Aug-Oct 2017) vs future growth
    early = {z: s2(h, mi(2017, 11)) for z, h in H.items()}
    t1["frozen_2017_vs_F"] = short(evaluate(sub, xk=lambda r: early.get(r["z"]))[0])
    t1["frozen_2017_vs_F_given_mom"] = short(evaluate(sub, xk=lambda r: early.get(r["z"]), ctrl=("mom",))[0])
    # extra: attention vs past growth given the current S2's link to future, per year rho
    R["1_fixed_trait"] = t1
    for k, v in t1.items():
        say("1", k, r3({kk: v[kk] for kk in ("rho", "gap", "points")}), r3({c: v[c]["gap"] for c in CITIES}))

    # 2. beyond longer-run growth / level
    sub5 = [{**o, "rows": [r for r in o["rows"] if r["g5"] is not None and r["lvl"] is not None]} for o in C]
    t2 = {"base_on_5y_sample": short(evaluate(sub5, ctrl=("mom",))[0])}
    for name, ctrl in (("g3", ("g3",)), ("g5", ("g5",)), ("level", ("lvl",)), ("mom_level_g5", ("mom", "lvl", "g5")),
                       ("mom_level_g3_g4_g5", ("mom", "lvl", "g3", "g4", "g5"))):
        t2[name] = short(evaluate(sub5, ctrl=ctrl)[0])
    R["2_beyond"] = t2
    for k, v in t2.items():
        say("2", k, r3({kk: v[kk] for kk in ("partial", "adj_gap", "points")}), r3({c: v[c]["partial"] for c in CITIES}))

    # 3. within-ZIP
    allmean = {}
    for z, h in H.items():
        v = [d["d"] for d in h.values() if d["d"] is not None]
        allmean[z] = sum(v) / len(v) if v else None
    for o in panel:
        for r in o["rows"]:
            h = H[r["z"]]
            r["dev_all"] = r["s2"] - allmean[r["z"]]
            tr = [h[m]["d"] for m in range(o["t"] - 27, o["t"] - 3) if m in h and h[m]["d"] is not None]
            r["dev_trail"] = r["s2"] - sum(tr) / len(tr) if len(tr) >= 18 else None
            r["zmean"] = allmean[r["z"]]
    t3 = {"zip_mean_only": short(evaluate(C, xk="zmean", ctrl=("mom",))[0]),
          "dev_all": short(evaluate(C, xk="dev_all", ctrl=("mom",))[0]),
          "dev_trail": short(evaluate(C, xk="dev_trail", ctrl=("mom",))[0])}
    # shuffle p for dev_trail (within city x year, same mapping across the year's months)
    t3["dev_trail_p"] = city_year_shuffle(C, "dev_trail", NPERM // 2, rng)
    t3["dev_trail_ziphist_p"] = zip_perm(C, "dev_trail", ("mom",), NPERM // 2, rng, H=None)
    # two-way demeaning
    acc = defaultdict(list)
    for o in C:
        for r in o["rows"]:
            acc[r["z"]].append((r["s2"], r["F"], o, r))
    for z, lst in acc.items():
        mx = sum(a for a, *_ in lst) / len(lst)
        my = sum(b for _, b, *_ in lst) / len(lst)
        for a, b, o, r in lst:
            r["x2w"], r["y2w"] = a - mx, b - my
    tw = {}
    for c in CITIES + ("all",):
        pts = [(r["x2w"], r["y2w"]) for o in C if c in ("all", o["city"]) for r in o["rows"]]
        sxx = sum(a * a for a, _ in pts)
        syy = sum(b * b for _, b in pts)
        tw[c] = sum(a * b for a, b in pts) / math.sqrt(sxx * syy) if sxx and syy else None
    t3["two_way_pearson"] = tw
    t3["two_way_gap"] = short(evaluate(C, xk="x2w", yk="y2w")[0])
    R["3_within_zip"] = t3
    say("3", r3(t3))

    # 4. trait-respecting inference
    t4 = {"zip_history_perm_base": zip_perm(C, "s2", ("mom",), NPERM, rng, H=H),
          "zip_history_perm_ctrl_d": zip_perm(sub5, "s2", ("mom", "lvl", "g5"), NPERM, rng, H=H)}
    t4["year_block_boot"] = year_boot(C, ("mom",), NBOOT, rng)
    t4["zip_cluster_boot_gap"] = cluster_boot(C, NCLUST, rng)
    t4["original_city_year_shuffle_null_sd_gap"] = 0.339
    R["4_inference"] = t4
    say("4", r3(t4))

    # 5. year by year
    t5 = {}
    for y in range(2018, 2026):
        t5[y] = short(evaluate([o for o in panel if o["year"] == y], ctrl=("mom",))[0])
    t5["conf_ex2022"] = short(evaluate([o for o in C if o["year"] != 2022], ctrl=("mom",))[0])
    p2 = build_panel(H, Z, mi(2017, 11), LAST, need_s1=False)
    t5["s2_only"] = {y: short(evaluate([o for o in p2 if o["year"] == y], ctrl=("mom",))[0]) for y in range(2017, 2026)}
    t5["s2_only_2017_2021"] = short(evaluate([o for o in p2 if o["year"] <= 2021], ctrl=("mom",))[0])
    R["5_years"] = t5
    for k, v in t5.items():
        if k != "s2_only":
            say("5", k, r3({kk: v[kk] for kk in ("rho", "gap", "partial", "adj_gap", "points")}),
                r3({c: v[c]["gap"] for c in CITIES if c in v}))
    for k, v in t5["s2_only"].items():
        say("5 s2_only", k, r3({kk: v[kk] for kk in ("rho", "gap", "partial", "adj_gap", "points")}))

    # 6. structure
    t6 = {}
    for c in CITIES:
        top, bot = defaultdict(list), defaultdict(list)
        for o in C:
            if o["city"] != c:
                continue
            rk = ranks([r["s2"] for r in o["rows"]])
            for a, r in zip(rk, o["rows"]):
                tgt = top if a > 0.8 else bot if a <= 0.2 else None
                if tgt is None:
                    continue
                for k in ("zhvi", "lp", "dom", "mom", "g5", "F"):
                    if r[k] is not None:
                        tgt[k].append(r[k])
                tgt["flag"].append(1.0 if r["flag"] else 0.0)
        t6[c] = {k: {"top": median(top[k]) if k != "flag" else sum(top[k]) / len(top[k]),
                     "bottom": median(bot[k]) if k != "flag" else sum(bot[k]) / len(bot[k])} for k in top}
        # rank correlation of S2 with price level, pooled
    t6["rank_corr_s2_with"] = {k: short(evaluate(C, yk=k)[0])["rho"] for k in ("zhvi", "lp", "dom", "g5")}
    R["6_structure"] = t6
    say("6", r3(t6))

    # 7. robustness
    flagshare = {z: sum(1 for d in h.values() if d["flag"]) / len(h) for z, h in H.items() if h}
    present = defaultdict(int)
    for o in C:
        for r in o["rows"]:
            present[(o["city"], r["z"])] += 1
    norg = {c: sum(1 for o in C if o["city"] == c) for c in CITIES}
    t7 = {
        "a_drop_flag_rows": short(evaluate([{**o, "rows": [r for r in o["rows"] if not r["flag"]]} for o in C],
                                           ctrl=("mom",))[0]),
        "b_drop_zips_flag_gt25": short(evaluate([{**o, "rows": [r for r in o["rows"] if flagshare[r["z"]] <= 0.25]}
                                                 for o in C], ctrl=("mom",))[0]),
        "c_balanced": short(evaluate([{**o, "rows": [r for r in o["rows"] if present[(o["city"], r["z"])] >= 0.95 * norg[o["city"]]]}
                                      for o in C], ctrl=("mom",))[0]),
        "e_log_views_vs_us": short(evaluate(C, xk="lvs", ctrl=("mom",))[0]),
        "zips_flag_gt25": sum(1 for o in [None] for z in {r["z"] for oo in C for r in oo["rows"]} if flagshare[z] > 0.25),
    }
    # d: within price thirds
    thirds = {}
    for k, lo, hi in (("low", 0, 1 / 3), ("mid", 1 / 3, 2 / 3), ("high", 2 / 3, 1.01)):
        gs, g5s = [], []
        for o in C:
            rk = ranks([r["zhvi"] for r in o["rows"]])
            rows = [r for a, r in zip(rk, o["rows"]) if (lo < a <= hi) or (lo == 0 and a <= hi)]
            if len(rows) < 6:
                continue
            xr = ranks([r["s2"] for r in rows])
            top = [r["F"] for a, r in zip(xr, rows) if a > 2 / 3]
            bot = [r["F"] for a, r in zip(xr, rows) if a <= 1 / 3]
            if top and bot:
                gs.append(sum(top) / len(top) - sum(bot) / len(bot))
            if len(rows) >= 10:
                g = fifth(xr, [r["F"] for r in rows])
                if g is not None:
                    g5s.append(g)
        thirds[k] = {"third_gap": sum(gs) / len(gs), "fifth_gap": sum(g5s) / len(g5s) if g5s else None,
                     "origins": len(gs)}
    t7["d_price_thirds"] = thirds
    t7["zips_flag_gt25"] = len({r["z"] for o in C for r in o["rows"] if flagshare[r["z"]] > 0.25})
    R["7_robust"] = t7
    say("7", r3(t7))
    R["seconds"] = time.time() - t0
    with open(os.path.join(outdir, "audit.json"), "w", encoding="utf-8") as f:
        json.dump(r3(R), f, indent=1)
    with open(os.path.join(outdir, "audit.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(LOG) + "\n")


def stat_from(org, xmap_by_origin, ctrl):
    sts = [origin_stat(o["rows"], "s2", "F", ctrl, xmap=m) for o, m in zip(org, xmap_by_origin)]
    return agg(sts)


def zip_perm(org, xk, ctrl, runs, rng, H=None):
    """Permute whole ZIP histories within city: ZIP z takes donor pi(z)'s value of xk at each origin."""
    vals = defaultdict(dict)        # (city) -> {(z, t): x}
    univ = defaultdict(set)
    for o in org:
        for r in o["rows"]:
            vals[o["city"]][(r["z"], o["t"])] = r[xk]
            univ[o["city"]].add(r["z"])
    obs = agg([origin_stat(o["rows"], xk, "F", ctrl) for o in org])
    null = defaultdict(list)
    for _ in range(runs):
        pi = {}
        for c, zs in univ.items():
            zs = sorted(zs)
            sh = zs[:]
            rng.shuffle(sh)
            pi[c] = dict(zip(zs, sh))
        maps = []
        for o in org:
            v, p = vals[o["city"]], pi[o["city"]]
            maps.append({r["z"]: v.get((p[r["z"]], o["t"])) for r in o["rows"]})
        a = stat_from(org, maps, ctrl)
        for k in ("rho", "gap", "partial", "adj_gap"):
            if a and a[k] is not None:
                null[k].append(a[k])
    out = {}
    for k, v in null.items():
        m = sum(v) / len(v)
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))
        out[k] = {"obs": obs[k], "p": (sum(1 for x in v if x >= obs[k]) + 1) / (len(v) + 1), "null_mean": m,
                  "null_sd": sd, "null_95th": q(sorted(v), 0.95)}
    return out


def city_year_shuffle(org, xk, runs, rng):
    obs = agg([origin_stat(o["rows"], xk, "F", ("mom",)) for o in org])
    null = defaultdict(list)
    for _ in range(runs):
        keys = {}
        maps = []
        for o in org:
            kk = keys.setdefault((o["city"], o["year"]), {})
            rows = [r for r in o["rows"] if r[xk] is not None]
            for r in rows:
                kk.setdefault(r["z"], rng.random())
            zs = [r["z"] for r in rows]
            by = sorted(range(len(zs)), key=lambda i: kk[zs[i]])
            maps.append({zs[i]: rows[by[i]][xk] for i in range(len(zs))})
        a = stat_from(org, maps, ("mom",))
        for k in ("rho", "gap", "partial", "adj_gap"):
            null[k].append(a[k])
    return {k: {"obs": obs[k], "p": (sum(1 for x in v if x >= obs[k]) + 1) / (len(v) + 1)} for k, v in null.items()}


def year_boot(org, ctrl, runs, rng):
    st = [(o, origin_stat(o["rows"], "s2", "F", ctrl)) for o in org]
    by = defaultdict(list)
    for o, s in st:
        by[o["year"]].append(s)
    ys = sorted(by)
    d = defaultdict(list)
    for _ in range(runs):
        pick = []
        for _ in ys:
            pick += by[ys[rng.randrange(len(ys))]]
        a = agg(pick)
        for k in ("gap", "adj_gap", "rho", "partial"):
            d[k].append(a[k])
    return {k: (q(sorted(v), 0.025), q(sorted(v), 0.975)) for k, v in d.items()}


def cluster_boot(org, runs, rng):
    univ = defaultdict(set)
    for o in org:
        for r in o["rows"]:
            univ[o["city"]].add(r["z"])
    univ = {c: sorted(v) for c, v in univ.items()}
    gaps, rhos = [], []
    for _ in range(runs):
        cnt = {}
        for c, zs in univ.items():
            for _ in zs:
                z = zs[rng.randrange(len(zs))]
                cnt[z] = cnt.get(z, 0) + 1
        sts = []
        for o in org:
            rows = [r for r in o["rows"] for _ in range(cnt.get(r["z"], 0))]
            sts.append(origin_stat(rows, "s2", "F", ()) if len(rows) >= 10 else None)
        a = agg(sts)
        gaps.append(a["gap"])
        rhos.append(a["rho"])
    return {"gap": (q(sorted(gaps), 0.025), q(sorted(gaps), 0.975)), "rho": (q(sorted(rhos), 0.025), q(sorted(rhos), 0.975))}


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
