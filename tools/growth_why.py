#!/usr/bin/env python3
"""WHY did an area's price rise, and does the "why" say anything about what happens next?

    python3 tools/growth_why.py --prereg-only        # write preregistration.txt and stop (no outcome is computed)
    python3 tools/growth_why.py                      # everything, all three cities
    python3 tools/growth_why.py --city chicago --boot 300

Audit only. Reads store/ through the engine's loader (read-only, as tools/area_stress.py), the published
web/public/data/<city>/areas.json (names, ZIP lists, centroids) and the ZIP rent history on the data branch (git show,
read-only). Writes only to --out (default /home/node/.devstate/realist-training/analysis/growth-why):
preregistration.txt, growth_why.json, growth_why.txt, movers_why.csv. Standard library only.

PRE-REGISTRATION (written before any forward outcome was computed; the script writes this block to
preregistration.txt before it touches an outcome)
-----------------------------------------------------------------------------------------------------------------
Question. Among areas whose median sale price rose most over the past year, do rises that look "backed" by something
real carry on (or fall back less) than rises that look like noise or a change in which homes sold?

What was seen before writing this. The earlier audit (tools/area_stress.py): past 1-yr growth does not predict next
year; cheap areas and high-yield areas did better on the same-home measure in 2021-25; much of the 1-yr spread is
sampling noise; median and same-home changes often disagree. No outcome of any signal below had been looked at.

Unit. City (philadelphia, nyc, chicago) x cut-off T. Choose cut-offs: 2021-12, 2022-12. Confirm cut-offs: 2023-12,
2024-12 (never used to choose anything). The three cities are partial replications of each other. Only sales dated
up to T are used for anything measured "at T".

Windows at T. W0 = the 12 months to T, W1 = the 12 months before that, W2 = the 12 before that.
Eligible area: >= 20 sales in W0 and in W1 (the site's own minimum for publishing a change in median).

"Like-for-like" price (used for signal 1 and for the like-for-like outcome). Each sale's log price minus the citywide
median log price of similar homes: same home type, same size band (fifths of floor area within type, or "unknown"),
same age band (new = built in the sale year or the year before; before 1940; 1940-79; 1980 on; unknown), same bedroom
band (Philadelphia only: <=2, 3, 4+, unknown). Cells with < 10 sales fall back to type x age, then type. The medians
are taken over the two windows being compared, citywide. The area's like-for-like change = change in its median of
this adjusted price. (Not a full price model; size is unknown for ~45-60% of NYC and Chicago sales, so there it
mostly adjusts for type and age.)

All changes are in log points x 100 (about %) and relative to the city's change over the same windows.

Risers. At each T, eligible areas in the top third of the city by past change in median (W1 -> W0, relative to city).

Signals (each yes/no for a riser; "-" = cannot be measured, the area is left out of that signal's test):
  S1 like-for-like : the like-for-like change is > 0 and at least half the median change (relative to city).
                     Mechanism: if the rise survives holding the kind of home fixed, it is a price change, not mix.
                     Expected sign: + (backed rises carry on / fall back less) on both outcomes.
  S2 breadth       : the area's 25th-percentile and 75th-percentile prices both rose more than the city's.
                     Mechanism: a rise across cheap and dear homes is not a few sales or one segment. Sign: +.
  S3 volume        : sales count W1 -> W0 changed at least as much as the city's (not rising on thinning volume).
                     Mechanism: more sales = more buyers and less noise; thin volume = a few odd sales. Sign: +.
  S4 persistence   : the area's median also rose more than the city's in the year before (W2 -> W1).
                     Mechanism: a multi-year trend vs a one-year jump (Case-Shiller momentum). Sign: +.
  S5 spillover     : the area's W0 median is below the median of its nearest areas (up to 6 within 5 km, >= 3
                     needed) AND those neighbours rose more than the city in the year before (W2 -> W1).
                     Mechanism: endogenous gentrification (Guerrieri, Hartley & Hurst 2013). Sign: +.
  S6 rent support  : the area's ZIP asking-rent change (Zillow ZORI calendar-year average, year of T vs the year
                     before) is at least the city's (mean over ZIPs with data). Mechanism: prices backed by rents.
                     Sign: +. Only areas with ZIP rent history.
  S7 flip share    : share of W0 sales that are resales within 24 months of the previous sale of the same parcel at
                     >= 1.5x its price is >= 1.5x the city's share (and >= 2 such sales). Mechanism: renovation /
                     investor activity; may front-run (+) or overshoot and lift the median by mix (-).
                     Sign: not registered - set by the choose cut-offs, then confirmed.
  S8 new-build wave: share of W0 sales that are new (built in the sale year or the year before) is >= 3 points above
                     W1's. Mechanism: new homes lift the median by mix, not price. Sign: - on the median outcome;
                     like-for-like outcome: not registered (set by the choose cut-offs).
  Control (no verdict): "cheap" = W0 median below the median of eligible areas. Every comparison is made within
                     cheap and within dear areas and then averaged, so a signal cannot look good only because it
                     picks cheap areas (which rose more in 2021-25).
  Listing-side signals (inventory, price cuts) are NOT tested: the ZIP listing history holds 13 months only.
  Price-model residuals by area are NOT used (the price model is Philadelphia-only and uses today's condition record).

Combined rule (fixed now, scored once on confirm): "backed" = S1 and S2 and S4; "spike" = not S1 and not S4.
Compare backed vs spike risers (others left out). Sign: +.

Outcomes (relative to the city), PRIMARY (verdicts):
  O1 next-12-month change in median: W0 -> the 12 months ending T+12 (what the site would show a year later).
  O2 next-12-month like-for-like change over the same windows.
Secondary (reported, no verdicts): the same two over 24 months; a 24-month "skip" version (the 12 months after T ->
the 12 months after that), which shares no sales with anything measured at T; a same-home (repeat-sales) change,
where an area has enough resold pairs; and a "split-half" check of O1/O2: every sale is assigned to half A or B by a
hash of its id; signals and risers use only half A of W0, the outcome's starting point only half B, so the noise of
the cut-off window cannot leak into both (removes the mechanical part of "a spike falls back"). 24-month outcomes do
not exist for the 2024-12 cut-off (data end in 2026).

Test. Per city x cut-off: mean outcome of risers WITH the signal minus WITHOUT, within cheap and within dear (strata
need >= 3 each side; weights n_with*n_without/(n_with+n_without)); a cell needs >= 5 with and >= 5 without. Share of
with/without pairs (same stratum) where "with" did better. Uncertainty: resampling areas within each cell (1000
draws) and the spread between cells; the pooled effect is the plain mean over cells, its SE the LARGER of the
resampling SE and SD(cells)/sqrt(cells).

Pass rule (per signal and primary outcome, on the CONFIRM cells, 2 cut-offs x 3 cities):
  holds        : registered sign, |z| >= Bonferroni z for the 18 primary tests (8 signals x 2 outcomes + combined
                 rule x 2) at 5% two-sided (z ~ 2.99), same sign in >= 2 of 3 cities, and same sign on CHOOSE.
  suggestive   : registered sign, z >= 1.645 (one-sided 5%, uncorrected), same sign in >= 2 of 3 cities.
  contradicted : opposite sign with |z| >= 1.645.
  no evidence  : anything else (including too few cells).
  By chance alone ~0.9 of the 18 tests would reach "suggestive"; ~0.05 "holds".

Descriptive part (no prediction). At the latest complete month, for every eligible area: change in median (W1 -> W0)
= like-for-like part + mix part (median change minus like-for-like change); relative to the city. "Too few sales to
tell" = the 90% range of the area's change relative to the city (resampling its sales, 200 draws) includes 0.
Otherwise "mostly different homes" if the mix part is >= 60% of the excess change, "mostly like-for-like" if the
like-for-like part is >= 60%, else "both". Reported for the 20 biggest rises and 20 biggest falls by the site's
change in median, and for all eligible areas.

Look-ahead and other contamination, stated in advance:
  - Year built (and so the age band, the new-build flag, S1, S8 and the like-for-like measure) comes from today's
    city record; a lot sold before being rebuilt shows its later year. Philadelphia most exposed.
  - Area boundaries and centroids are today's (fixed geography; no price information).
  - Rent history is Zillow's (asking rents, ZIP level); only ZIPs Zillow covers.
  - The whole sample is one market cycle (pandemic boom, rate shock); nothing here says what happens in another.
-----------------------------------------------------------------------------------------------------------------
"""
import argparse
import csv
import hashlib
import json
import math
import os
import random
import sys
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import area_stress as AS  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/growth-why"
CITIES = ("philadelphia", "nyc", "chicago")
CHOOSE = ("2021-12", "2022-12")
CONFIRM = ("2023-12", "2024-12")
MIN_SALES = 20          # full design: per window
MIN_SALES_HALF = 12     # split-half design: per half-window
CELL_MIN = 10
FLIP_DAYS = 730
FLIP_JUMP = 1.5
NEIGH_K, NEIGH_KM, NEIGH_MIN = 6, 5.0, 3
SIGNALS = (
    # name, plain words, registered sign on O1 (median), on O2 (like-for-like); None = set by the choose cut-offs
    ("S1_like_for_like", "the rise also shows when comparing similar homes", +1, +1),
    ("S2_breadth", "cheaper and dearer homes in the area both rose more than the city", +1, +1),
    ("S3_volume", "sales count kept up with the city (not rising on thinning sales)", +1, +1),
    ("S4_persistence", "the area also beat the city the year before", +1, +1),
    ("S5_spillover", "cheaper than its neighbours, which rose the year before", +1, +1),
    ("S6_rent_support", "rents in its ZIP codes rose at least as fast as the city's", +1, +1),
    ("S7_flip_share", "many quick resales at a big mark-up (renovations / investors)", None, None),
    ("S8_new_build_wave", "a jump in the share of newly built homes sold", -1, None),
)
COMBINED = ("C_backed_vs_spike", "like-for-like AND broad AND multi-year rise, vs a one-year median-only jump", +1, +1)
PRIMARY = ("o12_median", "o12_lfl")
SECONDARY = ("o24_median", "o24_lfl", "o24skip_median", "o24skip_lfl", "o12_repeat", "o24_repeat",
             "split_o12_median", "split_o12_lfl")
N_PRIMARY_TESTS = (len(SIGNALS) + 1) * 2
Z_BONF = NormalDist().inv_cdf(1 - 0.05 / (2 * N_PRIMARY_TESTS))
Z_SUG = NormalDist().inv_cdf(0.95)


# ---- small pure helpers (tested) ----------------------------------------------------------------------------------

def mi(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def mstr(i):
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def half_of(sale_id):
    return zlib.crc32(str(sale_id).encode()) & 1


def quant(vals, q):
    v = sorted(vals)
    return AS.A.quantile(v, q) if v else None


def med(vals):
    return quant(vals, 0.5)


def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def sd(v):
    v = [x for x in v if x is not None]
    if len(v) < 2:
        return None
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def age_band(yb, sale_year):
    if not yb or yb < 1700 or yb > sale_year + 2:
        return "u"
    if yb >= sale_year - 1:
        return "new"
    if yb < 1940:
        return "pre1940"
    return "1940_79" if yb < 1980 else "1980on"


def beds_band(b, use):
    if not use or not b:
        return "u"
    return "le2" if b <= 2 else "3" if b == 3 else "4p"


def size_cuts(sample):
    """Fifths of floor area within each type, from `sample`."""
    by = defaultdict(list)
    for r in sample:
        if r["sqft"]:
            by[r["type"]].append(r["sqft"])
    return {t: [quant(v, q) for q in (0.2, 0.4, 0.6, 0.8)] for t, v in by.items() if len(v) >= 50}


def size_band(r, cuts):
    c = cuts.get(r["type"])
    if not r["sqft"] or not c:
        return "u"
    return str(sum(1 for x in c if r["sqft"] > x))


def cell_keys(r, cuts):
    return (r["type"], size_band(r, cuts), r["age"], r["bedb"]), (r["type"], r["age"]), (r["type"],)


def norms(sample):
    """Citywide median log price per cell (fine, coarse, type) over `sample`. Returns (cuts, {cell: median})."""
    cuts = size_cuts(sample)
    cells = defaultdict(list)
    for r in sample:
        for k in cell_keys(r, cuts):
            cells[k].append(r["lp"])
    return cuts, {k: med(v) for k, v in cells.items() if len(v) >= CELL_MIN or len(k) == 1}


def resid(r, nm):
    cuts, cm = nm
    for k in cell_keys(r, cuts):
        if k in cm:
            return r["lp"] - cm[k]
    return None


def summ(rs, nm=None):
    """One window's figures for a list of sales."""
    lp = [r["lp"] for r in rs]
    out = {"n": len(rs), "med": med(lp), "q25": quant(lp, 0.25), "q75": quant(lp, 0.75)}
    if nm is not None:
        res = [x for x in (resid(r, nm) for r in rs) if x is not None]
        out["res"] = med(res) if len(res) >= max(5, len(rs) // 2) else None
    known = [r for r in rs if r["age"] != "u"]
    out["new"] = sum(r["age"] == "new" for r in known) / len(known) if len(known) >= 10 else None
    out["flip"] = sum(r["flip"] for r in rs) / len(rs) if rs else None
    out["nflip"] = sum(r["flip"] for r in rs)
    sq = [math.log(r["sqft"]) for r in rs if r["sqft"]]
    out["lsqft"] = med(sq) if len(sq) >= 10 else None
    out["types"] = Counter(r["type"] for r in rs)
    return out


def d100(a, b):
    return None if a is None or b is None else (a - b) * 100


def flag_flips(rows, days=FLIP_DAYS, jump=FLIP_JUMP):
    """r['flip'] = this sale follows the same parcel's previous sale within `days` at >= jump x its price. Uses only the
    earlier sale, so it is known at the date of the sale. Co-ops (parcel = building) never flip."""
    import datetime as dt
    by = defaultdict(list)
    for r in rows:
        r["flip"] = False
        if r["parcel"] and r["type"] != "Co-op":
            by[r["parcel"]].append(r)
    for lst in by.values():
        if len(lst) < 2:
            continue
        lst.sort(key=lambda r: r["date"])
        for a, b in zip(lst, lst[1:]):
            gap = (dt.date.fromisoformat(b["date"][:10]) - dt.date.fromisoformat(a["date"][:10])).days
            if 30 <= gap <= days and a["price"] >= 10000 and b["price"] >= jump * a["price"]:
                b["flip"] = True


def stratified_diff(items, boot=0, rnd=None):
    """items: [(stratum, with_flag, outcome)]. Weighted mean over strata of mean(with) - mean(without), the share of
    same-stratum pairs where 'with' did better, and a resampling SE. None when too thin."""
    groups = defaultdict(lambda: ([], []))
    for s, f, o in items:
        if f is None or o is None:
            continue
        groups[s][0 if f else 1].append(o)
    nw = sum(len(g[0]) for g in groups.values())
    nwo = sum(len(g[1]) for g in groups.values())
    if nw < 5 or nwo < 5:
        return None

    def est(gs):
        num = den = 0.0
        for w, wo in gs:
            if len(w) < 3 or len(wo) < 3:
                continue
            wt = len(w) * len(wo) / (len(w) + len(wo))
            num += wt * (sum(w) / len(w) - sum(wo) / len(wo))
            den += wt
        return num / den if den else None
    gs = list(groups.values())
    d = est(gs)
    if d is None:
        return None
    beat = tot = 0.0
    for w, wo in gs:
        if len(w) < 3 or len(wo) < 3:
            continue
        for a in w:
            for b in wo:
                beat += 1.0 if a > b else 0.5 if a == b else 0.0
                tot += 1
    se = None
    if boot and rnd:
        draws = []
        for _ in range(boot):
            g2 = [([w[rnd.randrange(len(w))] for _ in w] if w else [], [wo[rnd.randrange(len(wo))] for _ in wo] if wo else []) for w, wo in gs]
            x = est(g2)
            if x is not None:
                draws.append(x)
        se = sd(draws)
    return {"diff": d, "se": se, "beat": beat / tot if tot else None, "n_with": nw, "n_without": nwo}


def pool(cells):
    """cells: [(city, cutoff, result)] -> pooled effect over cells (plain mean) with the larger of the two SEs."""
    cells = [(c, t, r) for c, t, r in cells if r is not None]
    if not cells:
        return None
    ds = [r["diff"] for _, _, r in cells]
    k = len(ds)
    se_b = math.sqrt(sum((r["se"] or 0) ** 2 for _, _, r in cells)) / k
    se_c = sd(ds) / math.sqrt(k) if k >= 3 else None
    se = max(se_b, se_c or 0) or None
    by_city = defaultdict(list)
    for c, _, r in cells:
        by_city[c].append(r["diff"])
    return {"diff": sum(ds) / k, "se": se, "se_resample": se_b, "se_between": se_c, "z": (sum(ds) / k) / se if se else None,
            "cells": k, "cell_diffs": {f"{c} {t}": round(r["diff"], 1) for c, t, r in cells},
            "city_mean": {c: sum(v) / len(v) for c, v in by_city.items()},
            "beat": mean([r["beat"] for _, _, r in cells]), "n_with": sum(r["n_with"] for _, _, r in cells),
            "n_without": sum(r["n_without"] for _, _, r in cells)}


def verdict(sign, conf, choose):
    """The pre-registered pass rule. sign: +1/-1 (registered or set on choose)."""
    if not conf or conf["z"] is None or not sign or conf["cells"] < 3:
        return "no evidence"
    z = conf["z"] * sign
    cities = [v for v in conf["city_mean"].values()]
    agree = sum(1 for v in cities if v * sign > 0)
    need = 2 if len(cities) >= 3 else len(cities)
    ch_ok = bool(choose and choose["diff"] * sign > 0)
    if z >= Z_BONF and agree >= need and ch_ok:
        return "holds"
    if z >= Z_SUG and agree >= need:
        return "suggestive"
    if z <= -Z_SUG:
        return "contradicted"
    return "no evidence"


def classify(excess, lfl_excess, lo, hi):
    """Descriptive 'why' of an area's change relative to the city."""
    if excess is None or lfl_excess is None:
        return "not enough data"
    if lo is not None and hi is not None and lo <= 0 <= hi:
        return "too few sales to tell"
    if excess == 0:
        return "too few sales to tell"
    mix_share = (excess - lfl_excess) / excess
    if mix_share >= 0.6:
        return "mostly different homes"
    if 1 - mix_share >= 0.6:
        return "mostly like-for-like"
    return "both"


# ---- data -------------------------------------------------------------------------------------------------------

def prepare(rows, city):
    out = [r for r in rows if r["key"] and r["price"] > 0]
    use_beds = city == "philadelphia"
    for r in out:
        r["mi"] = mi(r["month"])
        r["lp"] = math.log(r["price"])
        r["half"] = half_of(r["id"])
        r["age"] = age_band(r["yb"], int(r["date"][:4]))
        r["bedb"] = beds_band(r["beds"], use_beds)
    flag_flips(out)
    return out


def in_w(r, w):
    return w[0] <= r["mi"] <= w[1]


def windows_at(T):
    t = mi(T)
    return {"W0": (t - 11, t), "W1": (t - 23, t - 12), "W2": (t - 35, t - 24)}


def rent_change(pub, year):
    """(area ZIP asking-rent change, city change) in log points x 100 for calendar `year` vs year-1."""
    def ch(z):
        a = AS.RENT_HISTORY.get(z, {}).get("annual", {})
        return math.log(a[year] / a[year - 1]) * 100 if year in a and year - 1 in a and a[year - 1] > 0 else None
    city = mean([ch(z) for z in AS.RENT_HISTORY])
    zs = pub.get("zips") if pub else None
    area = mean([ch(z) for z in (zs or [])]) if zs else None
    return area, city


def features(by_area, city_rows, T, pub, design="full"):
    """Every eligible area's signals at T, using sales up to T only (half A of W0 in the split design)."""
    w = windows_at(T)
    keep0 = (lambda r: True) if design == "full" else (lambda r: r["half"] == 0)
    mn = MIN_SALES if design == "full" else MIN_SALES_HALF
    c0 = [r for r in city_rows if in_w(r, w["W0"]) and keep0(r)]
    c1 = [r for r in city_rows if in_w(r, w["W1"])]
    c2 = [r for r in city_rows if in_w(r, w["W2"])]
    nm = norms(c0 + c1)
    C0, C1, C2 = summ(c0, nm), summ(c1, nm), summ(c2)
    city = {"med": d100(C0["med"], C1["med"]), "res": d100(C0["res"], C1["res"]), "q25": d100(C0["q25"], C1["q25"]),
            "q75": d100(C0["q75"], C1["q75"]), "prior": d100(C1["med"], C2["med"]), "vol": math.log(C0["n"] / C1["n"]) * 100,
            "flip": C0["flip"]}
    rent_city = rent_change(None, int(T[:4]))[1]
    areas = {}
    for k, g in by_area.items():
        s0 = summ([r for r in g if in_w(r, w["W0"]) and keep0(r)], nm)
        s1 = summ([r for r in g if in_w(r, w["W1"])], nm)
        if s0["n"] < mn or s1["n"] < mn:
            continue
        s2 = summ([r for r in g if in_w(r, w["W2"])])
        em = d100(s0["med"], s1["med"]) - city["med"]
        lfl = d100(s0["res"], s1["res"])
        lfl = None if lfl is None or city["res"] is None else lfl - city["res"]
        prior = d100(s1["med"], s2["med"]) - city["prior"] if s2["n"] >= mn else None
        rent_a = rent_change((pub or {}).get(k), int(T[:4]))[0]
        p = (pub or {}).get(k) or {}
        if p.get("lat") is not None:
            ctr = (p["lat"], p["lon"])
        else:
            pts = [(r["lat"], r["lon"]) for r in g if r["lat"] is not None and r["mi"] <= w["W0"][1]]
            ctr = (med([a for a, _ in pts]), med([b for _, b in pts])) if pts else None
        areas[k] = {
            "key": k, "name": p.get("name") or k, "n0": s0["n"], "n1": s1["n"], "med0": s0["med"], "em": em, "lfl": lfl,
            "prior": prior, "ctr": ctr,
            "S1_like_for_like": None if lfl is None or em <= 0 else (lfl > 0 and lfl >= 0.5 * em),
            "S2_breadth": (d100(s0["q25"], s1["q25"]) - city["q25"] > 0) and (d100(s0["q75"], s1["q75"]) - city["q75"] > 0),
            "S3_volume": math.log(s0["n"] / s1["n"]) * 100 - city["vol"] >= 0,
            "S4_persistence": None if prior is None else prior > 0,
            "S6_rent_support": None if rent_a is None or rent_city is None else rent_a - rent_city >= 0,
            "S7_flip_share": None if not city["flip"] else (s0["flip"] >= FLIP_JUMP * city["flip"] and s0["nflip"] >= 2),
            "S8_new_build_wave": None if s0["new"] is None or s1["new"] is None else s0["new"] - s1["new"] >= 0.03,
            "rent_ex": None if rent_a is None or rent_city is None else rent_a - rent_city,
            "flip0": s0["flip"], "new0": s0["new"], "new1": s1["new"],
        }
    # spillover and level
    meds = sorted(a["med0"] for a in areas.values())
    cm = med(meds)
    for a in areas.values():
        a["cheap"] = a["med0"] < cm
        a["S5_spillover"] = None
        if not a["ctr"] or a["ctr"][0] is None:
            continue
        near = sorted(((AS.A.km(a["ctr"], b["ctr"]), b) for b in areas.values() if b is not a and b["ctr"] and b["ctr"][0] is not None), key=lambda x: x[0])
        near = [b for d, b in near if d <= NEIGH_KM][:NEIGH_K]
        nb = [b for b in near if b["prior"] is not None]
        if len(near) >= NEIGH_MIN and len(nb) >= NEIGH_MIN:
            a["S5_spillover"] = a["med0"] < med([b["med0"] for b in near]) and mean([b["prior"] for b in nb]) > 0
    a_list = [a for a in areas.values()]
    cut = quant([a["em"] for a in a_list], 2 / 3) if a_list else None
    for a in a_list:
        a["riser"] = a["em"] >= cut
        s1, s2, s4 = a["S1_like_for_like"], a["S2_breadth"], a["S4_persistence"]
        a["C_backed_vs_spike"] = True if (s1 and s2 and s4) else False if (s1 is False and s4 is False) else None
    return areas, city


def outcome_windows(T, h, skip=False):
    t = mi(T)
    if skip:
        return (t + 1, t + 12), (t + 13, t + 24)
    return (t - 11, t), (t + h - 11, t + h)


def outcomes(by_area, city_rows, base_w, fut_w, base_keep=None, mn=MIN_SALES):
    """Per area: (median change, like-for-like change) from base_w to fut_w, relative to the city."""
    bk = base_keep or (lambda r: True)
    cb = [r for r in city_rows if in_w(r, base_w) and bk(r)]
    cf = [r for r in city_rows if in_w(r, fut_w)]
    nm = norms(cb + cf)
    CB, CF = summ(cb, nm), summ(cf, nm)
    cmed, cres = d100(CF["med"], CB["med"]), d100(CF["res"], CB["res"])
    med_o, lfl_o = {}, {}
    for k, g in by_area.items():
        b = [r for r in g if in_w(r, base_w) and bk(r)]
        f = [r for r in g if in_w(r, fut_w)]
        if len(b) < mn or len(f) < mn:
            continue
        sb, sf = summ(b, nm), summ(f, nm)
        med_o[k] = d100(sf["med"], sb["med"]) - cmed
        x = d100(sf["res"], sb["res"])
        if x is not None and cres is not None:
            lfl_o[k] = x - cres
    return med_o, lfl_o, {"median": cmed, "lfl": cres}


def repeat_outcome(rows, T, h):
    """Same-home change (audit's repeat_change_by_area) over h months after T, relative to the city, in log x 100."""
    rep, city = AS.repeat_change_by_area(rows, AS.A.shift(T, h), h // 12)
    if city is None:
        return {}
    lc = math.log(1 + city / 100) * 100
    return {k: math.log(1 + v / 100) * 100 - lc for k, v in rep.items() if v is not None}


# ---- the analysis -----------------------------------------------------------------------------------------------

def signal_names():
    return [s[0] for s in SIGNALS] + [COMBINED[0]]


def compare_cell(areas, oc, name, boot, rnd):
    items = [("cheap" if a["cheap"] else "dear", a[name], oc.get(k)) for k, a in areas.items() if a["riser"]]
    return stratified_diff(items, boot, rnd)


def run_city(city, args, log):
    t0 = time.time()
    rows = prepare(AS.load_rows(args.store, city), city)
    AS.RENT_HISTORY.clear()
    AS.RENT_HISTORY.update(AS.load_rent_history(city))
    pub_path = Path(args.data) / city / "areas.json"
    pub = {a["key"]: a for a in json.load(open(pub_path, encoding="utf-8"))["areas"]} if pub_path.exists() else {}
    through = AS.complete_through(rows)
    by_area = defaultdict(list)
    for r in rows:
        by_area[r["key"]].append(r)
    log(f"  {city}: {len(rows):,} sales with an area, through {through}, rent ZIPs {len(AS.RENT_HISTORY)}")
    rnd = random.Random(20261126)
    res = {"through": through, "cutoffs": {}}
    tmax = mi(through)
    for T in CHOOSE + CONFIRM:
        if mi(T) + 12 > tmax:
            continue
        cr = {}
        areas, cfig = features(by_area, rows, T, pub, "full")
        areas_split, _ = features(by_area, rows, T, pub, "split")
        risers = [a for a in areas.values() if a["riser"]]
        cr["areas"], cr["risers"] = len(areas), len(risers)
        cr["city_past"] = {k: AS.r1(v) for k, v in cfig.items()}
        cr["prevalence"] = {n: {"yes": sum(1 for a in risers if a.get(n) is True), "no": sum(1 for a in risers if a.get(n) is False),
                                "unknown": sum(1 for a in risers if a.get(n) is None),
                                "yes_cheap_share": AS.r1(mean([1.0 if a["cheap"] else 0.0 for a in risers if a.get(n) is True]), 2)}
                            for n in signal_names()}
        cr["riser_cheap_share"] = AS.r1(mean([1.0 if a["cheap"] else 0.0 for a in risers]), 2)
        ocs = {}
        for h in (12, 24):
            if mi(T) + h > tmax:
                continue
            bw, fw = outcome_windows(T, h)
            ocs[f"o{h}_median"], ocs[f"o{h}_lfl"], _ = outcomes(by_area, rows, bw, fw)
            ocs[f"o{h}_repeat"] = repeat_outcome(rows, T, h)
            if h == 24:
                bw, fw = outcome_windows(T, h, skip=True)
                ocs["o24skip_median"], ocs["o24skip_lfl"], _ = outcomes(by_area, rows, bw, fw)
            if h == 12:
                bw, fw = outcome_windows(T, 12)
                ocs["split_o12_median"], ocs["split_o12_lfl"], _ = outcomes(by_area, rows, bw, fw, base_keep=lambda r: r["half"] == 1, mn=MIN_SALES_HALF)
        # survivorship: risers that drop out of an outcome
        cr["riser_outcome_missing"] = {o: sum(1 for a in risers if a["key"] not in v) for o, v in ocs.items()}
        # context: reversion of risers vs everyone else (naive, full sample)
        cr["reversion_o12_median"] = {"risers": AS.r1(mean([ocs["o12_median"].get(a["key"]) for a in risers])),
                                      "others": AS.r1(mean([ocs["o12_median"].get(k) for k, a in areas.items() if not a["riser"]]))}
        cr["reversion_o12_lfl"] = {"risers": AS.r1(mean([ocs["o12_lfl"].get(a["key"]) for a in risers])),
                                   "others": AS.r1(mean([ocs["o12_lfl"].get(k) for k, a in areas.items() if not a["riser"]]))}
        cr["tests"] = {}
        for n in signal_names():
            cr["tests"][n] = {}
            for o, oc in ocs.items():
                src = areas_split if o.startswith("split_") else areas
                cr["tests"][n][o] = compare_cell(src, oc, n, args.boot, rnd)
        cr["control_cheap"] = {o: stratified_diff([("all", a["cheap"], oc.get(k)) for k, a in areas.items() if a["riser"]], args.boot, rnd)
                               for o, oc in ocs.items() if o in PRIMARY}
        res["cutoffs"][T] = cr
        log(f"    {T}: {len(areas)} areas, {len(risers)} risers")
    res["why_now"] = why_now(by_area, rows, through, pub, args.boot_desc, rnd)
    log(f"    done in {time.time() - t0:.0f}s")
    return res


def why_now(by_area, rows, through, pub, boots, rnd):
    """Descriptive decomposition at the latest complete month."""
    w = windows_at(through)
    c0 = [r for r in rows if in_w(r, w["W0"])]
    c1 = [r for r in rows if in_w(r, w["W1"])]
    nm = norms(c0 + c1)
    C0, C1 = summ(c0, nm), summ(c1, nm)
    city_tot, city_lfl = d100(C0["med"], C1["med"]), d100(C0["res"], C1["res"])
    out = []
    for k, g in by_area.items():
        a0 = [r for r in g if in_w(r, w["W0"])]
        a1 = [r for r in g if in_w(r, w["W1"])]
        if len(a0) < MIN_SALES or len(a1) < MIN_SALES:
            continue
        s0, s1 = summ(a0, nm), summ(a1, nm)
        tot, lfl = d100(s0["med"], s1["med"]), d100(s0["res"], s1["res"])
        ex = tot - city_tot
        lex = None if lfl is None else lfl - city_lfl
        draws = []
        r0 = [r["lp"] for r in a0]
        r1_ = [r["lp"] for r in a1]
        for _ in range(boots):
            m0 = med([r0[rnd.randrange(len(r0))] for _ in r0])
            m1 = med([r1_[rnd.randrange(len(r1_))] for _ in r1_])
            draws.append((m0 - m1) * 100 - city_tot)
        draws.sort()
        lo = draws[int(0.05 * (len(draws) - 1))] if draws else None
        hi = draws[int(0.95 * (len(draws) - 1))] if draws else None
        t0, t1 = s0["types"], s1["types"]
        top_shift = max(((t, t0[t] / s0["n"] - t1[t] / s1["n"]) for t in set(t0) | set(t1)), key=lambda x: abs(x[1]))
        p = pub.get(k) or {}
        out.append({
            "key": k, "name": p.get("name") or k, "group": p.get("group") or "", "sales_now": s0["n"], "sales_before": s1["n"],
            "median_change_pct": AS.r1((math.exp(tot / 100) - 1) * 100), "site_growth": p.get("priceGrowth1"),
            "site_method": p.get("growthMethod"), "excess": AS.r1(ex), "lfl_excess": AS.r1(lex),
            "mix_excess": AS.r1(None if lex is None else ex - lex), "excess_90": (AS.r1(lo), AS.r1(hi)),
            "why": classify(ex, lex, lo, hi),
            "new_share_change": AS.r1(None if s0["new"] is None or s1["new"] is None else (s0["new"] - s1["new"]) * 100),
            "size_change": AS.r1(d100(s0["lsqft"], s1["lsqft"])), "flip_share_now": AS.r1((s0["flip"] or 0) * 100),
            "type_shift": (top_shift[0], AS.r1(top_shift[1] * 100)),
        })
    out.sort(key=lambda a: -a["median_change_pct"])
    summary = {}
    for label, sel in (("top20_rises", out[:20]), ("top20_falls", out[-20:]), ("all", out),
                       ("top20_rises_40plus", [a for a in out if a["sales_now"] >= 40][:20])):
        summary[label] = dict(Counter(a["why"] for a in sel))
    return {"through": through, "city_median_change": AS.r1(city_tot), "city_lfl_change": AS.r1(city_lfl), "areas": out, "summary": summary}


# ---- pooling, verdicts, report ------------------------------------------------------------------------------------

def phase_cells(res, cutoffs, name, o):
    cells = []
    for city, r in res.items():
        for T in cutoffs:
            cr = r["cutoffs"].get(T)
            if cr:
                cells.append((city, T, cr["tests"][name].get(o)))
    return cells


def summarise(res):
    table = {}
    for name, plain, s_med, s_lfl in list(SIGNALS) + [COMBINED]:
        row = {"plain": plain}
        for o in PRIMARY + SECONDARY:
            ch = pool(phase_cells(res, CHOOSE, name, o))
            cf = pool(phase_cells(res, CONFIRM, name, o))
            reg = s_med if o.endswith("median") else s_lfl if o.endswith("lfl") else None
            sign = reg if reg is not None else (1 if ch and ch["diff"] > 0 else -1 if ch else None)
            ent = {"choose": ch, "confirm": cf, "sign_used": sign, "sign_registered": reg}
            if o in PRIMARY:
                ent["verdict"] = verdict(sign, cf, ch)
                ent["choose_verdict"] = verdict(sign, ch, ch) if reg is not None else "(sign set here)"
                if cf and cf["se"]:
                    ent["detectable_80pct_power"] = {"nominal_5pct": round((1.96 + 0.84) * cf["se"], 1),
                                                     "bonferroni": round((Z_BONF + 0.84) * cf["se"], 1)}
            row[o] = ent
        table[name] = row
    return table


def fmt(p):
    if not p:
        return "n/a"
    return f"{p['diff']:+.1f} (+-{1.645 * p['se']:.1f}, z {p['z']:+.1f}, {p['cells']} cells, with>without {p['beat']:.2f})" if p["se"] else f"{p['diff']:+.1f}"


def report(res, table):
    L = []
    p = L.append
    p("GROWTH WHY - does the reason behind an area's price rise predict what happens next?")
    p(f"primary tests: {N_PRIMARY_TESTS}; Bonferroni z {Z_BONF:.2f}; suggestive z {Z_SUG:.2f}. Effects in points (log x 100) "
      "relative to the city, risers WITH minus WITHOUT the signal, within cheap/dear. Range = 90%.")
    p("")
    for name, row in table.items():
        p(f"## {name}: {row['plain']}")
        for o in PRIMARY:
            e = row[o]
            p(f"   {o:16s} sign {e['sign_used']} (registered {e['sign_registered']})  CHOOSE {fmt(e['choose'])}")
            p(f"   {'':16s} CONFIRM {fmt(e['confirm'])}  -> {e['verdict'].upper()}   detectable {e.get('detectable_80pct_power')}")
            if e["confirm"]:
                p(f"   {'':16s} confirm cells {e['confirm']['cell_diffs']}")
        for o in SECONDARY:
            e = row[o]
            p(f"   {o:16s} choose {fmt(e['choose'])} | confirm {fmt(e['confirm'])}")
        p("")
    for city, r in res.items():
        p(f"=== {city} (through {r['through']}) ===")
        for T, cr in r["cutoffs"].items():
            p(f"-- {T} ({'CHOOSE' if T in CHOOSE else 'CONFIRM'}): {cr['areas']} areas, {cr['risers']} risers (cheap share {cr['riser_cheap_share']}); city past {cr['city_past']}")
            p(f"   reversion o12 median {cr['reversion_o12_median']} lfl {cr['reversion_o12_lfl']}; risers missing outcome {cr['riser_outcome_missing']}")
            p("   prevalence among risers: " + "; ".join(f"{n.split('_')[0]} {v['yes']}/{v['no']}/{v['unknown']} (cheap {v['yes_cheap_share']})" for n, v in cr["prevalence"].items()))
            for o in PRIMARY:
                p(f"   {o}: " + "; ".join(f"{n.split('_')[0]} " + (f"{t[o]['diff']:+.1f}({t[o]['n_with']}/{t[o]['n_without']})" if t.get(o) else "-") for n, t in cr["tests"].items()))
            p(f"   control cheap vs dear among risers: " + "; ".join(f"{o} {v['diff']:+.1f}" if v else f"{o} -" for o, v in cr["control_cheap"].items()))
        wn = r["why_now"]
        p(f"-- why now (through {wn['through']}; city median {wn['city_median_change']}, like-for-like {wn['city_lfl_change']}): {wn['summary']}")
        for lab, sel in (("rises", wn["areas"][:20]), ("falls", wn["areas"][-20:][::-1])):
            p(f"   biggest {lab}:")
            for a in sel:
                p(f"     {a['name'][:28]:28s} {a['median_change_pct']:+6.1f}% n {a['sales_before']}->{a['sales_now']} vs city {a['excess']:+.1f} = lfl {a['lfl_excess']} + mix {a['mix_excess']} "
                  f"range {a['excess_90']} -> {a['why']} | new {a['new_share_change']} size {a['size_change']} flips {a['flip_share_now']}% type {a['type_shift']} site {a['site_growth']} ({a['site_method']})")
        p("")
    return "\n".join(L)


def prereg_text():
    doc = __doc__
    block = doc[doc.index("PRE-REGISTRATION"):]
    return block + f"\nsha256 of this block: {hashlib.sha256(block.encode()).hexdigest()}\n"


def write_prereg(out):
    path = os.path.join(out, "preregistration.txt")
    text = prereg_text()
    if os.path.exists(path):
        old = open(path, encoding="utf-8").read()
        if text in old:
            return path, False
        with open(path, "a", encoding="utf-8") as f:   # never silently replace an earlier registration
            f.write(f"\n\n=== AMENDED {time.strftime('%Y-%m-%d %H:%M:%S')} (the text above was the earlier version) ===\n" + text)
        return path, True
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"written {time.strftime('%Y-%m-%d %H:%M:%S')}, before any forward outcome was computed\n\n" + text)
    return path, True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", choices=CITIES, action="append")
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--data", default=str(ROOT / "web" / "public" / "data"))
    ap.add_argument("--boot", type=int, default=1000, help="resamples per comparison")
    ap.add_argument("--boot-desc", type=int, default=200, help="resamples per area for the 'why now' ranges")
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--prereg-only", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    log = lambda s: print(s, flush=True)  # noqa: E731
    path, wrote = write_prereg(args.out)
    log(f"pre-registration: {path} ({'written' if wrote else 'unchanged'})")
    if args.prereg_only:
        return
    res = {}
    for city in args.city or CITIES:
        res[city] = run_city(city, args, log)
    table = summarise(res)
    with open(os.path.join(args.out, "growth_why.json"), "w", encoding="utf-8") as f:
        json.dump({"table": table, "cities": res}, f, indent=1, default=str)
    with open(os.path.join(args.out, "growth_why.txt"), "w", encoding="utf-8") as f:
        f.write(report(res, table))
    with open(os.path.join(args.out, "movers_why.csv"), "w", newline="", encoding="utf-8") as f:
        cols = ["city", "name", "group", "sales_before", "sales_now", "median_change_pct", "excess", "lfl_excess", "mix_excess",
                "excess_90", "why", "new_share_change", "size_change", "flip_share_now", "type_shift", "site_growth", "site_method"]
        wr = csv.writer(f)
        wr.writerow(cols)
        for city, r in res.items():
            for a in r["why_now"]["areas"]:
                wr.writerow([city] + [a[c] for c in cols[1:]])
    log(f"wrote {args.out}/growth_why.json, growth_why.txt, movers_why.csv")


if __name__ == "__main__":
    main()
