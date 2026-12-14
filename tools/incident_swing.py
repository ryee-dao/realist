#!/usr/bin/env python3
"""Measure each city's usual year-to-year swing in area incident counts (the `SWING_*` constants in engine/context.py)
and check the rule that uses it (stats.swing_trend) against the one it replaced.

    python3 tools/incident_swing.py                    # all three cities, cached earlier windows only (no network)
    python3 tools/incident_swing.py --fetch            # fetch earlier windows that are not cached yet (public police APIs)
    python3 tools/incident_swing.py --evaluate DIR     # old rule vs new rule; writes DIR/rule_check.json

Model: an area's log change beyond the city's own change, r = ln(cur/prev) - ln(city cur/city prev), varies by chance
(1/cur + 1/prev, Poisson) plus a usual extra swing tau^2 that is the same for small and large areas. tau is measured
robustly per earlier pair of 12-month windows (Y2 -> Y1, Y3 -> Y2, Y4 -> Y3; Y0 is the latest window): the tau at
which the median of |r| / sqrt(1/cur + 1/prev + tau^2) is 0.6745, the median of |z| for a standard normal, so a few
areas with a real, large change hardly move it. The city's swing is the median tau over the three pairs. Rated areas
only (2,000+ residents, 10+ incidents in both years). The latest change (Y1 -> Y0), the one the site shows, is never
used. Residents and incidents are counted with the engine's own catchments (analytics.make_catchment). Earlier
windows come from the context audit's cache (tools/context_stress.py), fetched with the engine's query.

Replaced (2026-11-28): swing = mean of z^2 = r^2 / (1/cur + 1/prev), one multiplier on chance for all sizes, tested
against the raw change. The mean is led by a few outliers, small areas swing far less than that multiplier and large
ones far more (see --evaluate "byCount"), and the raw change carried the city's change the swing had taken out.
"""
import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import analytics as A  # noqa: E402
from engine import context as C  # noqa: E402
from engine import stats as S  # noqa: E402
from tools import context_stress as CS  # noqa: E402

CITIES = ("philadelphia", "nyc", "chicago", "san-francisco", "alameda", "norfolk")
PAIRS = ((1, 2), (2, 3), (3, 4))       # (later, earlier) window indexes; never the latest change (0, 1)
MEDIAN_ABS_Z = 0.6744897501960817      # median |z| of a standard normal


def residuals(pop, cur, prev, min_pop=A.MIN_RESIDENTS, min_n=10):
    """({area: (r, 1/cur + 1/prev)}, city log change) for one pair of windows; r is the area's log change with the
    city's change (stats.city_change over the same areas) taken out."""
    ks = [k for k in pop if pop[k] >= min_pop and cur.get(k, 0) >= min_n and prev.get(k, 0) >= min_n]
    if not ks:
        return {}, None
    city = S.city_change([(cur[k], prev[k]) for k in ks], min_n)
    return {k: (math.log(cur[k] / prev[k]) - city, 1 / cur[k] + 1 / prev[k]) for k in ks}, city


def robust_tau(rv):
    """The extra swing tau (log points) at which the median |r| / sqrt(v + tau^2) is a standard normal's, from
    [(r, v)]; 0 if chance alone already covers it."""
    med = lambda t2: statistics.median(abs(r) / math.sqrt(v + t2) for r, v in rv)   # noqa: E731
    if med(0.0) <= MEDIAN_ABS_Z:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if med(mid) > MEDIAN_ABS_Z else (lo, mid)
    return math.sqrt((lo + hi) / 2)


def pair_tau(pop, cur, prev, min_pop=A.MIN_RESIDENTS, min_n=10):
    """robust_tau for one pair of windows, or None with under 10 areas."""
    rv, _ = residuals(pop, cur, prev, min_pop, min_n)
    return robust_tau(list(rv.values())) if len(rv) >= 10 else None


def pair_swing(pop, cur, prev, min_pop=A.MIN_RESIDENTS, min_n=10):
    """The replaced swing: mean r^2 / (1/cur + 1/prev) for one pair, or None with under 10 areas."""
    rv, _ = residuals(pop, cur, prev, min_pop, min_n)
    return sum(r * r / v for r, v in rv.values()) / len(rv) if len(rv) >= 10 else None


COUNT_BINS = (10, 30, 50, 100, 200, 500)   # lower edges of the smaller year's incident count, for count_check


def count_check(pop, cur, prev, tau, min_pop=A.MIN_RESIDENTS, bins=COUNT_BINS):
    """Does one tau fit small and large counts alike? Per bin of the smaller year's count: areas, the robust variance
    of z = r / sqrt(1/cur + 1/prev + tau^2) (1 if the model fits at that size), the same with chance alone
    (r / sqrt(1/cur + 1/prev): the replaced one-multiplier model needs this flat), and the share stats.swing_trend shows."""
    rv, city = residuals(pop, cur, prev, min_pop)
    by = defaultdict(list)
    for k, (r, v) in rv.items():
        b = max(e for e in bins if min(cur[k], prev[k]) >= e)
        by[b].append((abs(r) / math.sqrt(v + tau * tau), abs(r) / math.sqrt(v),
                      S.swing_trend(cur[k], prev[k], tau, city=city)[0] != "flat"))
    rob = lambda xs: round((statistics.median(xs) / MEDIAN_ABS_Z) ** 2, 2)   # noqa: E731
    return {b: {"areas": len(v), "z2": rob([x for x, _, _ in v]), "z2_chanceOnly": rob([y for _, y, _ in v]),
                "shown": round(sum(1 for *_, f in v if f) / len(v), 2)} for b, v in sorted(by.items())}


# Cities whose swing is measured on windows ending in the month the shown change ends (the lagged change windows,
# context.windows(latest, lag)) rather than the latest complete month: Norfolk (2026-12-13; its change ends 3 months
# early and its swing differs between the two: 0.103 on November-ending, see context.SWING_NORFOLK). New York, San
# Francisco and Oakland were measured on the latest-month windows (2026-11-28 / 12-03) and are left as they are;
# --change-windows measures any lagged city the new way.
CHANGE_WINDOW_CITIES = ("norfolk",)


def city_totals(store, city, fetcher, change_windows=None):
    """Residents and incident totals per area with the engine's own catchments: (pop, totals, latest) where
    totals[k] is {area: incidents} in the k-th 12-month window back (Y0 the latest, None if not cached) and
    latest = (cur, prev) for the change the site shows (the engine's change windows, lagged for New York)."""
    rows = A.load(store, city)
    through = CS.through_month(rows)
    geo = CS.build_geo(rows, through)
    areas = [{"key": k} for k in geo]
    catch = A.make_catchment(store, city, areas, geo)
    pop = Counter()
    for g in store.read_lookup(f"{city}_population").values():
        k = catch((float(g["lat"]), float(g["lon"])))
        if k:
            pop[k] += int(g["pop"])
    raw = store.read_lookup(f"{city}_crime")
    cthrough = store.read_state().get(city, {}).get("crime_through")
    lagged = any(c.get("change_cur") not in (None, "") for c in raw.values())
    if change_windows is None:
        change_windows = city in CHANGE_WINDOW_CITIES
    if change_windows and lagged:      # Y0, Y1 are the change's own windows; earlier ones end in the same month
        cthrough = store.read_state().get(city, {}).get("crime_change_through")
    # the counts the change test is applied to: every incident, less the kinds the city's change leaves out
    # (context.CRIME[city]["change_without"]: Norfolk's shoplifting)
    out = C.CRIME.get(city, {}).get("change_without", ())
    years = [{c: int(v["violent_cur"]) + int(v["property_cur"]) - sum(int(v.get(f"{k}_cur") or 0) for k in out)
              for c, v in raw.items()},
             {c: int(v["violent_prev"]) + int(v["property_prev"]) - sum(int(v.get(f"{k}_prev") or 0) for k in out)
              for c, v in raw.items()}]
    if change_windows and lagged:
        years = [{c: int(v.get("change_cur") or 0) for c, v in raw.items()},
                 {c: int(v.get("change_prev") or 0) for c, v in raw.items()}]
    for k in range(2, 5):
        cells = CS.fetch_cells(fetcher, city, cthrough, k)
        years.append({c: (v["change"] if out else v["violent"] + v["property"]) for c, v in cells.items()} if cells else None)
    if lagged:
        years += [{c: int(v.get("change_cur") or 0) for c, v in raw.items()},
                  {c: int(v.get("change_prev") or 0) for c, v in raw.items()}]
    else:
        years += [years[0], years[1]]
    totals = []
    for cells in years:
        if cells is None:
            totals.append(None)
            continue
        t = defaultdict(int)
        for cell, n in cells.items():
            la, lo = cell.split(",")
            k = catch((float(la), float(lo)))
            if k:
                t[k] += n
        totals.append(t)
    return pop, totals[:5], (totals[5], totals[6]), {"through": cthrough, "catchments": catch.kind}


def city_swing(store, city, fetcher, by_count=False, change_windows=None):
    """The city's swing: the median over the three earlier pairs of pair_tau, with the replaced figure beside it."""
    pop, totals, _, info = city_totals(store, city, fetcher, change_windows)
    ok = [(a, b) for a, b in PAIRS if totals[a] is not None and totals[b] is not None]
    taus = [t for t in (pair_tau(pop, totals[a], totals[b]) for a, b in ok) if t is not None]
    tau = statistics.median(taus) if taus else None
    if by_count:     # earlier pairs only, as for the swing itself
        return {f"Y{b}->Y{a}": count_check(pop, totals[a], totals[b], tau) for a, b in ok}
    old = [s for s in (pair_swing(pop, totals[a], totals[b]) for a, b in ok) if s is not None]
    return {**info, "pairs": [round(t, 3) for t in taus], "swing": round(tau, 3) if tau is not None else None,
            "replaced": round(statistics.median(old), 2) if old else None}


SELECT = ((2, 3), (3, 4))   # (later, earlier): the two earliest pairs


# ---- old rule vs new rule (--evaluate) ------------------------------------------------------------------------------
# Chosen on the two earliest pairs (SELECT); confirmed on the pair after (Y2 -> Y1, with Y0 as its "next year") and on
# the latest change. Every rule uses 1.96 (stats.Z_USUAL): about 1 area in 20 shown with no real change, if the noise
# model fits. Rules: "old" (raw change, mean-type multiplier, as shipped before), "robustMult" (city's change taken
# out, median-based multiplier: the reviewer's fix alone), "new" (city's change taken out, chance + robust tau).


def shows(cur, prev, param, city, rule):
    """+1 / -1 / 0: what a rule shows for one area. `param`: the multiplier (old, robustMult) or tau (new)."""
    if cur < 10 or prev < 10:
        return 0
    raw = math.log(cur / prev)
    if rule == "new":
        t = S.swing_trend(cur, prev, param, city=city)[0]
        return {"up": 1, "down": -1}.get(t, 0)
    x = raw - (city if rule == "robustMult" else 0.0)
    if abs(x) <= S.Z_USUAL * math.sqrt(param * (1 / cur + 1 / prev)):
        return 0
    return 1 if raw > 0 else -1


def rule_params(pop, pairs):
    """{rule: parameter} measured on `pairs` [(cur, prev)]: median over pairs of each rule's own swing."""
    old, mult, tau = [], [], []
    for cur, prev in pairs:
        rv, _ = residuals(pop, cur, prev)
        old.append(sum(r * r / v for r, v in rv.values()) / len(rv))
        mult.append((statistics.median(abs(r) / math.sqrt(v) for r, v in rv.values()) / MEDIAN_ABS_Z) ** 2)
        tau.append(robust_tau(list(rv.values())))
    return {"old": statistics.median(old), "robustMult": statistics.median(mult), "new": statistics.median(tau)}


def size_pool(pop, pairs, n):
    """The city-adjusted log changes r of areas whose smaller year has n/2 to 2n incidents, over `pairs`: real noise
    at about that size, nothing assumed (real changes included, so the planted check below is the hard case)."""
    out = []
    for cur, prev in pairs:
        rv, _ = residuals(pop, cur, prev)
        out += [r for k, (r, _) in rv.items() if n / 2 <= min(cur[k], prev[k]) <= 2 * n]
    return out


def planted(pool, cities, n, param, rule, targets=(0.5, 0.8), sims=4000, seed=1, max_pct=400):
    """Planted change: an area with n incidents whose true count rises pct% more than the city's. Its observed change
    is pct + the city's change (drawn from `cities`, the measured city changes) + noise r (drawn from `pool`). Returns
    the share shown with pct = 0 (either way: real changes in the pool count as noise here, so an upper bound) and the
    smallest pct shown as a rise at least each target share of the time."""
    rnd = random.Random(seed)
    draws = [(rnd.choice(pool), rnd.choice(cities)) for _ in range(sims)]
    out = {"noChangeShown": round(sum(shows(n * math.exp(c + r), n, param, c, rule) != 0 for r, c in draws) / sims, 4)}
    left = list(targets)
    for pct in range(1, max_pct + 1):
        d = math.log(1 + pct / 100)
        rate = sum(shows(n * math.exp(d + c + r), n, param, c, rule) == 1 for r, c in draws) / sims
        for t in [t for t in left if rate >= t]:
            out[f"rise{int(t * 100)}"] = pct
            left.remove(t)
        if not left:
            break
    out.update({f"rise{int(t * 100)}": None for t in left})
    return out


def false_show_model(n, tau, param, rule, cities, sims=20000, seed=2):
    """Share shown (either way) for an area with n incidents and no real change when the noise is the fitted model
    (normal, variance 1/n + 1/n' + tau^2 around the city's change, drawn from `cities`)."""
    rnd = random.Random(seed)
    hit = 0
    for _ in range(sims):
        c = rnd.choice(cities)
        raw = c + rnd.gauss(0, math.sqrt(1 / n + 1 / (n * math.exp(c)) + tau * tau))
        hit += shows(n * math.exp(raw), n, param, c, rule) != 0
    return round(hit / sims, 4)


def persistence(pop, a, b, after, before, param, rule, other=None):
    """Are shown changes real? Changes shown between windows b -> a, checked on the year after a against the year
    before b (windows `after`, `before`: none shared, so noise in a or b cannot carry over; with no real change half
    would keep their sign by chance). Returns how many were shown and the share whose after-vs-before change has the
    same sign, with the city's change taken out ("adjusted") and raw. `other` (a rule, param): count only the areas
    this rule shows and that one does not."""
    rv, city = residuals(pop, a, b)
    rn, city_n = residuals(pop, after, before, min_n=1)
    kept_adj = kept_raw = shown = 0
    for k in rv:
        f = shows(a[k], b[k], param, city, rule)
        if not f or k not in rn or (other and shows(a[k], b[k], other[1], city, other[0])):
            continue
        shown += 1
        kept_adj += (rn[k][0] > 0) == (f > 0)
        kept_raw += (rn[k][0] + city_n > 0) == (f > 0)
    return {"shown": shown, "keptAdjusted": round(kept_adj / shown, 3) if shown else None,
            "keptRaw": round(kept_raw / shown, 3) if shown else None}


def by_count(pop, pairs, params, bins=(10, 100, 300, 800)):
    """Per size bin, pooled over `pairs`: robust z^2 under each rule's noise model (1.0 = the rule's band fits there)."""
    acc = defaultdict(lambda: defaultdict(list))
    for cur, prev in pairs:
        rv, _ = residuals(pop, cur, prev)
        for k, (r, v) in rv.items():
            b = max(e for e in bins if min(cur[k], prev[k]) >= e)
            acc[b]["mult"].append(abs(r) / math.sqrt(v))
            acc[b]["new"].append(abs(r) / math.sqrt(v + params["new"] ** 2))
    rob = lambda xs: round((statistics.median(xs) / MEDIAN_ABS_Z) ** 2, 2)   # noqa: E731
    return {b: {"areas": len(d["new"]), "multiplierThere": rob(d["mult"]), "newZ2": rob(d["new"])} for b, d in sorted(acc.items())}


def evaluate(store, city, fetcher, sims=4000):
    pop, Y, latest, info = city_totals(store, city, fetcher)
    sel = [(Y[a], Y[b]) for a, b in SELECT]
    p_sel = rule_params(pop, sel)                                  # used for every check below
    p_all = rule_params(pop, [(Y[a], Y[b]) for a, b in PAIRS])     # shipped: all three earlier pairs
    cities = [residuals(pop, Y[a], Y[b])[1] for a, b in PAIRS + ((0, 1),)]
    rv, _ = residuals(pop, Y[1], Y[2])
    typical = int(round(statistics.median(min(Y[1][k], Y[2][k]) for k in rv)))
    res = {**info, "typicalCount": typical, "cityChanges": [round(c, 3) for c in cities],
           "paramsSelect": {k: round(v, 3) for k, v in p_sel.items()}, "paramsShipped": {k: round(v, 3) for k, v in p_all.items()},
           "byCount": by_count(pop, sel, p_sel), "rules": {}}
    cur0, prev0 = latest
    rv0, city0 = residuals(pop, cur0, prev0)
    rv1, city1 = residuals(pop, Y[1], Y[2])
    for rule in ("old", "robustMult", "new"):
        r = {}
        for n in (typical, 100):
            r[f"planted{n}"] = planted(size_pool(pop, sel, n), cities, n, p_sel[rule], rule, sims=sims)
            r[f"plantedConfirm{n}"] = planted(size_pool(pop, [(Y[1], Y[2])], n), cities, n, p_sel[rule], rule, sims=sims)
            r[f"falseShowModel{n}"] = false_show_model(n, p_sel["new"], p_sel[rule], rule, cities)
        r["poolAreas"] = {n: len(size_pool(pop, sel, n)) for n in (typical, 100)}
        r["poolAreasConfirm"] = {n: len(size_pool(pop, [(Y[1], Y[2])], n)) for n in (typical, 100)}
        r["shownConfirmYear"] = round(sum(shows(Y[1][k], Y[2][k], p_sel[rule], city1, rule) != 0 for k in rv1) / len(rv1), 3)
        # shown on Y3 -> Y2 (checked Y1 vs Y4) and on Y2 -> Y1 (checked Y0 vs Y3); the latter is out of the choosing
        r["persistSelect"] = persistence(pop, Y[2], Y[3], Y[1], Y[4], p_sel[rule], rule)
        r["persistConfirm"] = persistence(pop, Y[1], Y[2], Y[0], Y[3], p_sel[rule], rule)
        if rule != "old":
            r["persistConfirmNotOld"] = persistence(pop, Y[1], Y[2], Y[0], Y[3], p_sel[rule], rule, ("old", p_sel["old"]))
            r["persistSelectNotOld"] = persistence(pop, Y[2], Y[3], Y[1], Y[4], p_sel[rule], rule, ("old", p_sel["old"]))
        else:
            r["persistConfirmNotNew"] = persistence(pop, Y[1], Y[2], Y[0], Y[3], p_sel[rule], rule, ("new", p_sel["new"]))
            r["persistSelectNotNew"] = persistence(pop, Y[2], Y[3], Y[1], Y[4], p_sel[rule], rule, ("new", p_sel["new"]))
        r["shownToday"] = sum(shows(cur0[k], prev0[k], p_all[rule], city0, rule) != 0 for k in rv0)
        r["ratedToday"] = len(rv0)
        res["rules"][rule] = r
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES)
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--cache", default=str(Path(CS.OUT) / "cache"))
    ap.add_argument("--fetch", action="store_true", help="fetch earlier windows that are not cached")
    ap.add_argument("--by-count", action="store_true", help="check the swing by count size (is a count floor missing?)")
    ap.add_argument("--change-windows", action="store_true", default=None,
                    help="measure a lagged city on windows ending in its change's month (default: CHANGE_WINDOW_CITIES)")
    ap.add_argument("--evaluate", metavar="DIR", help="old rule vs new rule (planted changes, persistence); JSON to DIR")
    args = ap.parse_args(argv)
    store = CS.ReadOnlyStore(args.store)
    fetcher = CS.Fetcher(args.cache, not args.fetch, lambda *a: print(*a, file=sys.stderr))
    out = {}
    for city in ([args.city] if args.city else CITIES):
        out[city] = evaluate(store, city, fetcher) if args.evaluate else city_swing(store, city, fetcher, args.by_count, args.change_windows)
        print(city, json.dumps(out[city]) if args.evaluate else out[city], flush=True)
    if args.evaluate:
        Path(args.evaluate).mkdir(parents=True, exist_ok=True)
        (Path(args.evaluate) / "rule_check.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
