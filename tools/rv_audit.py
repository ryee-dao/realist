"""Independent audit of the rent/value ZIP signal. Stdlib only.

Run: python3 -B tools/rv_audit.py   (writes results.json to the audit folder)
See /home/node/.devstate/realist-training/analysis/rent-value-audit/preregistration.md
"""
import csv
import gzip
import json
import math
import random
import sys
from itertools import combinations
from pathlib import Path
from statistics import fmean, stdev

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.stats import solve  # noqa: E402

ROOT = Path("/home/node/.devstate/realist-training/analysis")
RAW = ROOT / "combined-signals/raw"
OUT = ROOT / "rent-value-audit"
CITIES = (("PA", "Philadelphia"), ("NY", "New York"), ("IL", "Chicago"))
NAMES = [c for _, c in CITIES]
YEARS = list(range(2015, 2026))
EARLY = [2016, 2017, 2018, 2019]
LATE = [2021, 2022, 2023, 2024, 2025]
SEED = 20261201


def load(metric):
    with gzip.open(RAW / f"{metric}_zip_3cities.csv.gz", "rt", newline="") as fh:
        rd = csv.DictReader(fh)
        cols = [k for k in rd.fieldnames if k[:2] == "20"]
        out = {}
        for row in rd:
            if (row["State"], row["City"]) in CITIES:
                key = row["City"], row["RegionName"].zfill(5)
                out[key] = {k[:7]: float(row[k]) for k in cols if row[k]}
        return out


PRICES, RENTS = load("zhvi"), load("zori")


def cell(city, year, panel=None):
    """Records for one city/start year, same eligibility as the earlier reviewer."""
    m = f"{year}-03"
    recs = []
    for key, s in PRICES.items():
        if key[0] != city or (panel is not None and key not in panel):
            continue
        rent = RENTS.get(key, {}).get(m, 0)
        past, now, start, end = (s.get(d, 0) for d in (f"{year-1}-03", m, f"{year}-06", f"{year+1}-06"))
        if min(rent, past, now, start, end) > 0:
            recs.append(dict(zip=key[1], mom=now / past, rv=12 * rent / now,
                             lp=math.log(now), g=100 * (end / start - 1)))
    return recs


# ---------- statistics on one cell ----------

def fifth_gap(recs, signal):
    """Top minus bottom fifth (floor n/5, ties by zip) of outcome sorted by signal."""
    o = sorted(recs, key=lambda r: (signal(r), r["zip"]))
    n = len(o) // 5
    if n < 1:
        return None
    return fmean(r["g"] for r in o[-n:]) - fmean(r["g"] for r in o[:n])


def grouped_gap(recs, group_key, signal, k=3):
    if len(recs) < 5 * k:
        return None
    o = sorted(recs, key=lambda r: (group_key(r), r["zip"]))
    buckets = [[] for _ in range(k)]
    for i, r in enumerate(o):
        buckets[k * i // len(o)].append(r)
    gaps = [fifth_gap(b, signal) for b in buckets]
    return None if None in gaps else fmean(gaps)


def ranks(xs):
    o = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(o):
        j = i
        while j + 1 < len(o) and xs[o[j + 1]] == xs[o[i]]:
            j += 1
        for t in range(i, j + 1):
            r[o[t]] = (i + j) / 2
        i = j + 1
    return r


def corr(a, b):
    ma, mb = fmean(a), fmean(b)
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((x - mb) ** 2 for x in b))
    if sa == 0 or sb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb)


def residual(y, xs):
    """OLS residuals of y on intercept + columns xs."""
    cols = [[1.0] * len(y)] + xs
    a = [[sum(ci[t] * cj[t] for t in range(len(y))) for cj in cols] for ci in cols]
    b = [sum(ci[t] * y[t] for t in range(len(y))) for ci in cols]
    beta = solve(a, b)
    return [y[t] - sum(beta[j] * cols[j][t] for j in range(len(cols))) for t in range(len(y))]


def prho(recs, controls):
    """Spearman (partial, on ranks) of rent/value with outcome."""
    if len(recs) < 10:
        return None
    rv = ranks([r["rv"] for r in recs])
    g = ranks([r["g"] for r in recs])
    if controls:
        cs = [ranks([r[c] for r in recs]) for c in controls]
        rv, g = residual(rv, cs), residual(g, cs)
    return corr(rv, g)


def resid_gap(recs, controls):
    """Fifth gap of raw growth, sorted by rent/value with controls (log price, log momentum) removed."""
    if len(recs) < 10:
        return None
    rv = residual([math.log(r["rv"]) for r in recs],
                  [[(math.log(r[c]) if c == "mom" else r[c]) for r in recs] for c in controls])
    tagged = [dict(r, res=x) for r, x in zip(recs, rv)]
    return fifth_gap(tagged, lambda r: r["res"])


STATS = {
    "gap_mom": lambda c: grouped_gap(c, lambda r: r["mom"], lambda r: r["rv"]),          # earlier design
    "gap_nogroup": lambda c: fifth_gap(c, lambda r: r["rv"]) if len(c) >= 5 else None,
    "cheap_gap_mom": lambda c: grouped_gap(c, lambda r: r["mom"], lambda r: -r["lp"]),  # price level only
    "cheap_gap_nogroup": lambda c: fifth_gap(c, lambda r: -r["lp"]) if len(c) >= 5 else None,
    "gap_in_price_terciles": lambda c: grouped_gap(c, lambda r: r["lp"], lambda r: r["rv"]),
    "gap_resid_price_mom": lambda c: resid_gap(c, ["lp", "mom"]),
    "rho": lambda c: prho(c, []),
    "prho_mom": lambda c: prho(c, ["mom"]),
    "prho_price": lambda c: prho(c, ["lp"]),
    "prho_price_mom": lambda c: prho(c, ["lp", "mom"]),
    "rho_cheap": lambda c: (lambda v: None if v is None else -v)(
        corr(ranks([r["lp"] for r in c]), ranks([r["g"] for r in c])) if len(c) >= 10 else None),
}


def table(cells, stat, partial=False):
    """{year: {city: value}} and annual means (cities equal; only years with all 3 cities,
    or, with partial=True, whichever cities are computable)."""
    per = {y: {c: STATS[stat](cells[y][c]) for c in NAMES} for y in cells}
    if partial:
        annual = {y: fmean(x for x in v.values() if x is not None) for y, v in per.items()
                  if any(x is not None for x in v.values())}
    else:
        annual = {y: fmean(v.values()) for y, v in per.items() if None not in v.values()}
    return per, annual


def period_mean(annual, years):
    vals = [annual[y] for y in years if y in annual]
    return fmean(vals) if len(vals) == len(years) else None


def boot(annual, years, draws=2000, seed=SEED):
    """Block bootstrap over years (all cities resampled together via the annual mean)."""
    vals = [annual[y] for y in years if y in annual]
    if not vals:
        return None
    rng = random.Random(seed)
    ms = sorted(fmean(rng.choices(vals, k=len(vals))) for _ in range(draws))
    return [ms[int(.025 * draws)], ms[int(.975 * draws) - 1]]


T975 = {2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228}
T80 = {2: 1.061, 3: 0.978, 4: 0.941, 5: 0.920, 6: 0.906, 7: 0.896, 8: 0.889, 9: 0.883, 10: 0.879}


def build(panel=None):
    return {y: {c: cell(c, y, panel) for c in NAMES} for y in YEARS}


def main():
    res = {}
    cells = build()
    res["coverage"] = {y: {c: len(cells[y][c]) for c in NAMES} for y in YEARS}

    # 1. reproduction with the earlier reviewer's own functions
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import codex_rent_value as cx
    allp = cx.load("zhvi", {k for s in PRICES.values() for k in s})
    allr = cx.load("zori", {k for s in RENTS.values() for k in s})
    rep = {}
    for y in EARLY + LATE:
        gaps = [cx.spread(cx.groups_for(c, y, allp, allr)) for c in NAMES]
        rep[y] = fmean(gaps)
    res["reproduce_theirs"] = dict(early=fmean(rep[y] for y in EARLY), late=fmean(rep[y] for y in LATE))

    # 2/4/5/6. every statistic, every year
    res["stats"] = {}
    for s in STATS:
        per, annual = table(cells, s)
        allyrs = [y for y in YEARS if y in annual]
        entry = dict(per_cell=per, annual=annual,
                     early=period_mean(annual, EARLY), late=period_mean(annual, LATE),
                     early_ci=boot(annual, EARLY), late_ci=boot(annual, LATE),
                     pooled_years=allyrs, pooled=fmean(annual[y] for y in allyrs),
                     pooled_ci=boot(annual, allyrs),
                     years_positive=f"{sum(annual[y] > 0 for y in allyrs)}/{len(allyrs)}",
                     cells_positive=f"{sum(v > 0 for y in per for v in per[y].values() if v is not None)}/"
                                    f"{sum(v is not None for y in per for v in per[y].values())}",
                     city_means={c: {"early": fmean(per[y][c] for y in EARLY),
                                     "late": fmean(per[y][c] for y in LATE),
                                     "all": fmean(per[y][c] for y in YEARS if per[y][c] is not None)}
                                 for c in NAMES})
        res["stats"][s] = entry

    # 3. leave-one-out on early, earlier design
    g = res["stats"]["gap_mom"]
    per = g["per_cell"]
    loo = {"drop_city": {c: fmean(fmean(per[y][k] for k in NAMES if k != c) for y in EARLY) for c in NAMES},
           "drop_year": {y: fmean(g["annual"][x] for x in EARLY if x != y) for y in EARLY}}
    keys = sorted({(c, r["zip"]) for y in EARLY for c in NAMES for r in cells[y][c]})

    def early_without(drop):
        vals = []
        for y in EARLY:
            gs = [STATS["gap_mom"]([r for r in cells[y][c] if (c, r["zip"]) not in drop]) for c in NAMES]
            gs = [v for v in gs if v is not None]  # a cell falling below 15 ZIPs drops out
            vals.append(fmean(gs))
        return fmean(vals)

    infl = sorted(((early_without({k}), k) for k in keys))
    loo["single_zip_min"] = [infl[0][0], infl[0][1]]
    loo["single_zip_max"] = [infl[-1][0], infl[-1][1]]
    drop = set()
    greedy = []
    for step in range(10):  # greedy: remove the ZIP whose removal lowers the gap most
        best = min(((early_without(drop | {k}), k) for k in keys if k not in drop))
        drop.add(best[1])
        greedy.append([step + 1, best[0], list(best[1])])
    loo["greedy_drop"] = greedy
    res["leave_one_out"] = loo

    # 6. reverse split
    res["reverse_split"] = dict(discovery_2021_25=g["late"], selected=g["late"] > 0,
                                confirmation_2016_19=g["early"])

    # 7. placebo: shuffle outcomes within city-year
    rng = random.Random(SEED)
    plac = {}
    for s in ("gap_mom", "prho_price_mom", "gap_resid_price_mom"):
        obs = res["stats"][s]
        nulls = {"early": [], "late": [], "all": []}
        for _ in range(999):
            ann = {}
            for y in YEARS:
                vals = []
                for c in NAMES:
                    recs = cells[y][c]
                    gs = [r["g"] for r in recs]
                    rng.shuffle(gs)
                    vals.append(STATS[s]([dict(r, g=v) for r, v in zip(recs, gs)]))
                if None not in vals:
                    ann[y] = fmean(vals)
            nulls["early"].append(fmean(ann[y] for y in EARLY))
            nulls["late"].append(fmean(ann[y] for y in LATE))
            nulls["all"].append(fmean(ann[y] for y in obs["pooled_years"]))
        ref = {"early": obs["early"], "late": obs["late"], "all": obs["pooled"]}
        plac[s] = {k: dict(observed=ref[k], null_sd=stdev(v),
                           p_upper=(1 + sum(x >= ref[k] for x in v)) / 1000,
                           p_lower=(1 + sum(x <= ref[k] for x in v)) / 1000) for k, v in nulls.items()}
    res["placebo_within_city_year"] = plac

    # 8. power from between-year spread
    pw = {}
    for s in ("gap_mom", "gap_resid_price_mom"):
        a = res["stats"][s]["annual"]
        sd_all = stdev(a[y] for y in res["stats"][s]["pooled_years"])
        sd_early, sd_late = stdev(a[y] for y in EARLY), stdev(a[y] for y in LATE)
        pw[s] = dict(sd_years_all=sd_all, sd_early=sd_early, sd_late=sd_late,
                     mde={n: (T975[n - 1] + T80[n - 1]) * sd_all / math.sqrt(n) for n in (4, 5, 11)})
    res["power"] = pw

    # 9. stable coverage panels
    def panel(years):
        return {k for k in PRICES if all(RENTS.get(k, {}).get(f"{y}-03", 0) > 0 for y in years)}

    stable = {}
    for label, yrs in (("2016_2025", range(2016, 2026)), ("2015_2025", range(2015, 2026))):
        p = panel(yrs)
        pc = build(p)
        sub = {}
        for s in ("gap_mom", "cheap_gap_mom", "gap_resid_price_mom", "prho_price_mom", "rho"):
            per2, ann2 = table(pc, s, partial=True)
            sub[s] = dict(per_cell=per2, annual=ann2, early=period_mean(ann2, EARLY), late=period_mean(ann2, LATE),
                          early_ci=boot(ann2, EARLY), late_ci=boot(ann2, LATE),
                          pooled=fmean(ann2.values()) if ann2 else None,
                          pooled_ci=boot(ann2, sorted(ann2)) if ann2 else None)
        stable[label] = dict(n_zips={c: sum(1 for k in p if k[0] == c) for c in NAMES}, **sub)
    res["stable_panel"] = stable

    # Who enters later: compare entrants vs early-covered ZIPs on price and rent/value in 2023
    early_set = panel(range(2016, 2026))
    comp = {}
    for c in NAMES:
        recs = cells[2023][c]
        a = [r for r in recs if (c, r["zip"]) in early_set]
        b = [r for r in recs if (c, r["zip"]) not in early_set]
        if a and b:
            comp[c] = dict(n_stable=len(a), n_entrants=len(b),
                           med_price_stable=sorted(math.exp(r["lp"]) for r in a)[len(a) // 2],
                           med_price_entrants=sorted(math.exp(r["lp"]) for r in b)[len(b) // 2],
                           med_rv_stable=sorted(r["rv"] for r in a)[len(a) // 2],
                           med_rv_entrants=sorted(r["rv"] for r in b)[len(b) // 2])
    res["entrants_vs_stable_2023"] = comp

    # Price level vs rent/value: how correlated are they within cells?
    res["rank_corr_rv_vs_price"] = {y: {c: corr(ranks([r["rv"] for r in cells[y][c]]),
                                                 ranks([r["lp"] for r in cells[y][c]])) for c in NAMES}
                                    for y in YEARS}

    # 10. conditions: regime split (2015-2021 vs 2022-2025), exact permutation of year labels
    regime = {}
    for s in ("gap_mom", "gap_resid_price_mom", "cheap_gap_mom"):
        a = res["stats"][s]["annual"]
        yrs = [y for y in YEARS if y in a]
        hi = [y for y in yrs if y >= 2022]
        diff = fmean(a[y] for y in yrs if y < 2022) - fmean(a[y] for y in hi)
        combos = list(combinations(yrs, len(hi)))
        ge = sum(1 for cb in combos
                 if fmean(a[y] for y in yrs if y not in cb) - fmean(a[y] for y in cb) >= diff)
        regime[s] = dict(low_rate_mean=fmean(a[y] for y in yrs if y < 2022),
                         high_rate_mean=fmean(a[y] for y in hi), diff=diff,
                         exact_p_one_sided=ge / len(combos), n_arrangements=len(combos))
        # correlation with city-wide momentum known at decision time (city-year cells)
        xs, ys = [], []
        for y in yrs:
            for c in NAMES:
                v = res["stats"][s]["per_cell"][y][c]
                if v is not None:
                    xs.append(sorted(r["mom"] for r in cells[y][c])[len(cells[y][c]) // 2])
                    ys.append(v)
        regime[s]["spearman_cell_gap_vs_city_momentum"] = corr(ranks(xs), ranks(ys))
    res["conditions"] = regime

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(res, indent=1, default=str) + "\n")
    print("written", OUT / "results.json")


if __name__ == "__main__":
    main()
