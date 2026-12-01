#!/usr/bin/env python3
"""How many sales does an area's 5-year change in median price need before its grade means anything?

    python3 tools/growth_min_sales.py --prereg-only       # write preregistration.txt and stop
    python3 tools/growth_min_sales.py                     # all three cities, 200 resamples
    python3 tools/growth_min_sales.py --city chicago --boot 100

SUPERSEDED (2026-11-28). The 150-sale cut-off this audit chose is no longer used. An independent review
(check-rules, r1_*.py) found 150 to be an artefact of the open-ended top bin, and that a hard cut-off ranks about as
well as giving every area the middle grade. The engine now publishes every area's 5-year change from 10 sales with
its noise and 8-in-10 range, and the tier pulls a thin area's percentile toward the middle by its weight
(engine/analytics.py growth5 / growth5_weights, web/src/lib/grades.ts shrunkGrowth). The noise measured here is still
valid and is kept as a check on that noise figure.

Audit only. Reads store/ through the engine's loader (read-only, as tools/area_stress.py). Writes only to --out
(default /home/node/.devstate/realist-training/analysis/growth-min): preregistration.txt, growth_min_sales.json,
growth_min_sales.txt. Standard library only.

PRE-REGISTRATION (written before any noise curve was computed and before looking at which areas any rule removes)
-----------------------------------------------------------------------------------------------------------------
Figure. The Areas page "5-yr change": the change from the median sale price of the 12 months ending five years ago
to the median of the latest 12 months (engine/analytics.py). It is one of the three equal parts of the tier, graded
A-E by fifths within the city.

Unit. An area-pair: one area, an "old" 12-month window and a "now" 12-month window, both disjoint. n = the smaller of
the two windows' sale counts. Pairs are kept when the now window has >= 12 sales and the old one >= 10 (the rule in
force before this audit), so the curve is seen from 10 sales up.

Dates. The store holds sales from 2019-01 only, so a true 5-year pair exists only for end-months 2024-12 and later.
Sampling noise in a change of medians comes from the two windows' own sales (their counts and spread of prices), not
from the years between them, so the threshold is chosen on pairs of real 12-month windows two years apart:
  CHOOSE   old 2019-01..2019-12 -> now 2021-01..2021-12;  old 2020-01..2020-12 -> now 2022-01..2022-12
           (every sale used is dated 2022-12 or earlier)
  CONFIRM  old 2023-01..2023-12 -> now 2025-01..2025-12;  old 2024-01..2024-12 -> now the latest complete 12 months
           (every sale used is dated 2023-01 or later: no sale is shared with the choosing pairs)
  CONFIRM on the real figure: true 5-year pairs ending 2024-12, 2025-12 and the latest complete month, graded
           against that date's own A-E cut points (their old windows overlap the choosing years; stated, not hidden).

Noise. For each pair, 200 bootstrap resamples (sales drawn with replacement within each window, both windows
independently): W = the 8-in-10 range (10th to 90th percentile) of the log change. Two checks of the bootstrap:
(a) split-half: each window's sales split into random halves 20 times, the change from one half set minus the
change from the other; its spread, scaled to full size (divide the root-mean-square difference by 2), times 2 x
1.2816, gives a bootstrap-free W; (b) the engine's own distribution-free interval (stats.median_change_range) at 80%.

Tolerance. A grade band = the average width of the three middle grade bands of the real 5-year change at that
city's true 5-year dates (cut points at the 20th, 40th, 60th, 80th percentiles of the areas' figures, on the log
scale: band = (q80 - q20) / 3, averaged over the three dates). The figure is "determined" when its 8-in-10 range
is no wider than two grade bands, i.e. in 8 of 10 resamples it lands within one band of where it sits: its grade is
off by at most one step.

Rule. Pairs are put in count bins with lower edges 10, 15, 20, 25, 30, 40, 50, 60, 80, 100, 150. In each bin the
typical (median) W is compared with two grade bands. A city's threshold = the lower edge of the lowest bin from
which that bin and every higher bin pass, on the CHOOSE pairs. One threshold for all cities = the highest of the
three, unless they differ by more than two bins (then reported per city). The confirm pairs must pass from the same
bin up; the true 5-year pairs at or above the threshold must keep their grade within one step in >= 8 of 10
resamples on average, and pairs below it are reported for contrast.

Very cheap sales. The same noise is measured with only sales of $50,000 or more in both windows (the yield's own
floor). A second rule (drop sales under $50k from the 5-year median) is adopted only if, at the chosen threshold, it
cuts the typical W by a quarter or more in the bins near the threshold; otherwise it is reported and not adopted.
-----------------------------------------------------------------------------------------------------------------
"""
import argparse
import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = "/home/node/.devstate/realist-training/analysis/growth-min"
CITIES = ("philadelphia", "nyc", "chicago")
BIN_EDGES = (10, 15, 20, 25, 30, 40, 50, 60, 80, 100, 150)
CHOOSE = (("2019-12", "2021-12"), ("2020-12", "2022-12"))
CONFIRM_FIXED = (("2023-12", "2025-12"),)      # plus ("2024-12", latest) added per city
TRUE5 = ("2024-12", "2025-12")                 # plus the latest complete month
Z80 = 1.2815515655446004
CHEAP = 50000
OLD_FLOOR, NOW_FLOOR = 10, 12                  # the rule in force before this audit


# ---- pure helpers (tested) ---------------------------------------------------------------------------------------

def med(sorted_values):
    n = len(sorted_values)
    return (sorted_values[(n - 1) // 2] + sorted_values[n // 2]) / 2


def q(sorted_values, p):
    """Linear-interpolated quantile of sorted values (as engine quantile)."""
    if not sorted_values:
        return None
    i = (len(sorted_values) - 1) * p
    lo = math.floor(i)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (i - lo)


def boot_changes(old, now, boots, rnd):
    """Bootstrap log changes of the median (both windows resampled independently)."""
    out = []
    n1, n2 = len(old), len(now)
    for _ in range(boots):
        a = sorted(rnd.choices(old, k=n1))
        b = sorted(rnd.choices(now, k=n2))
        out.append(math.log(med(b) / med(a)))
    return out


def width80(values):
    v = sorted(values)
    return q(v, 0.9) - q(v, 0.1)


def split_half_width(old, now, reps, rnd):
    """Bootstrap-free 8-in-10 width: the change from one random half of each window minus the change from the other
    half has variance 2 x (half-size variance) = 4 x (full-size variance), so full-size sd = rms(diff) / 2."""
    if len(old) < 4 or len(now) < 4:
        return None
    d2 = 0.0
    for _ in range(reps):
        a, b = old[:], now[:]
        rnd.shuffle(a)
        rnd.shuffle(b)
        ha, hb = len(a) // 2, len(b) // 2
        c1 = math.log(med(sorted(b[:hb])) / med(sorted(a[:ha])))
        c2 = math.log(med(sorted(b[hb:2 * hb])) / med(sorted(a[ha:2 * ha])))
        d2 += (c1 - c2) ** 2
    return 2 * Z80 * math.sqrt(d2 / reps) / 2


def bin_of(n, edges=BIN_EDGES):
    """Lower edge of n's bin, or None below the first edge."""
    b = None
    for e in edges:
        if n >= e:
            b = e
    return b


def grade_cuts(changes):
    """Cut points (log scale) at the 20/40/60/80th percentiles of the areas' log changes."""
    v = sorted(changes)
    return [q(v, p) for p in (0.2, 0.4, 0.6, 0.8)]


def band_of(cuts):
    return (cuts[3] - cuts[0]) / 3


def grade_index(x, cuts):
    """0 = E ... 4 = A."""
    return sum(1 for c in cuts if x >= c)


def threshold(bins, limit, edges=BIN_EDGES, key="w_median"):
    """Lowest bin edge from which that bin and every higher bin (that has pairs) have bins[e][key] <= limit."""
    present = [e for e in edges if e in bins and bins[e]["pairs"]]
    best = None
    for e in reversed(present):
        if bins[e][key] <= limit:
            best = e
        else:
            break
    return best


def summarise_bins(pairs, field="w", limit=None, edges=BIN_EDGES):
    """Per-bin count, median of `field`, share with field <= limit."""
    by = defaultdict(list)
    for p in pairs:
        if p.get(field) is None:
            continue
        b = bin_of(p["n"], edges)
        if b is not None:
            by[b].append(p[field])
    out = {}
    for e in edges:
        v = sorted(by.get(e, []))
        if not v:
            continue
        out[e] = {"pairs": len(v), "w_median": round(med(v), 4)}
        if limit is not None:
            out[e]["share_within"] = round(sum(1 for x in v if x <= limit) / len(v), 2)
    return out


# ---- data ----------------------------------------------------------------------------------------------------------

def months_window(end):
    from engine import analytics as A
    return A.shift(end, -11), end


def area_prices(rows, win, floor=0):
    by = defaultdict(list)
    for r in rows:
        if r["key"] and win[0] <= r["month"] <= win[1] and r["price"] >= floor:
            by[r["key"]].append(r["price"])
    return by


def pair_set(rows, old_end, now_end, boots, rnd, with_cheap=True, grade=None):
    """Every eligible area's noise figures for one pair of windows. grade: cut points for the true 5-year check."""
    old_by, now_by = area_prices(rows, months_window(old_end)), area_prices(rows, months_window(now_end))
    old50, now50 = (area_prices(rows, months_window(old_end), CHEAP), area_prices(rows, months_window(now_end), CHEAP)) if with_cheap else ({}, {})
    out = []
    for key in sorted(now_by):
        now, old = now_by[key], old_by.get(key, [])
        if len(now) < NOW_FLOOR or len(old) < OLD_FLOOR:
            continue
        now_s, old_s = sorted(now), sorted(old)
        if med(old_s) <= 0 or med(now_s) <= 0:
            continue
        bc = boot_changes(old, now, boots, rnd)
        c = math.log(med(now_s) / med(old_s))
        p = {"key": key, "n": min(len(now), len(old)), "nNow": len(now), "nOld": len(old), "change": round(c, 4),
             "w": round(width80(bc), 4), "wSplit": None, "wInterval": None,
             "cheapShare": round(sum(1 for x in now + old if x < CHEAP) / (len(now) + len(old)), 3)}
        sh = split_half_width(old, now, 20, rnd)
        p["wSplit"] = round(sh, 4) if sh is not None else None
        from engine import stats as S
        lo, hi = S.median_change_range(old_s, now_s, 0.8)
        if lo is not None and lo > -100:
            p["wInterval"] = round(math.log(1 + hi / 100) - math.log(1 + lo / 100), 4)
        if with_cheap:
            o5, n5 = old50.get(key, []), now50.get(key, [])
            p["n50"] = min(len(o5), len(n5))
            if len(o5) >= OLD_FLOOR and len(n5) >= OLD_FLOOR:
                p["w50"] = round(width80(boot_changes(o5, n5, boots, rnd)), 4)
        if grade is not None:
            g0 = grade_index(c, grade)
            gs = [grade_index(x, grade) for x in bc]
            p["grade"] = "EDCBA"[g0]
            p["gradeSame"] = round(sum(1 for g in gs if g == g0) / len(gs), 3)
            p["gradeWithin1"] = round(sum(1 for g in gs if abs(g - g0) <= 1) / len(gs), 3)
        out.append(p)
    return out


def true5_cuts(rows, end):
    from engine import analytics as A
    old_by, now_by = area_prices(rows, months_window(A.shift(end, -60))), area_prices(rows, months_window(end))
    ch = []
    for key, now in now_by.items():
        old = old_by.get(key, [])
        if len(now) >= NOW_FLOOR and len(old) >= OLD_FLOOR:
            ch.append(math.log(med(sorted(now)) / med(sorted(old))))
    return grade_cuts(ch), len(ch)


def run_city(city, args, log):
    from engine import analytics as A
    sys.path.insert(0, str(ROOT / "tools"))
    import area_stress as T
    t0 = time.time()
    rows = T.load_rows(args.store, city)
    through = T.complete_through(rows)
    rnd = random.Random(f"{city}-{args.seed}")
    log(f"  {city}: {len(rows):,} sales, through {through}")
    res = {"through": through}
    # tolerance: the real 5-year figure's grade bands
    t5 = [d for d in TRUE5 if d <= through] + [through]
    cuts = {d: true5_cuts(rows, d) for d in t5}
    band = sum(band_of(c) for c, _ in cuts.values()) / len(cuts)
    res["grade_cuts"] = {d: {"cuts_pct": [round((math.exp(x) - 1) * 100, 1) for x in c], "areas": n, "band": round(band_of(c), 4)} for d, (c, n) in cuts.items()}
    res["band"] = round(band, 4)
    limit = 2 * band
    res["limit"] = round(limit, 4)
    log(f"    grade band {band:.3f} log pts, limit (two bands) {limit:.3f}")
    # choose
    choose = []
    for o, nw in CHOOSE:
        choose += [dict(p, pair=f"{o}->{nw}") for p in pair_set(rows, o, nw, args.boot, rnd)]
    res["choose"] = {f: summarise_bins(choose, f, limit) for f in ("w", "wSplit", "wInterval", "w50")}
    res["threshold_choose"] = threshold(res["choose"]["w"], limit)
    res["threshold_choose_split"] = threshold(res["choose"]["wSplit"], limit)
    res["threshold_choose_interval"] = threshold(res["choose"]["wInterval"], limit)
    res["threshold_choose_50k"] = threshold(res["choose"]["w50"], limit)
    # sqrt(n) fit: W ~ k / sqrt(n) -> n where W = limit
    ks = sorted(p["w"] * math.sqrt(p["n"]) for p in choose)
    res["fit_k"] = round(med(ks), 3)
    res["fit_n_at_limit"] = round((med(ks) / limit) ** 2)
    res["cheap_split_choose"] = {
        "cheap_over_20pct": summarise_bins([p for p in choose if p["cheapShare"] > 0.2], "w", limit),
        "cheap_under_20pct": summarise_bins([p for p in choose if p["cheapShare"] <= 0.2], "w", limit)}
    log(f"    choose: {len(choose)} pairs, threshold {res['threshold_choose']} (split-half {res['threshold_choose_split']}, "
        f"interval {res['threshold_choose_interval']}, $50k+ only {res['threshold_choose_50k']}), fit n {res['fit_n_at_limit']}")
    # confirm (disjoint sales)
    confirm = []
    for o, nw in CONFIRM_FIXED + (("2024-12", through),):
        if nw <= through:
            confirm += [dict(p, pair=f"{o}->{nw}") for p in pair_set(rows, o, nw, args.boot, rnd)]
    res["confirm"] = {f: summarise_bins(confirm, f, limit) for f in ("w", "wSplit", "w50")}
    res["threshold_confirm"] = threshold(res["confirm"]["w"], limit)
    log(f"    confirm: {len(confirm)} pairs, threshold {res['threshold_confirm']}")
    res["_choose_pairs"], res["_confirm_pairs"] = choose, confirm
    # the real figure, graded
    true5 = {}
    for d in t5:
        ps = pair_set(rows, A.shift(d, -60), d, args.boot, rnd, with_cheap=True, grade=cuts[d][0])
        true5[d] = ps
        log(f"    true 5-yr {d}: {len(ps)} areas ({time.time() - t0:.0f}s)")
    res["_true5"] = true5
    log(f"    done in {time.time() - t0:.0f}s")
    return res


def grade_summary(ps, thr):
    above = [p for p in ps if p["n"] >= thr]
    below = [p for p in ps if p["n"] < thr]

    def s(v):
        if not v:
            return {"areas": 0}
        return {"areas": len(v), "within1": round(sum(p["gradeWithin1"] for p in v) / len(v), 2),
                "same": round(sum(p["gradeSame"] for p in v) / len(v), 2),
                "w_median": round(med(sorted(p["w"] for p in v)), 3)}
    return {"at_or_above": s(above), "below": s(below)}


def finish(all_res, log):
    """The one threshold, the confirm checks, and the report."""
    thr_city = {c: r["threshold_choose"] for c, r in all_res.items()}
    known = [t for t in thr_city.values() if t is not None]
    one = max(known) if known else None
    spread = (max(BIN_EDGES.index(t) for t in known) - min(BIN_EDGES.index(t) for t in known)) if known else None
    summary = {"threshold_by_city": thr_city, "threshold": one, "bins_apart": spread}
    for c, r in all_res.items():
        r["confirm_passes_at_threshold"] = all(v["w_median"] <= r["limit"] for e, v in r["confirm"]["w"].items() if one is not None and e >= one)
        r["true5_grades"] = {d: grade_summary(ps, one) for d, ps in r["_true5"].items()}
        r["true5_bins"] = {d: summarise_bins(ps, "gradeWithin1") for d, ps in r["_true5"].items()}
        # cheap-sales rule: typical W with and without sales under $50k, in the bins around the threshold
        near = [e for e in BIN_EDGES if one is not None and BIN_EDGES.index(one) - 1 <= BIN_EDGES.index(e) <= BIN_EDGES.index(one) + 1]
        pairs = r["_choose_pairs"]
        both = [p for p in pairs if p.get("w50") is not None and bin_of(p["n"]) in near]
        r["cheap_rule"] = {"pairs": len(both),
                           "w_all": round(med(sorted(p["w"] for p in both)), 3) if both else None,
                           "w_50k_plus": round(med(sorted(p["w50"] for p in both)), 3) if both else None}
        if both:
            r["cheap_rule"]["cut"] = round(1 - r["cheap_rule"]["w_50k_plus"] / r["cheap_rule"]["w_all"], 2)
        latest = max(r["_true5"])
        ps = r["_true5"][latest]
        r["latest_removed"] = sum(1 for p in ps if one is not None and p["n"] < one)
        r["latest_with_change"] = len(ps)
    return summary


def report(all_res, summary):
    L = ["NOTE (2026-11-28): the cut-off below is superseded by shrinkage toward the city middle (see the docstring); "
         "the noise measurements still hold.",
         f"5-year change: fewest sales per window. Threshold by city (choose pairs): {summary['threshold_by_city']}; "
         f"one threshold {summary['threshold']} (cities {summary['bins_apart']} bins apart).", ""]
    p = L.append
    for c, r in all_res.items():
        p(f"=== {c} (through {r['through']}) ===")
        p(f"grade cut points of the real 5-yr change (%, q20/q40/q60/q80): {r['grade_cuts']}")
        p(f"grade band {r['band']} log pts; limit = two bands = {r['limit']} (8-in-10 range must be no wider)")
        for f, lab in (("w", "bootstrap"), ("wSplit", "split-half"), ("wInterval", "engine interval (80%)"), ("w50", "bootstrap, $50k+ sales only")):
            p(f"  CHOOSE {lab:28s} " + "  ".join(f"{e}+:{v['w_median']}({v['pairs']},{v.get('share_within')})" for e, v in r["choose"][f].items()))
        p(f"  CHOOSE threshold {r['threshold_choose']} (split-half {r['threshold_choose_split']}, interval {r['threshold_choose_interval']}, "
          f"$50k+ {r['threshold_choose_50k']}); sqrt-n fit k {r['fit_k']} -> n {r['fit_n_at_limit']} for a typical area")
        for k, lab in (("cheap_over_20pct", ">20% under $50k"), ("cheap_under_20pct", "<=20% under $50k")):
            p(f"  CHOOSE {lab:28s} " + "  ".join(f"{e}+:{v['w_median']}({v['pairs']})" for e, v in r["cheap_split_choose"][k].items()))
        for f, lab in (("w", "bootstrap"), ("wSplit", "split-half"), ("w50", "bootstrap, $50k+ only")):
            p(f"  CONFIRM {lab:27s} " + "  ".join(f"{e}+:{v['w_median']}({v['pairs']},{v.get('share_within')})" for e, v in r["confirm"][f].items()))
        p(f"  CONFIRM threshold on its own {r['threshold_confirm']}; passes from the chosen threshold up: {r['confirm_passes_at_threshold']}")
        for d, g in r["true5_grades"].items():
            p(f"  TRUE 5-yr {d}: grade kept within one step (share of resamples), at/above threshold {g['at_or_above']}, below {g['below']}")
            p(f"     by bin (median within-one share): " + "  ".join(f"{e}+:{v['w_median']}({v['pairs']})" for e, v in r["true5_bins"][d].items()))
        p(f"  cheap-sales rule near the threshold: {r['cheap_rule']}")
        p(f"  latest: {r['latest_with_change']} areas had a 5-yr figure under the old rule; {r['latest_removed']} fall below the threshold")
        p("")
    return "\n".join(L)


def prereg_text():
    doc = __doc__
    a = doc.index("PRE-REGISTRATION")
    return doc[a:]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES, action="append")
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--boot", type=int, default=200)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--prereg-only", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    pre = os.path.join(args.out, "preregistration.txt")
    if not os.path.exists(pre):
        with open(pre, "w", encoding="utf-8") as f:
            f.write(prereg_text())
    if args.prereg_only:
        return
    log = lambda s: print(s, flush=True)  # noqa: E731
    cities = args.city or list(CITIES)
    from multiprocessing import Pool
    with Pool(len(cities)) as pool:     # one process per city: same seeds, same results as running them in turn
        res = dict(zip(cities, pool.starmap(run_city, [(c, args, print) for c in cities])))
    summary = finish(res, log)
    with open(os.path.join(args.out, "growth_min_sales.txt"), "w", encoding="utf-8") as f:
        f.write(report(res, summary))
    with open(os.path.join(args.out, "growth_min_sales.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "cities": res}, f, indent=1, default=str)
    log(f"summary: {summary}")
    log(f"wrote {args.out}/growth_min_sales.txt and .json")


if __name__ == "__main__":
    main()
