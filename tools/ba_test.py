#!/usr/bin/env python3
"""Buyer-attention study, step 3: the pre-registered test (analysis only; changes nothing in the engine or site).

Pre-registration: /home/node/.devstate/realist-training/analysis/buyer-attention/preregistration.md

  python3 -I tools/ba_test.py <out_dir> <zhvi_zip_3cities.csv.gz>

Reads <out_dir>/hot_3cities.csv (from ba_extract.py), writes <out_dir>/results.json and <out_dir>/summary.txt.
"""
import csv
import json
import math
import os
import random
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from combined_signals import load_zillow, pct_ranks, median, holm, quantile  # noqa: E402

SEED = 20261201
CITIES = ("philadelphia", "nyc", "chicago")
SHUFFLES, BOOT, SENS_SHUFFLES = 2000, 2000, 500
MIN_POINTS = 10
FIRST, LAST = 2018 * 12 + 10, 2025 * 12 + 6          # origins 2018-11 .. 2025-07 (month index y*12 + m-1)
DISC_YEARS, CONF_YEARS = (2018, 2019, 2020, 2021), (2022, 2023, 2024, 2025)
GAP_BAR, ADJ_GAP_BAR, ALPHA = 2.0, 1.0, 0.05
Z_POWER = 1.959964 + 0.841621


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def mname(i):
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def load_hot(path):
    H = defaultdict(dict)   # zip -> {month index: (vs_us, demand, flag)}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            m = r["month_date_yyyymm"]
            H[r["postal_code"]][int(m[:4]) * 12 + int(m[4:6]) - 1] = (
                num(r["page_view_count_per_property_vs_us"]), num(r["demand_score"]), r["quality_flag"] == "1")
    return H


def s1(h, t):
    vals = []
    for m in (t - 1, t - 2, t - 3):
        a, b = h.get(m), h.get(m - 12)
        if not a or not b or not a[0] or not b[0] or a[0] <= 0 or b[0] <= 0:
            return None
        vals.append(math.log(a[0] / b[0]))
    return sum(vals) / 3


def s2(h, t):
    vals = [h[m][1] for m in (t - 1, t - 2, t - 3) if m in h and h[m][1] is not None]
    return sum(vals) / 3 if len(vals) == 3 else None


def flagged(h, t):
    return any(h.get(m, (None, None, False))[2] for m in (t - 1, t - 2, t - 3))


def resid(a, c):
    n = len(a)
    ma, mc = sum(a) / n, sum(c) / n
    var = sum((q - mc) ** 2 for q in c)
    b = sum((p - ma) * (q - mc) for p, q in zip(a, c)) / var if var else 0.0
    return [p - ma - b * (q - mc) for p, q in zip(a, c)]


def build(H, Z, sig, start, end, g=3, h=12, drop_flag=False):
    """Origins: list of dicts with ranks and outcomes for one signal ('S1', 'S2', or 'MOM')."""
    out = []
    zips = defaultdict(list)
    for z, (c, s) in Z.items():
        zips[c].append(z)
    for t in range(start, end + 1):
        for city in CITIES:
            raw = {}
            for z in zips[city]:
                p = Z[z][1]
                if t + g in p and t + g + h in p and p[t + g] > 0:
                    raw[z] = 100 * math.log(p[t + g + h] / p[t + g])
            if not raw:
                continue
            cm = median(list(raw.values()))
            rows = []
            for z in sorted(raw):
                p = Z[z][1]
                if t - 1 not in p or t - 13 not in p or p[t - 13] <= 0:
                    continue
                mom = 100 * (p[t - 1] / p[t - 13] - 1)
                hz = H.get(z)
                if not hz:
                    continue
                if drop_flag and flagged(hz, t):
                    continue
                x = s1(hz, t) if sig == "S1" else s2(hz, t) if sig == "S2" else mom
                if x is None or (sig != "MOM" and (s1(hz, t) is None or s2(hz, t) is None)):
                    continue          # both signals need to exist so S1, S2 and momentum share ZIP-origins
                rows.append((z, x, mom, raw[z] - cm))
            if len(rows) < MIN_POINTS:
                continue
            zs = [r[0] for r in rows]
            xr, cr, yr = pct_ranks([r[1] for r in rows]), pct_ranks([r[2] for r in rows]), pct_ranks([r[3] for r in rows])
            y = [r[3] for r in rows]
            rx, ry = resid(xr, cr), resid(yr, cr)
            out.append({"city": city, "year": t // 12, "t": t, "zips": zs, "xr": xr, "cr": cr, "yr": yr, "y": y,
                        "rx": rx, "ry": ry, "rxr": pct_ranks(rx), "craw": [r[2] for r in rows]})
    return out


# ---------------------------------------------------------------- per-origin sufficient statistics
def fifth_gap(rank, y):
    top = [b for a, b in zip(rank, y) if a > 0.8]
    bot = [b for a, b in zip(rank, y) if a <= 0.2]
    return sum(top) / len(top) - sum(bot) / len(bot) if top and bot else None


def ostats(o, sign, perm=None):
    """(n, sx, sy, sxx, syy, sxy, gap, pa, pb, pab, adjgap). perm: index list applied to the signal side."""
    xr, rx, rxr = o["xr"], o["rx"], o["rxr"]
    if perm is not None:
        xr = [xr[i] for i in perm]
        rx = [rx[i] for i in perm]
        rxr = [rxr[i] for i in perm]
    if sign < 0:
        xr = [1 - a for a in xr]
        rx = [-a for a in rx]
        rxr = [1 - a for a in rxr]
    yr, y, ry, cr = o["yr"], o["y"], o["ry"], o["cr"]
    n = len(xr)
    if perm is not None:      # re-orthogonalise the permuted residual to momentum
        rx = resid(rx, cr)
    st = (n, sum(xr), sum(yr), sum(a * a for a in xr), sum(b * b for b in yr), sum(a * b for a, b in zip(xr, yr)),
          fifth_gap(xr, y), sum(a * a for a in rx), sum(b * b for b in ry), sum(a * b for a, b in zip(rx, ry)),
          fifth_gap(rxr, y))
    return st


def agg(stats):
    if not stats:
        return {"rho": None, "gap": None, "partial": None, "adj_gap": None, "origins": 0, "points": 0}
    n = sum(s[0] for s in stats)
    sx, sy = sum(s[1] for s in stats), sum(s[2] for s in stats)
    sxx, syy, sxy = sum(s[3] for s in stats), sum(s[4] for s in stats), sum(s[5] for s in stats)
    vx, vy = sxx - sx * sx / n, syy - sy * sy / n
    rho = (sxy - sx * sy / n) / math.sqrt(vx * vy) if vx > 0 and vy > 0 else None
    pa, pb, pab = sum(s[7] for s in stats), sum(s[8] for s in stats), sum(s[9] for s in stats)
    part = pab / math.sqrt(pa * pb) if pa > 0 and pb > 0 else None
    g = [s[6] for s in stats if s[6] is not None]
    ag = [s[10] for s in stats if s[10] is not None]
    return {"rho": rho, "gap": sum(g) / len(g) if g else None, "partial": part,
            "adj_gap": sum(ag) / len(ag) if ag else None, "origins": len(stats), "points": n}


def summary(origins, sign, perms=None):
    st = [ostats(o, sign, perms[k] if perms else None) for k, o in enumerate(origins)]
    res = {"all": agg(st)}
    for c in CITIES:
        res[c] = agg([s for s, o in zip(st, origins) if o["city"] == c])
    return res, st


def make_perms(origins, rng):
    """One shuffle: per city x year a random key per ZIP; at each origin the present ZIPs are matched (sorted by code)
    to the present ZIPs sorted by key, so a year's months share one mapping wherever the ZIP set is unchanged."""
    keys = {}
    perms = []
    for o in origins:
        kk = keys.setdefault((o["city"], o["year"]), {})
        zs = o["zips"]
        for z in zs:
            if z not in kk:
                kk[z] = rng.random()
        by_key = sorted(range(len(zs)), key=lambda i: kk[zs[i]])
        perms.append(by_key)      # position i takes the signal of ZIP by_key[i]
    return perms


def shuffle_test(origins, sign, runs, rng):
    obs, _ = summary(origins, sign)
    null = {"rho": [], "gap": [], "partial": [], "adj_gap": []}
    city_null = {c: {"rho": [], "partial": []} for c in CITIES}
    for _ in range(runs):
        r, _ = summary(origins, sign, make_perms(origins, rng))
        for k in null:
            null[k].append(r["all"][k])
        for c in CITIES:
            city_null[c]["rho"].append(r[c]["rho"])
            city_null[c]["partial"].append(r[c]["partial"])
    out = {}
    for k, v in null.items():
        v = [a for a in v if a is not None]
        o = obs["all"][k]
        if len(v) < 2:
            out[k] = None
            continue
        m = sum(v) / len(v)
        sd = math.sqrt(sum((a - m) ** 2 for a in v) / (len(v) - 1))
        out[k] = {"p": (sum(1 for a in v if a >= o) + 1) / (len(v) + 1) if o is not None else None,
                  "null_mean": m, "null_sd": sd, "mde80": Z_POWER * sd}
    out["city"] = {c: {k: ((sum(1 for a in v if a is not None and a >= obs[c][k]) + 1) / (len(v) + 1)
                           if obs[c][k] is not None else None) for k, v in d.items()} for c, d in city_null.items()}
    return obs, out


def bootstrap(origins, st, runs, rng):
    years = sorted({o["year"] for o in origins})
    by_year = defaultdict(list)
    for s, o in zip(st, origins):
        by_year[o["year"]].append(s)
    draws = {"rho": [], "gap": [], "partial": [], "adj_gap": []}
    for _ in range(runs):
        pick = []
        for _ in years:
            pick += by_year[years[rng.randrange(len(years))]]
        a = agg(pick)
        for k in draws:
            if a[k] is not None:
                draws[k].append(a[k])
    return {k: (quantile(sorted(v), 0.025), quantile(sorted(v), 0.975)) for k, v in draws.items()}


def per_year(origins, st):
    out = {}
    for y in sorted({o["year"] for o in origins}):
        row = {"all": agg([s for s, o in zip(st, origins) if o["year"] == y])}
        for c in CITIES:
            row[c] = agg([s for s, o in zip(st, origins) if o["year"] == y and o["city"] == c])
        out[y] = row
    return out


def tercile_gap(origins, sign):
    """Descriptive: top third minus bottom third of the signal inside each momentum third, averaged."""
    gs = []
    for o in origins:
        n = len(o["zips"])
        for lo, hi in ((0, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1.01)):
            idx = [i for i in range(n) if lo < o["cr"][i] <= hi or (lo == 0 and o["cr"][i] <= hi)]
            if len(idx) < 6:
                continue
            xs = pct_ranks([sign * o["xr"][i] for i in idx])
            top = [o["y"][i] for i, a in zip(idx, xs) if a > 2 / 3]
            bot = [o["y"][i] for i, a in zip(idx, xs) if a <= 1 / 3]
            if top and bot:
                gs.append(sum(top) / len(top) - sum(bot) / len(bot))
    return sum(gs) / len(gs) if gs else None


def r3(v):
    return None if v is None else round(v, 3)


def clean(d):
    if isinstance(d, dict):
        return {str(k): clean(v) for k, v in d.items()}
    if isinstance(d, (list, tuple)):
        return [clean(v) for v in d]
    return r3(d) if isinstance(d, float) else d


def split(origins, years):
    return [o for o in origins if o["year"] in years]


def main(outdir, zhvi_path):
    rng = random.Random(SEED)
    H = load_hot(os.path.join(outdir, "hot_3cities.csv"))
    Z = load_zillow(zhvi_path)
    R = {"seed": SEED, "origins": f"{mname(FIRST)}..{mname(LAST)}"}
    data = {s: build(H, Z, s, FIRST, LAST) for s in ("S1", "S2", "MOM")}
    R["coverage"] = {s: {f"{c}_{per}": [len(o["zips"]) for o in split(d, yrs) if o["city"] == c][:1] +
                         [sum(len(o["zips"]) for o in split(d, yrs) if o["city"] == c)]
                         for c in CITIES for per, yrs in (("disc", DISC_YEARS), ("conf", CONF_YEARS))}
                     for s, d in data.items()}
    # ---- discovery: direction
    signs, disc = {}, {}
    for s in ("S1", "S2", "MOM"):
        res, st = summary(split(data[s], DISC_YEARS), 1)
        sg = 1 if (res["all"]["rho"] or 0) >= 0 else -1
        cities_pos = sum(1 for c in CITIES if res[c]["rho"] is not None and sg * res[c]["rho"] > 0)
        signs[s] = sg
        disc[s] = {"sign": sg, "established": cities_pos >= 2, "cities_positive": cities_pos, "summary": res,
                   "per_year": per_year(split(data[s], DISC_YEARS), st)}
        print(f"discovery {s}: sign {sg:+d}, rho {r3(res['all']['rho'])}, gap {r3(res['all']['gap'])}, "
              f"partial {r3(res['all']['partial'])}, cities positive {cities_pos}", flush=True)
    R["discovery"] = disc
    # ---- confirmation
    conf, ps_rho, ps_part = {}, [], []
    for s in ("S1", "S2", "MOM"):
        org = split(data[s], CONF_YEARS)
        obs, sh = shuffle_test(org, signs[s], SHUFFLES, rng)
        _, st = summary(org, signs[s])
        conf[s] = {"summary": obs, "shuffle": sh, "boot": bootstrap(org, st, BOOT, rng), "per_year": per_year(org, st),
                   "tercile_gap": tercile_gap(org, signs[s])}
        if s != "MOM":
            ps_rho.append(sh["rho"]["p"])
            ps_part.append(sh["partial"]["p"])
        print(f"confirmation {s}: {json.dumps(clean(obs['all']))} p_rho {r3(sh['rho']['p'])} p_partial "
              f"{r3((sh['partial'] or {}).get('p'))}", flush=True)
    for s, a, b in zip(("S1", "S2"), holm(ps_rho), holm(ps_part)):
        c = conf[s]
        c["p_rho_holm"], c["p_partial_holm"] = a, b
        sm = c["summary"]
        crit = {
            "1_direction_established": disc[s]["established"],
            "2_gap_ge_2": sm["all"]["gap"] is not None and sm["all"]["gap"] >= GAP_BAR,
            "3_rho_pos_2_cities": sum(1 for x in CITIES if sm[x]["rho"] is not None and sm[x]["rho"] > 0) >= 2,
            "4_shuffle_p_holm": a <= ALPHA,
            "5_beyond_momentum": bool(sm["all"]["partial"] is not None and sm["all"]["partial"] > 0 and b <= ALPHA
                                      and sm["all"]["adj_gap"] is not None and sm["all"]["adj_gap"] >= ADJ_GAP_BAR
                                      and sum(1 for x in CITIES if sm[x]["partial"] is not None and sm[x]["partial"] > 0) >= 2),
        }
        c["criteria"] = crit
        c["verdict"] = "PASS" if all(crit.values()) else (
            "restates momentum" if all(v for k, v in crit.items() if not k.startswith("5")) else "fail")
    R["confirmation"] = conf
    # ---- sensitivity (stated secondary checks)
    sens = {}
    variants = {"drop_flagged": {"drop_flag": True}, "gap0": {"g": 0}, "outcome6": {"h": 6}}
    for name, kw in variants.items():
        sens[name] = {}
        for s in ("S1", "S2", "MOM"):
            org = build(H, Z, s, FIRST, LAST - (0 if kw.get("h", 12) == 12 and kw.get("g", 3) == 3 else
                                                  (-3 if kw.get("g") == 0 else -6)), **kw)
            org = split(org, CONF_YEARS)
            obs, sh = shuffle_test(org, signs[s], SENS_SHUFFLES, rng)
            sens[name][s] = {"summary": obs, "p_rho": sh["rho"]["p"], "p_partial": (sh["partial"] or {}).get("p"),
                             "origins": len(org)}
            print(f"sens {name} {s}: {json.dumps(clean(obs['all']))} p_rho {r3(sh['rho']['p'])} "
                  f"p_partial {r3((sh['partial'] or {}).get('p'))}", flush=True)
    R["sensitivity"] = sens
    with open(os.path.join(outdir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(clean(R), f, indent=1)
    write_summary(clean(R), outdir)


def write_summary(R, outdir):
    L = []
    p = L.append
    p(f"Buyer attention — results (seed {R['seed']}), origins {R['origins']}")
    p("Coverage [first-origin ZIPs, total ZIP-origins]: " + json.dumps(R["coverage"]))
    p("")
    for s, d in R["discovery"].items():
        a = d["summary"]
        p(f"DISCOVERY {s}: sign {d['sign']}, established {d['established']} ({d['cities_positive']} cities positive)")
        p("   all " + json.dumps(a["all"]))
        for c in CITIES:
            p(f"   {c} " + json.dumps(a[c]))
        p("   per year " + json.dumps({y: {k: v["all"][k] for k in ("rho", "gap", "partial")} for y, v in d["per_year"].items()}))
    p("")
    for s, d in R["confirmation"].items():
        a = d["summary"]
        p(f"CONFIRMATION {s}: verdict {d.get('verdict', '(baseline)')} criteria {d.get('criteria')}")
        p(f"   all {json.dumps(a['all'])}")
        p(f"   shuffle: {json.dumps({k: v for k, v in d['shuffle'].items() if k != 'city'})}")
        p(f"   Holm: rho {d.get('p_rho_holm')} partial {d.get('p_partial_holm')}")
        p(f"   bootstrap 95% (years, cities jointly): {json.dumps(d['boot'])}")
        p(f"   gap within momentum thirds (descriptive): {d['tercile_gap']}")
        for c in CITIES:
            p(f"   {c} {json.dumps(a[c])} shuffle p {json.dumps(d['shuffle']['city'][c])}")
        for y, v in d["per_year"].items():
            p(f"   {y}: all {json.dumps({k: v['all'][k] for k in ('rho', 'gap', 'partial', 'adj_gap')})}; by city rho "
              + json.dumps({c: v[c]["rho"] for c in CITIES}) + " partial " + json.dumps({c: v[c]["partial"] for c in CITIES}))
    p("")
    for n, d in R["sensitivity"].items():
        for s, v in d.items():
            p(f"SENS {n} {s}: {json.dumps(v['summary']['all'])} p_rho {v['p_rho']} p_partial {v['p_partial']}; "
              f"cities rho {json.dumps({c: v['summary'][c]['rho'] for c in CITIES})} partial "
              f"{json.dumps({c: v['summary'][c]['partial'] for c in CITIES})}")
    with open(os.path.join(outdir, "summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
