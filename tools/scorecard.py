#!/usr/bin/env python3
"""Live test of the site's figures: freeze what the site says today, then grade it against sales that have not
happened yet.

Every earlier test of the site's analytics used past sales, and the methods were revised against the same data, so
those held-out samples are no longer truly unseen. This is the forward test: a dated, immutable snapshot of the
published figures, a scoring rule written down before any outcome exists, and a scorer that applies the rule
mechanically once the horizon has passed.

    python3 tools/scorecard.py snapshot                          # freeze today's figures (refuses to overwrite)
    python3 tools/scorecard.py score --snapshot 2026-11-28 --asof 2027-05-28
    python3 tools/scorecard.py score --snapshot 2026-11-28 --asof 2027-01-15 --preliminary   # printed, never saved
    python3 tools/scorecard.py dry-run --out /tmp/x              # end-to-end check on a synthetic past snapshot

Options: --out DIR (default /home/node/.devstate/realist-scorecard, outside the repo so it survives rebuilds),
--data DIR (built site data, default web/public/data), --store DIR (raw store, default store/), --horizon 6|12 (score
one horizon; default every horizon that is due), --zhvi FILE (snapshot only: Zillow ZHVI by ZIP for the three cities,
default analysis/combined-signals/raw/zhvi_zip_3cities.csv.gz; "none", or a missing file, skips the ZIP price figures).

Layout under --out
    <date>/snapshot.json        the frozen figures (read-only file); carries the SHA-256 of preregistration.txt and
                                of itself (hash of the canonical JSON without the "hash" block)
    <date>/snapshot.sha256      file hashes of both (`sha256sum -c snapshot.sha256`) and the content hash
    <date>/preregistration.txt  the scoring rule, in plain words, written at snapshot time (read-only file)
    <date>/results/score-<6|12>m-asof-<date>.json and .txt   one graded run (never overwritten)

What the snapshot holds (only the site's own figures and public-record keys)
    Every city: each area's key, tier (the earlier five groups S-D, ported line for line from web/src/lib/grades.ts
    areaStandings as it was when the snapshot was frozen on 1 Dec 2026; the site now shows fifths), the three
    tier parts (percentiles of 5-year change shrunk by its weight, homes sold / active market, rent yield), the 5-year
    change with its 8-in-10 range and weight (graded or greyed), and the 1-year change with its range.
    Philadelphia: each current listing's normalised address key (house number, street, unit, ZIP), the city parcel
    number when the address names exactly one parcel in the store's records, its area, asking price, first-seen date,
    the estimate (kind, value, 8-in-10 range, in / under / over position, % gap, or why it is withheld); the model's
    stated typical error and range coverage by price band; the photo findings marked clear, with their sizes; the
    hashes of the engine files and of the built data files read.
    Signals (rule version 2), per city: each area's buyer-attention figure as published (buyerAttention, the
    sales-weighted 3-month demand figure, and buyerCompetition high / typical / low), its two main ZIPs, and its price
    level (median12, with its fifth within the city). Per ZIP: the 3-month buyer-attention figure from the store's
    <city>_attention lookup and its month; with a ZHVI file, the latest ZHVI value and month (price level) and the
    12-month momentum 100 * (P(m) / P(m - 12) - 1), for the city's ZIPs (Zillow State + City). The ZHVI file's hash is
    kept so the scorer can use the same vintage's ZIP set.
    Never: photos, photo links, listing URLs, publisher addresses as printed, descriptions, or listing-site names.

The no-peeking rule
    `score` refuses to run for a horizon before its date (snapshot date + 6 or 12 months) unless --preliminary is
    given; preliminary output is labelled and printed only, never written. Records lag (deeds take weeks to appear),
    so a run in the 90 days after the horizon is a "first read" and the run from horizon + 90 days is the "final" one;
    both are saved and labelled. --asof may not be later than today. Before scoring, the snapshot's and the
    preregistration's hashes are checked; a changed file is refused.

Signal questions (fixed in rule version 2; recorded now, scored by a later scorer version, 12 months only)
    Outcome per ZIP: 100 * [ln P(m + 12) - ln P(m)], P = Zillow ZHVI, m = the latest ZHVI month recorded in the
    snapshot; city ZIPs = Zillow State + City, and only ZIPs with the signal and the outcome. Per area: the change in
    the 12-month median sale price, the 12 months after the snapshot month vs the 12 ending with it (>= 20 sales in each).
    Measure, within each city: mean outcome of the top fifth by the signal minus the bottom fifth (percentile rank,
    ties sharing their average rank: above 0.8 vs at or below 0.2), in points; pooled = the mean of the city gaps (each
    city equal weight); 95% interval by resampling ZIPs (areas) within city, 2,000 draws. A city needs >= 10 ZIPs
    (areas) with signal and outcome. Held: pooled gap above 0 with the interval's lower end above 0. Did not hold:
    pooled gap at or below 0. Otherwise too noisy to say. One year is weak evidence either way.
    Q6 buyer attention: signal = the recorded 3-month figure, re-ranked within the ZIPs that have an outcome (per area:
       the published high vs low). Expected from the pre-registered test (analysis/buyer-attention, 2022-2025): a gap
       of about +2 to +4 points.
    Q7 momentum: signal = 12-month ZHVI momentum. Expected positive (the same test's baseline: about +3.4 points).
    Q8 price level ("cheap areas catch up"): signal = minus the latest ZHVI value (per area: minus median12), so a
       positive gap means cheaper ZIPs (areas) rose more.

Making it automatic (needs a scheduled job; workflow files are not edited here)
    A workflow would run, after its normal harvest:
        python3 tools/scorecard.py snapshot --out <dir>            # e.g. once a month, or once only
        python3 tools/scorecard.py score --snapshot <date> --asof <today> --out <dir>   # daily; does nothing early
    `score` exits 0 with "not due" before a horizon, so it can run every day. The snapshot directory must outlive the
    runner: commit it to the data branch (e.g. scorecard/<date>/) or keep it in a long-lived cache/artifact. It holds
    no photos, links, descriptions, publisher names or demographic data, so it suits a public branch; the only
    public-record identifiers are parcel numbers and normalised street addresses of homes that were for sale, which
    are already public (city records and the listings themselves). If even that is unwanted on a public branch, the
    listing keys could be replaced by salted hashes kept privately, at the cost of the result being checkable only by
    the key holder.

Standard library only.
"""
import argparse
import bisect
import datetime as dt
import hashlib
import json
import math
import os
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import area_stress as AS  # noqa: E402
import combined_signals as CS  # noqa: E402
from engine import analytics as A  # noqa: E402
from engine.listing_analysis import normalize_address  # noqa: E402

OUT = "/home/node/.devstate/realist-scorecard"
DATA = ROOT / "web" / "public" / "data"
STORE = ROOT / "store"
RESULTS = "/home/node/.devstate/realist-training/results"   # private sold-home set, used by the dry run only
# Zillow ZHVI by ZIP for the three cities (optional; a snapshot without it records no ZIP price figures)
ZHVI = "/home/node/.devstate/realist-training/analysis/combined-signals/raw/zhvi_zip_3cities.csv.gz"
CITIES = ("philadelphia", "nyc", "chicago")
LISTING_CITY = "philadelphia"
FORMAT = 1

# ---- the rule's parameters (frozen into each snapshot; `score` reads them from the snapshot, never from here) ------

RULE = {
    "version": 2,                   # 2: adds the signal questions Q6-Q8 (recorded; scored by a later scorer version)
    "horizons": [6, 12],
    "finalLagDays": 90,             # a run from horizon + 90 days is final; earlier (from the horizon) a first read
    "bootDraws": 2000, "seed": 20261128, "ci": 0.95,
    # listings (Philadelphia)
    "minSold": 30,                  # fewest sold snapshot listings for a verdict on Q1-Q3
    "rangeTarget": 80.0,            # "8 in 10 similar homes sold between"
    "saleAskBounds": [0.4, 2.5],    # a matched sale outside 40%-250% of the asking price is taken as another deed
    "slopeMeaningful": 0.25,        # Q3: an upper bound at or above this is too noisy to clear the estimate
    # areas (all cities, 12 months)
    "tierMinAreas": 30,             # fewest S/A and fewest C/D areas with an outcome, pooled over cities
    "tierExpected": {"repeatShare": 61.1, "repeatShareCI": [55.9, 65.8], "repeatGap": 2.9,
                     "medianShare": 50.7, "medianShareCI": [47.2, 53.6]},
    "repeatMinPairs": 30, "repeatMinHalf": 10, "medianMinN": 20,
    "growthMinAreas": 15,           # fewest graded and fewest greyed areas with a re-measured 5-year change
    "growthSure": 0.7,              # web/src/lib/grades.ts GROWTH_SURE
    # signals (Q6-Q8, 12 months): top fifth minus bottom fifth of next-12-month growth, within city
    "signalFifth": 0.2, "signalMinZips": 10, "signalHorizon": 12,
    "signalExpected": {"attentionGap": [2.0, 4.0], "momentumGap": 3.4},
}


def signals_text(rule):
    """The Q6-Q8 paragraph of the preregistration (rule version 2 on); empty for an older rule."""
    if "signalFifth" not in rule:
        return ""
    return f"""Q6-Q8 SIGNALS (12 months; recorded now, scored by a later scorer version under exactly this rule). Outcome per ZIP:
  100 * [ln P(m + 12) - ln P(m)], P = Zillow ZHVI, m = the latest ZHVI month recorded in the snapshot, over the
  city's ZIPs (Zillow State + City) with the signal and the outcome; per area: the change in the 12-month median sale
  price, the 12 months after the snapshot month vs the 12 ending with it (>= {rule['medianMinN']} sales in each).
  Measure within each city: mean outcome of the top fifth by the signal minus the bottom fifth (percentile rank above
  {1 - rule['signalFifth']:.1f} vs at or below {rule['signalFifth']:.1f}, ties sharing their average rank), in points; pooled = the mean of the
  city gaps; 95% interval by resampling ZIPs (areas) within city. A city needs >= {rule['signalMinZips']} ZIPs (areas). Held: pooled
  gap above 0 and the interval's lower end above 0. Did not hold: pooled gap at or below 0. Otherwise too noisy.
  Q6 buyer attention (recorded 3-month figure, re-ranked within the ZIPs with an outcome; per area the published high
  vs low). Expected: about +{rule['signalExpected']['attentionGap'][0]:g} to +{rule['signalExpected']['attentionGap'][1]:g} points (pre-registered test, 2022-2025).
  Q7 12-month ZHVI momentum. Expected positive (about +{rule['signalExpected']['momentumGap']:g} points in the same test).
  Q8 price level: signal = minus the latest ZHVI value (per area minus the 12-month median), so a positive gap means
  the cheaper ZIPs (areas) rose more.

"""


def preregistration_text(rule, snap_date, stated_error):
    signals = signals_text(rule)
    h6, h12 = add_months(snap_date, 6), add_months(snap_date, 12)
    lag = rule["finalLagDays"]
    e = rule["tierExpected"]
    return f"""REALIST LIVE TEST - SCORING RULE (preregistered {snap_date}, rule version {rule['version']})

Written when the snapshot was taken, before any of the sales it will be graded on had happened. The scorer
(tools/scorecard.py score) applies it mechanically, with the parameters frozen in snapshot.json.

WHEN
  Horizons: 6 months ({h6}) and 12 months ({h12}) after the snapshot date. A horizon cannot be scored before its
  date except as a labelled preliminary look that is never saved or published. Deeds appear weeks after a sale, so a
  run in the {lag} days after a horizon is a "first read"; the run on or after horizon + {lag} days is final. Both are
  saved and shown; the final one is the verdict. Results are published whichever way they come out.
  Q1-Q3 are graded at both horizons (the 12-month verdict, with more sales, is the main one); Q4-Q5 at 12 months.
  Five questions are asked, so about one "did not hold" in five runs could come from chance alone even if every
  figure were right; each verdict is shown with its interval so the reader can see how close it was.

WHAT COUNTS AS A SALE (Q1-Q3)
  A snapshot listing (Philadelphia) "sold" when the city's records hold a sale of the same parcel (or, with no parcel
  number, the same normalised house number, street, unit and ZIP) dated after {snap_date} and on or before the
  horizon. The first such sale counts. A matched sale under {int(rule['saleAskBounds'][0] * 100)}% or over
  {int(rule['saleAskBounds'][1] * 100)}% of the asking price is taken to be a different deed and left out (counted).
  Only estimates the site showed against the asking price (an in / under / over position) are graded. No adjustment
  is made for price moves after the snapshot: the site's estimate assumes none, so the test does not add any.

Q1 ESTIMATE RANGES. Of graded listings that sold, the share selling inside the stated 8-in-10 range.
  Held: the 95% Wilson interval of that share contains 80%. Did not hold: it does not (below = ranges too narrow,
  above = too wide). Too few to say: under {rule['minSold']} sales. Why not a fixed 75-85% band: with 30-100 sales a
  range that truly holds 8 in 10 lands outside 75-85% often by chance; the interval rule passes such a range 95% of
  the time. The exact band is printed with each result (67-93% at 30 sales, 70-90% at 50, 73-87% at 100,
  74-86% at 150).

Q2 ESTIMATE ACCURACY. Typical miss: median of |sale / estimate - 1| over graded listings that sold, with a 95%
  bootstrap interval. Stated figure: {stated_error}%. Held: the interval's lower end is at or below {stated_error}%
  (not clearly worse than stated). Did not hold: lower end above it. Too few: under {rule['minSold']} sales.
  Benchmark, always reported beside it: the same miss for the asking price, and the share of homes where the
  estimate was closer to the sale than the asking price. Expected beforehand: the asking price is closer for most.

Q3 "BELOW ESTIMATE IS NOT A BARGAIN". Slope of log(sale / asking) on log(estimate / asking) over graded sold
  listings, 95% bootstrap interval. The site says the gap does not predict a better deal (slope near 0).
  Held: interval contains 0 and its upper end is under {rule['slopeMeaningful']}. Did not hold: lower end above 0
  (homes asked under their estimate did sell further above asking). Too noisy to say: contains 0 but upper end at or
  above {rule['slopeMeaningful']}. Too few: under {rule['minSold']} sales.

Q4 TIERS (12 months only; all three cities pooled). Same-home price change: each area's repeat-sales change from the
  12 months ending with the snapshot month to the 12 months after it, minus the city's (areas with >= {rule['repeatMinPairs']}
  resold pairs and >= {rule['repeatMinHalf']} in each year). Measure: share of (S or A area, C or D area) pairs in the
  same city where the S/A area rose more, pooled; 95% interval by resampling areas. Expected from past tests
  (meta-null audit, 14 city-years): {e['repeatShare']}% ({e['repeatShareCI'][0]}-{e['repeatShareCI'][1]}),
  S/A about {e['repeatGap']} points a year faster. Held: interval's lower end above 50%. Did not hold (counts
  against the tier): share at or below 50%. Otherwise too noisy to say. Too few: under {rule['tierMinAreas']} S/A
  or C/D areas with an outcome. One year is weak evidence: past single city-years ranged 28% to 88%.
  Q4b same measure on each area's median sale price (>= {rule['medianMinN']} sales in each year). The site says this
  is a coin flip (past {e['medianShare']}%, {e['medianShareCI'][0]}-{e['medianShareCI'][1]}). Held: interval
  contains 50%. Did not hold: it does not (the direction is reported).

Q5 GREYED 5-YEAR FIGURES (12 months only). Each area's 5-year change is measured again 12 months later from wholly
  different sales (the windows move on a year), the way the site builds it. Its newest 12 months then start after
  the snapshot's figures end; a few of those months fall before the snapshot date, but no published figure used
  them. Repeatability: median of |new - old|, in percentage points.
  Graded = weight >= {rule['growthSure']} (shown in colour), greyed = below. Held: greyed minus graded is above 0
  with its 95% interval's lower end above 0 (the greyed figures really are the less repeatable). Did not hold:
  the difference is at or below 0. Otherwise too noisy. Too few: under {rule['growthMinAreas']} areas in either group.

{signals}Nothing else is a primary question. Anything else in a report is description, not a verdict.
"""


# ---- small helpers ------------------------------------------------------------------------------------------------

def add_months(date, n):
    y, m = int(date[:4]), int(date[5:7]) - 1 + n
    y, m = y + m // 12, m % 12 + 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return f"{y:04d}-{m:02d}-{min(int(date[8:10]), last):02d}"


def add_days(date, n):
    return (dt.date.fromisoformat(date) + dt.timedelta(days=n)).isoformat()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def snapshot_hash(snap):
    return sha256_bytes(canonical({k: v for k, v in snap.items() if k != "hash"}))


def files_hash(paths, base):
    h = hashlib.sha256()
    n = 0
    for p in sorted(paths):
        h.update(str(Path(p).relative_to(base)).encode())
        h.update(b"\0")
        h.update(Path(p).read_bytes())
        h.update(b"\0")
        n += 1
    return {"sha256": h.hexdigest(), "files": n}


def engine_files(root=ROOT):
    return [p for p in (root / "engine").rglob("*") if p.is_file() and p.suffix in (".py", ".json")
            and "__pycache__" not in p.parts and "tests" not in p.parts]


def git_head(root=ROOT):
    try:
        head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "-C", str(root), "status", "--porcelain", "--", "engine"],
                                             stderr=subprocess.DEVNULL, text=True).strip())
        return {"commit": head, "engineUncommitted": dirty}
    except Exception:   # noqa: BLE001
        return None


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def addr_key(address, city=LISTING_CITY):
    k = normalize_address(address, city)
    return "|".join(k) if k else None


def quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def wilson(k, n, z=1.959964):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h) * 100, (c + h) * 100


def wilson_band(n, target=80.0):
    """Observed shares (in %) at n sales whose 95% Wilson interval contains the target: the band a calibrated range
    passes. (lowest, highest) share, or None."""
    ok = [k for k in range(n + 1) if (lambda w: w[0] <= target <= w[1])(wilson(k, n))]
    return (round(ok[0] / n * 100, 1), round(ok[-1] / n * 100, 1)) if ok else None


def ci_of(draws, ci):
    s = sorted(x for x in draws if x is not None)
    if not s:
        return None
    a = (1 - ci) / 2
    return quantile(s, a), quantile(s, 1 - a)


def ols_slope(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else None


def beat_count(hi, lo):
    """(wins, pairs): pairs (h, l) with h > l count 1, ties 1/2."""
    s = sorted(lo)
    w = 0.0
    for h in hi:
        below = bisect.bisect_left(s, h)
        eq = bisect.bisect_right(s, h) - below
        w += below + eq / 2
    return w, len(hi) * len(lo)


def pooled_share(groups):
    """groups: [(hi values, lo values)] per city. Pooled share of pairs where hi beats lo, in %."""
    w = p = 0.0
    for hi, lo in groups:
        a, b = beat_count(hi, lo)
        w, p = w + a, p + b
    return w / p * 100 if p else None


def r1(x, d=1):
    return None if x is None else round(x, d)


# ---- the Areas tier (web/src/lib/grades.ts areaStandings as frozen on 1 Dec 2026, line for line) ------------------
# The snapshot's tiers are the earlier five groups (AS.TIERS / AS.TIER_ENDS: S the top 10%, A the next 20%, B 30%,
# C 25%, D the last 15%) of this fixed even-weight blend. The site has since dropped this tier and shows fifths of the
# Find areas rank (grades.ts fifthOf, 2026-12-14); the rule below is the forward test's own, no longer read from or
# matched to grades.ts, so a snapshot and its scoring stay as preregistered.

CHEAP_SHARE = 20
TIER_IDS = ("change5y", "sales12", "yield")


def graded_yield(a):
    return None if (a.get("under50kShare") or 0) > CHEAP_SHARE else a.get("yield")


def shrunk_growth(p, w):
    return AS.js_round((50 + (1 if w is None else w) * (p - 50)) * 10) / 10


def area_standings(areas):
    """{key: {"pctl": {...}, "parts": {...}, "blend", "tier", "missing"}} exactly as the Areas page computed them on
    1 Dec 2026."""
    items = [(a["key"], a) for a in areas]
    by_key = {a["key"]: a for a in areas}
    graded = {"change5y": lambda a: a.get("change5y"), "sales12": lambda a: a.get("sales12"), "yield": graded_yield,
              "violentRate": lambda a: None if a.get("violentRate") is None else -a["violentRate"]}
    out = {a["key"]: {"pctl": {}, "blend": None, "tier": None, "missing": []} for a in areas}
    for gid, f in graded.items():
        for k, p in AS.percentiles(items, f).items():
            out[k]["pctl"][gid] = shrunk_growth(p, by_key[k].get("change5yWeight")) if gid == "change5y" else p
    listed = [lambda a: (a.get("listings") or {}).get("active"), lambda a: (a.get("listings") or {}).get("newListings")]
    active = AS.activity_percentiles(items, lambda a: a.get("sales12"), listed)
    blended = []
    for key, s in out.items():
        ps = [(active.get(key, s["pctl"][i]) if i == "sales12" else s["pctl"][i]) for i in TIER_IDS if i in s["pctl"]]
        s["parts"] = {i: (active.get(key, s["pctl"].get(i)) if i == "sales12" else s["pctl"].get(i)) for i in TIER_IDS}
        if len(ps) * 2 < len(TIER_IDS):
            continue
        s["missing"] = [i for i in TIER_IDS if i not in s["pctl"]]
        s["blend"] = AS.geo_mean([(p, 1) for p in ps + [50] * len(s["missing"])])
        blended.append(s)
    blended.sort(key=lambda s: -s["blend"])    # stable, as Array.prototype.sort
    for i, s in enumerate(blended):
        t = AS.tier_of(i, len(blended))
        s["tier"] = "A" if t == "S" and s["missing"] else t
    return out


def area_entry(a, st, growth_sure=RULE["growthSure"]):
    w = a.get("change5yWeight")
    return {
        "key": a["key"], "name": a.get("name"), "tier": st["tier"],
        "parts": {"change5y": st["parts"]["change5y"], "homesSold": st["parts"]["sales12"], "yield": st["parts"]["yield"]},
        "blend": r1(st["blend"], 2), "missing": st["missing"],
        "change5y": a.get("change5y"), "change5yLow": a.get("change5yLow"), "change5yHigh": a.get("change5yHigh"),
        "change5yWeight": w,
        "change5yGraded": a.get("change5y") is not None and (1 if w is None else w) >= growth_sure,
        "medianYoY": a.get("medianYoY"), "medianYoYLow": a.get("medianYoYLow"), "medianYoYHigh": a.get("medianYoYHigh"),
        "priceGrowth1": a.get("priceGrowth1"), "growthMethod": a.get("growthMethod"),
        "sales12": a.get("sales12"), "median12": a.get("median12"), "yield": a.get("yield"),
        "zips": a.get("zips") or [],
        "buyerAttention": a.get("buyerAttention"), "buyerCompetition": a.get("buyerCompetition"),
    }


def city_block(areas_doc):
    areas = [a for a in areas_doc.get("areas") or [] if isinstance(a, dict) and a.get("key")]
    st = area_standings(areas)
    entries = [area_entry(a, st[a["key"]]) for a in areas]
    price = A.attention_levels({e["key"]: e["median12"] for e in entries})    # fifths of the price level within the city
    for e in entries:
        e["priceLevel"] = price[e["key"]]
    return {"through": areas_doc.get("through"), "latestSale": areas_doc.get("latestSale"), "areas": entries}


# ---- signals by ZIP: buyer attention (store lookup), ZHVI momentum and price level (optional file) ----------------

def zhvi_figures(zhvi):
    """{city: (latest month 'YYYY-MM', {zip: {"zhvi": value, "momentum12": % or None}})} from CS.load_zillow output; the
    latest month is the last one any of the city's ZIPs has."""
    out = {}
    for city in CITIES:
        series = {z: s for z, (c, s) in zhvi.items() if c == city and s}
        if not series:
            continue
        last = max(max(s) for s in series.values())
        rows = {}
        for z, s in series.items():
            if last not in s:
                continue
            before = s.get(last - 12)
            rows[z] = {"zhvi": round(s[last]), "momentum12": r1(100 * (s[last] / before - 1), 2) if before else None}
        out[city] = (CS.mname(last), rows)
    return out


def signal_block(store_dir, zhvi_path=ZHVI, log=print):
    """Per city and ZIP: the buyer-attention figure (raw and its fifth within the city's ZIPs) and, with a ZHVI file, the
    price level and 12-month momentum. The city's ZIPs are Zillow's (State + City) when the file is there, else every
    ZIP the attention lookup holds for the city (wider than the city: the scorer restricts to ZIPs with an outcome)."""
    zhvi, meta = {}, {"file": None}
    if zhvi_path and str(zhvi_path).lower() != "none" and Path(zhvi_path).exists():
        try:
            zhvi = zhvi_figures(CS.load_zillow(str(zhvi_path)))
            meta = {"file": Path(zhvi_path).name, "sha256": sha256_bytes(Path(zhvi_path).read_bytes())}
        except (OSError, ValueError, KeyError) as exc:
            log(f"ZHVI file not used ({type(exc).__name__}: {exc})")
            zhvi = {}
    elif zhvi_path and str(zhvi_path).lower() != "none":
        log(f"no ZHVI file at {zhvi_path}: ZIP momentum and price level not recorded")
    store = AS.ReadOnlyStore(store_dir) if store_dir and Path(store_dir).exists() else None
    cities = {}
    for city in CITIES:
        att = store.read_lookup(f"{city}_attention") if store else {}
        month, prices = zhvi.get(city, (None, {}))
        zips = sorted(set(prices) | (set() if prices else set(att)))
        if not zips:
            continue
        raw = {z: A._num((att.get(z) or {}).get("demand")) for z in zips}
        level = A.attention_levels(raw)
        rows = {}
        for z in zips:
            p = prices.get(z) or {}
            rows[z] = {"attention": raw[z], "attentionLevel": level[z],
                       "views": A._num((att.get(z) or {}).get("views_vs_us")),
                       "zhvi": p.get("zhvi"), "momentum12": p.get("momentum12")}
        cities[city] = {"attentionMonth": next(iter(att.values()))["month"] if att else None, "zhviMonth": month,
                        "zipSet": "zillow-city" if prices else "attention-lookup", "zips": rows}
    return {"zhvi": meta, "cities": cities}


# ---- Philadelphia listings --------------------------------------------------------------------------------------

def parcel_finder(store_dir, today, log=print):
    """address, zip -> parcel number when the address names exactly one parcel (recorded sales first, then the
    cached property-record lookups; nothing is fetched)."""
    from engine import listing_cards as LC
    store = AS.ReadOnlyStore(store_dir)
    pidx = LC.ParcelIndex(store, LISTING_CITY)
    recs = LC.AddressRecords(store, LISTING_CITY, None, today, log=log)

    def find(address, zip_code=None, prepared=[False]):   # noqa: B006
        if not prepared[0]:
            recs.prepare([])          # index the cache only (no client: nothing asked)
            prepared[0] = True
        key = normalize_address(address, LISTING_CITY)
        if not key:
            return None
        z = (zip_code or key[3] or "")[:5]
        hits = pidx.by_address.get(key[:3]) or {}
        if len(hits) > 1 and z:
            hits = {p: r for p, r in hits.items() if (r.get("zip") or "")[:5] == z}
        if len(hits) == 1:
            return next(iter(hits))
        hits = recs.index.get(key[:3]) or {}
        if len(hits) > 1 and z:
            hits = {p: e for p, e in hits.items() if e.get("zip", "")[:5] == z}
        return next(iter(hits)) if len(hits) == 1 else None
    return find


def listing_entry(card, parcel):
    e = card.get("estimate") or {}
    key = addr_key(card.get("address"))
    shown = e.get("kind") == "model" and e.get("position") in ("in", "under", "over")
    return {
        "addressKey": key, "parcel": parcel, "area": (card.get("area") or {}).get("key"),
        "asking": card.get("price"), "firstSeen": card.get("firstSeen") or card.get("date"),
        "homeType": (card.get("facts") or {}).get("homeType"),
        "estimate": None if not e else {
            "kind": e.get("kind"), "value": e.get("value"), "low": e.get("low"), "high": e.get("high"),
            "position": e.get("position"), "vsPct": e.get("vsPct"), "withheld": e.get("withheld"), "shown": shown},
        "noEstimate": card.get("noEstimate"),
    }


def model_block(cards_doc, predictor, model_doc):
    m = (cards_doc or {}).get("model") or {}
    bt = next((x for x in ((model_doc or {}).get("backtest") or {}).get("methods") or [] if x.get("id") == "model"), {})
    return {"statedError": m.get("error"), "level": m.get("level"), "basis": m.get("basis"),
            "ranges": m.get("ranges"), "predictorThrough": (predictor or {}).get("through"),
            "backtest": {"aligned": bt.get("aligned"), "forecast": bt.get("forecast"),
                         "testFrom": ((model_doc or {}).get("backtest") or {}).get("testFrom"),
                         "testTo": ((model_doc or {}).get("backtest") or {}).get("testTo")}}


def photo_block(doc):
    if not doc:
        return None
    keep = ("label", "group", "n", "pct", "lo", "hi", "vs", "status", "unseen")
    return {"ranAt": doc.get("ranAt"), "homes": doc.get("homes"), "salesFrom": doc.get("salesFrom"),
            "salesTo": doc.get("salesTo"), "error": doc.get("error"),
            "clear": [{k: x.get(k) for k in keep if k in x} for x in doc.get("effects") or [] if x.get("status") == "clear"]}


# ---- the snapshot ------------------------------------------------------------------------------------------------

def finish(snap, rule, date):
    """Attach the rule, its text and the hashes. Returns (snapshot, preregistration text)."""
    stated = ((snap.get("listings") or {}).get("model") or {}).get("statedError")
    text = preregistration_text(rule, date, stated)
    snap["rule"] = rule
    snap["preregistration"] = {"file": "preregistration.txt", "sha256": sha256_bytes(text.encode("utf-8"))}
    snap["hash"] = {"algorithm": "sha256 of canonical JSON (sorted keys, no spaces) without this block"}
    snap["hash"]["sha256"] = snapshot_hash(snap)
    return snap, text


def write_snapshot(out, snap, text):
    d = Path(out) / snap["date"]
    if (d / "snapshot.json").exists() or (d / "preregistration.txt").exists():
        raise FileExistsError(f"a snapshot for {snap['date']} already exists in {d}; snapshots are never overwritten")
    d.mkdir(parents=True, exist_ok=True)
    body = json.dumps(snap, indent=1, ensure_ascii=False) + "\n"
    sums = (f"{sha256_bytes(body.encode('utf-8'))}  snapshot.json\n{sha256_bytes(text.encode('utf-8'))}  preregistration.txt\n"
            f"# content hash frozen inside snapshot.json (canonical JSON without its hash block): {snap['hash']['sha256']}\n")
    for name, body in (("preregistration.txt", text), ("snapshot.json", body), ("snapshot.sha256", sums)):
        p = d / name
        with open(p, "x", encoding="utf-8") as f:
            f.write(body)
        os.chmod(p, 0o444)
    return d


def take_snapshot(data_dir=DATA, store_dir=STORE, date=None, log=print, zhvi_path=ZHVI):
    date = date or dt.date.today().isoformat()
    data_dir = Path(data_dir)
    read = []

    def rj(rel):
        p = data_dir / rel
        if p.exists():
            read.append(p)
        return read_json(p)
    cities = {}
    for city in CITIES:
        doc = rj(f"{city}/areas.json")
        if doc:
            cities[city] = city_block(doc)
    cards_doc = rj(f"{LISTING_CITY}/listing-cards.json") or {}
    predictor = rj(f"{LISTING_CITY}/model-predictor.json")
    model_doc = rj(f"{LISTING_CITY}/model.json")
    photo_doc = rj(f"{LISTING_CITY}/photo-effects.json")
    find = parcel_finder(store_dir, date, log) if store_dir and Path(store_dir).exists() else (lambda *a: None)
    cards = cards_doc.get("cards") or []
    listings = [listing_entry(c, find(c.get("address"))) for c in cards]
    snap = {
        "format": FORMAT, "kind": "realist live-test snapshot", "date": date,
        "takenAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "cities": cities,
        "listings": {"city": LISTING_CITY, "cardsGenerated": cards_doc.get("generatedAt"),
                     "listedFrom": cards_doc.get("from"), "listedThrough": cards_doc.get("through"),
                     "model": model_block(cards_doc, predictor, model_doc), "homes": listings},
        "photoFindings": photo_block(photo_doc),
        "signals": signal_block(store_dir, zhvi_path, log),
        "provenance": {"engine": files_hash(engine_files(), ROOT), "git": git_head(),
                       "scorer": sha256_bytes(Path(__file__).read_bytes()), "data": files_hash(read, data_dir)},
    }
    return finish(snap, json.loads(json.dumps(RULE)), date)


def snapshot_counts(snap):
    homes = snap["listings"]["homes"]
    est = [h for h in homes if h["estimate"]]
    shown = [h for h in est if h["estimate"]["shown"]]
    return {"areas": {c: len(b["areas"]) for c, b in snap["cities"].items()},
            "tiered": {c: sum(1 for a in b["areas"] if a["tier"]) for c, b in snap["cities"].items()},
            "greyed5y": {c: sum(1 for a in b["areas"] if a["change5y"] is not None and not a["change5yGraded"]) for c, b in snap["cities"].items()},
            "listings": len(homes), "withEstimate": len(est), "shownAgainstAsking": len(shown),
            "positions": {p: sum(1 for h in shown if h["estimate"]["position"] == p) for p in ("in", "under", "over")},
            "withParcel": sum(1 for h in homes if h["parcel"]), "withAddressKey": sum(1 for h in homes if h["addressKey"]),
            "photoFindingsClear": len((snap.get("photoFindings") or {}).get("clear") or []),
            "buyerCompetition": {c: {lv: sum(1 for a in b["areas"] if a.get("buyerCompetition") == lv) for lv in ("high", "typical", "low", None)}
                                 for c, b in snap["cities"].items()},
            "signalZips": {c: {"zips": len(b["zips"]), "attention": sum(1 for z in b["zips"].values() if z["attention"] is not None),
                               "momentum": sum(1 for z in b["zips"].values() if z["momentum12"] is not None)}
                           for c, b in ((snap.get("signals") or {}).get("cities") or {}).items()}}


# ---- loading and checking a snapshot ------------------------------------------------------------------------------

class Refused(Exception):
    pass


class NotDue(Refused):
    """No horizon is due yet (a scheduled run exits quietly)."""


def load_snapshot(out, date):
    d = Path(out) / date
    snap = read_json(d / "snapshot.json")
    if not snap:
        raise Refused(f"no snapshot for {date} in {out}")
    if snapshot_hash(snap) != (snap.get("hash") or {}).get("sha256"):
        raise Refused("snapshot.json does not match its own hash: it was changed after it was taken")
    text = (d / "preregistration.txt").read_bytes() if (d / "preregistration.txt").exists() else b""
    if sha256_bytes(text) != snap["preregistration"]["sha256"]:
        raise Refused("preregistration.txt does not match the hash frozen in the snapshot")
    return snap, d


def gate(snap_date, horizon, asof, today, preliminary, lag_days):
    """'preliminary' / 'first read' / 'final', or raises Refused."""
    if asof > today:
        raise Refused(f"--asof {asof} is later than today ({today})")
    due = add_months(snap_date, horizon)
    if asof < due:
        if not preliminary:
            raise Refused(f"the {horizon}-month horizon is {due}; scoring before it needs --preliminary (never saved)")
        return "preliminary"
    return "final" if asof >= add_days(due, lag_days) else "first read"


# ---- outcomes ----------------------------------------------------------------------------------------------------

def match_sales(homes, rows, after, until, bounds):
    """First recorded sale of each snapshot home dated in (after, until]: by parcel, else by normalised address.
    Returns ([(home, sale price, sale date)], counts)."""
    by_parcel, by_addr = defaultdict(list), defaultdict(list)
    for r in rows:
        if not (after < r["date"] <= until):
            continue
        if r.get("parcel"):
            by_parcel[r["parcel"]].append(r)
        k = addr_key(r.get("address"))
        if k:
            n, s, u, z = k.split("|")
            by_addr[(n, s, u, (r.get("zip") or z or "")[:5])].append(r)
    out, odd = [], 0
    for h in homes:
        hits = by_parcel.get(h["parcel"]) if h.get("parcel") else None
        if not hits and h.get("addressKey"):
            n, s, u, z = h["addressKey"].split("|")
            hits = by_addr.get((n, s, u, z[:5]))
        if not hits:
            continue
        sale = min(hits, key=lambda r: (r["date"], r.get("id") or ""))
        if h.get("asking") and not (bounds[0] <= sale["price"] / h["asking"] <= bounds[1]):
            odd += 1
            continue
        out.append((h, sale["price"], sale["date"]))
    return out, {"matched": len(out), "leftOutAsAnotherDeed": odd}


def boot(rnd, n_draws, data, stat):
    out = []
    for _ in range(n_draws):
        s = [data[rnd.randrange(len(data))] for _ in data]
        out.append(stat(s))
    return out


def verdict_range(sold, rule, rnd):
    n = len(sold)
    k = sum(1 for h, p, _ in sold if h["estimate"]["low"] <= p <= h["estimate"]["high"])
    res = {"n": n, "inside": k, "share": r1(k / n * 100) if n else None, "target": rule["rangeTarget"],
           "below": sum(1 for h, p, _ in sold if p < h["estimate"]["low"]),
           "above": sum(1 for h, p, _ in sold if p > h["estimate"]["high"])}
    if n < rule["minSold"]:
        return {**res, "verdict": "too few to say"}
    lo, hi = wilson(k, n)
    res.update(ci95=[r1(lo), r1(hi)], passBand=wilson_band(n, rule["rangeTarget"]))
    if lo <= rule["rangeTarget"] <= hi:
        return {**res, "verdict": "held"}
    return {**res, "verdict": "did not hold", "direction": "ranges too narrow" if hi < rule["rangeTarget"] else "ranges too wide"}


def verdict_accuracy(sold, rule, rnd, stated):
    n = len(sold)
    est = [abs(p / h["estimate"]["value"] - 1) * 100 for h, p, _ in sold]
    ask = [abs(p / h["asking"] - 1) * 100 for h, p, _ in sold if h.get("asking")]
    med = lambda v: statistics.median(v) if v else None
    res = {"n": n, "stated": stated, "estimateMiss": r1(med(est)), "askingMiss": r1(med(ask)),
           "estimateCloser": r1(sum(1 for h, p, _ in sold if abs(p - h["estimate"]["value"]) < abs(p - h["asking"])) / n * 100) if n else None}
    if n < rule["minSold"] or stated is None:
        return {**res, "verdict": "too few to say"}
    ci = ci_of(boot(rnd, rule["bootDraws"], est, med), rule["ci"])
    ci_a = ci_of(boot(rnd, rule["bootDraws"], ask, med), rule["ci"]) if ask else None
    res.update(ci95=[r1(ci[0]), r1(ci[1])], askingCi95=[r1(ci_a[0]), r1(ci_a[1])] if ci_a else None,
               betterThanStated=ci[1] < stated)
    return {**res, "verdict": "held" if ci[0] <= stated else "did not hold"}


def verdict_bargain(sold, rule, rnd):
    pts = [(math.log(h["estimate"]["value"] / h["asking"]), math.log(p / h["asking"])) for h, p, _ in sold if h.get("asking")]
    n = len(pts)
    under = [y for x, y in pts if x >= math.log(1 / 0.9)]       # asking 10%+ under the estimate
    rest = [y for x, y in pts if x < math.log(1 / 0.9)]
    pct = lambda v: r1((math.exp(statistics.median(v)) - 1) * 100) if v else None
    res = {"n": n, "medianSaleVsAskingUnder10": pct(under), "nUnder10": len(under),
           "medianSaleVsAskingOthers": pct(rest), "nOthers": len(rest)}
    if n < rule["minSold"]:
        return {**res, "verdict": "too few to say"}
    slope = ols_slope([x for x, _ in pts], [y for _, y in pts])
    draws = boot(rnd, rule["bootDraws"], pts, lambda s: ols_slope([x for x, _ in s], [y for _, y in s]))
    ci = ci_of(draws, rule["ci"])
    if slope is None or ci is None:
        return {**res, "verdict": "too noisy to say", "note": "the asking prices did not differ from the estimates"}
    lo, hi = ci
    res.update(slope=r1(slope, 3), ci95=[r1(lo, 3), r1(hi, 3)])
    if lo > 0:
        return {**res, "verdict": "did not hold"}
    if hi < rule["slopeMeaningful"]:
        return {**res, "verdict": "held"}
    return {**res, "verdict": "too noisy to say"}


def tier_outcomes(snap, rows_by_city, rule):
    """Per city: {key: (tier, same-home change minus city, median change minus city)} over the 12 months after."""
    m0 = snap["date"][:7]
    end = A.shift(m0, 12)
    w_then, w_now = (A.shift(m0, -11), m0), (A.shift(end, -11), end)
    out = {}
    for city, block in snap["cities"].items():
        rows = [r for r in rows_by_city.get(city) or [] if r["month"] <= end]
        if not rows:
            continue
        rep, city_rep = AS.repeat_change_by_area(rows, end, 1, rule["repeatMinPairs"], rule["repeatMinHalf"])
        by = defaultdict(list)
        for r in rows:
            if r["key"]:
                by[r["key"]].append(r)
        city_med = AS.median_change(rows, w_then, w_now, rule["medianMinN"])
        res = {}
        for a in block["areas"]:
            if not a["tier"]:
                continue
            rp = rep.get(a["key"])
            md = AS.median_change(by.get(a["key"], []), w_then, w_now, rule["medianMinN"])
            res[a["key"]] = (a["tier"], None if rp is None or city_rep is None else rp - city_rep,
                             None if md is None or city_med is None else md - city_med)
        out[city] = res
    return out


def verdict_tiers(outcomes, rule, rnd, which):
    idx = 1 if which == "repeat" else 2
    groups, hi_n, lo_n, gap_hi, gap_lo = [], 0, 0, [], []
    for city, res in outcomes.items():
        hi = [v[idx] for v in res.values() if v[0] in "SA" and v[idx] is not None]
        lo = [v[idx] for v in res.values() if v[0] in "CD" and v[idx] is not None]
        groups.append((hi, lo))
        hi_n, lo_n = hi_n + len(hi), lo_n + len(lo)
        gap_hi += hi
        gap_lo += lo
    share = pooled_share(groups)
    res = {"measure": "same-home change" if which == "repeat" else "median price change",
           "areasSA": hi_n, "areasCD": lo_n, "share": r1(share),
           "gapPts": r1(statistics.mean(gap_hi) - statistics.mean(gap_lo)) if gap_hi and gap_lo else None,
           "byCity": {c: {"share": r1(pooled_share([g])), "sa": len(g[0]), "cd": len(g[1])} for c, g in zip(outcomes, groups)},
           "expected": rule["tierExpected"]}
    if hi_n < rule["tierMinAreas"] or lo_n < rule["tierMinAreas"]:
        return {**res, "verdict": "too few to say"}
    draws = []
    for _ in range(rule["bootDraws"]):
        draws.append(pooled_share([([h[rnd.randrange(len(h))] for _ in h] if h else [], [l[rnd.randrange(len(l))] for _ in l] if l else [])
                                   for h, l in groups]))
    lo, hi = ci_of(draws, rule["ci"])
    res["ci95"] = [r1(lo), r1(hi)]
    if which == "repeat":
        v = "held" if lo > 50 else "did not hold" if share <= 50 else "too noisy to say"
        return {**res, "verdict": v}
    if lo <= 50 <= hi:
        return {**res, "verdict": "held"}
    return {**res, "verdict": "did not hold", "direction": "S/A rose faster" if lo > 50 else "S/A rose slower"}


def growth_remeasure(snap, rows_by_city):
    """Per city: [(graded?, |new 5-year change - snapshot's|)] with the windows moved on 12 months."""
    out = {}
    for city, block in snap["cities"].items():
        rows = rows_by_city.get(city) or []
        through = block.get("through")
        if not rows or not through:
            continue
        later = A.shift(through, 12)
        rows = [r for r in rows if r["month"] <= later]
        new, _, _ = AS.build_areas(rows, later)
        nk = {a["key"]: a.get("change5y") for a in new}
        out[city] = [(a["change5yGraded"], abs(nk[a["key"]] - a["change5y"])) for a in block["areas"]
                     if a["change5y"] is not None and nk.get(a["key"]) is not None]
    return out


def verdict_growth(remeasured, rule, rnd):
    g = [d for v in remeasured.values() for ok, d in v if ok]
    x = [d for v in remeasured.values() for ok, d in v if not ok]
    med = lambda v: statistics.median(v) if v else None
    res = {"graded": len(g), "greyed": len(x), "gradedMedianMove": r1(med(g)), "greyedMedianMove": r1(med(x)),
           "byCity": {c: {"graded": sum(1 for ok, _ in v if ok), "greyed": sum(1 for ok, _ in v if not ok)} for c, v in remeasured.items()}}
    if len(g) < rule["growthMinAreas"] or len(x) < rule["growthMinAreas"]:
        return {**res, "verdict": "too few to say"}
    diff = med(x) - med(g)
    draws = [med([x[rnd.randrange(len(x))] for _ in x]) - med([g[rnd.randrange(len(g))] for _ in g]) for _ in range(rule["bootDraws"])]
    lo, hi = ci_of(draws, rule["ci"])
    res.update(diff=r1(diff), ci95=[r1(lo), r1(hi)])
    return {**res, "verdict": "held" if lo > 0 else "did not hold" if diff <= 0 else "too noisy to say"}


def grade(snap, rows_by_city, horizon, status, asof):
    rule = snap["rule"]
    rnd = random.Random(rule["seed"] + horizon)
    date = snap["date"]
    until = min(add_months(date, horizon), asof)
    homes = [h for h in snap["listings"]["homes"] if h["estimate"] and h["estimate"]["shown"]]
    sold, counts = match_sales(homes, rows_by_city.get(LISTING_CITY) or [], date, until, rule["saleAskBounds"])
    stated = snap["listings"]["model"].get("statedError")
    res = {"kind": "realist live-test result", "snapshot": date, "snapshotSha256": snap["hash"]["sha256"],
           "preregistrationSha256": snap["preregistration"]["sha256"], "scorerSha256": sha256_bytes(Path(__file__).read_bytes()),
           "horizonMonths": horizon,
           "horizon": add_months(date, horizon), "asof": asof, "status": status, "dryRun": bool(snap.get("dryRun")),
           "salesThrough": max((r["date"] for r in rows_by_city.get(LISTING_CITY) or [] if r["date"] <= until), default=None),
           "listings": {"graded": len(homes), **counts},
           "questions": {}}
    q = res["questions"]
    q["Q1 ranges"] = verdict_range(sold, rule, rnd)
    q["Q2 accuracy"] = verdict_accuracy(sold, rule, rnd, stated)
    q["Q3 below estimate"] = verdict_bargain(sold, rule, rnd)
    if horizon == 12:
        outc = tier_outcomes(snap, rows_by_city, rule)
        q["Q4 tiers, same homes"] = verdict_tiers(outc, rule, rnd, "repeat")
        q["Q4b tiers, medians"] = verdict_tiers(outc, rule, rnd, "median")
        q["Q5 greyed 5-year"] = verdict_growth(growth_remeasure(snap, rows_by_city), rule, rnd)
    return res


def text_report(res):
    head = "DRY RUN (synthetic past snapshot; pipeline check only, not evidence)\n" if res["dryRun"] else ""
    if res["status"] == "preliminary":
        head += "PRELIMINARY LOOK - before the horizon; not a result, not saved, not published\n"
    lines = [head + f"Realist live test: snapshot {res['snapshot']}, {res['horizonMonths']}-month horizon ({res['horizon']}), "
             f"scored {res['asof']} - {res['status'].upper()}",
             f"snapshot sha256 {res['snapshotSha256']}", f"rule sha256 {res['preregistrationSha256']}",
             f"sales recorded through {res['salesThrough']}; graded listings {res['listings']['graded']}, sold and matched "
             f"{res['listings']['matched']}, left out as another deed {res['listings']['leftOutAsAnotherDeed']}", ""]
    for name, v in res["questions"].items():
        rest = {k: x for k, x in v.items() if k not in ("verdict", "expected")}
        lines.append(f"{name}: {v['verdict'].upper()}" + (f" ({v['direction']})" if v.get("direction") else ""))
        lines.append("   " + json.dumps(rest, ensure_ascii=False))
    return "\n".join(lines) + "\n"


# ---- score ------------------------------------------------------------------------------------------------------

def load_rows_by_city(store_dir, cities, log=print):
    out = {}
    for c in cities:
        log(f"  loading {c} sales")
        out[c] = AS.load_rows(store_dir, c)
    return out


def score(out, snap_date, asof, today=None, horizons=None, preliminary=False, rows_by_city=None, store_dir=STORE, log=print):
    """Grade a snapshot. Returns [(result, text, path or None)]. Refused runs raise Refused."""
    today = today or dt.date.today().isoformat()
    snap, d = load_snapshot(out, snap_date)
    rule = snap["rule"]
    plan = []
    for h in horizons or rule["horizons"]:
        try:
            plan.append((h, gate(snap_date, h, asof, today, preliminary, rule["finalLagDays"])))
        except Refused:
            if horizons:          # an explicitly asked horizon that is not due is refused
                raise
    if not plan:
        raise NotDue(f"not due: the first horizon is {add_months(snap_date, min(rule['horizons']))}")
    rows_by_city = rows_by_city if rows_by_city is not None else load_rows_by_city(store_dir, snap["cities"].keys(), log)
    done = []
    for h, status in plan:
        res = grade(snap, rows_by_city, h, status, asof)
        text = text_report(res)
        path = None
        if status != "preliminary":
            rd = d / "results"
            rd.mkdir(exist_ok=True)
            path = rd / f"score-{h}m-asof-{asof}.json"
            if path.exists():
                raise Refused(f"{path} already exists; results are never overwritten")
            with open(path, "x", encoding="utf-8") as f:
                f.write(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
            with open(path.with_suffix(".txt"), "x", encoding="utf-8") as f:
                f.write(text)
        done.append((res, text, path))
    return done


# ---- dry run -----------------------------------------------------------------------------------------------------

DRY_DATE = "2025-09-30"
DRY_LAG_MONTHS = 4       # the site's areas lag the build by about four months (Nov build, Jul figures)


def dry_snapshot(data_dir=DATA, store_dir=STORE, date=DRY_DATE, rows_by_city=None, results_dir=RESULTS, log=print):
    """A synthetic snapshot "as the site might have said it" on `date`, from an old cut of the store: area figures
    rebuilt from sales up to the lagged month (today's rents, incidents and listing counts stand in: a look-ahead),
    tiers by the same port; listings = homes from the private sold-home set listed in the 30 days to `date` and not
    sold by then, priced by today's published predictor (which has seen their sales: a leak). Pipeline check only."""
    from engine import listing_cards as LC
    through = A.shift(date[:7], -DRY_LAG_MONTHS)
    cities = {}
    for city, rows in rows_by_city.items():
        pub = {a["key"]: a for a in (read_json(Path(data_dir) / city / "areas.json") or {}).get("areas") or []}
        areas, _, _ = AS.build_areas([r for r in rows if r["month"] <= through], through, ctx=pub)
        for a in areas:
            a.setdefault("name", (pub.get(a["key"]) or {}).get("name"))
        cities[city] = city_block({"through": through, "areas": areas})
    predictor = read_json(Path(data_dir) / LISTING_CITY / "model-predictor.json")
    store = AS.ReadOnlyStore(store_dir)
    pidx = LC.ParcelIndex(store, LISTING_CITY)
    key_of = {r["parcel"]: r["key"] for r in rows_by_city[LISTING_CITY] if r.get("parcel")}
    start = add_days(date, -30)
    homes = []
    for f in sorted(Path(results_dir).glob("*.json")):
        h = read_json(f)
        if not isinstance(h, dict) or not h.get("listDate") or not h.get("listPrice") or not h.get("parcel"):
            continue
        if not (start < h["listDate"] <= date) or (h.get("saleDate") or "9999") <= date:
            continue
        sale = pidx.by_parcel.get(h["parcel"])
        record = pidx.lookup.get(h["parcel"]) if sale else None
        area = key_of.get(h["parcel"])
        e = None
        if sale and record and area and predictor:
            feats = LC.model_features(pidx.cfg, sale, record, date)
            est = LC.model_estimate(predictor, feats, area, area) if feats else None
            if est:
                e = LC.place_against({"kind": "model", "value": LC.nice(est["value"]), "pooled": area not in predictor["areas"]},
                                     h["listPrice"], predictor)
        card = {"address": sale["address"] + (" " + sale["zip"] if sale and sale.get("zip") else "") if sale else h.get("address"),
                "price": h["listPrice"], "firstSeen": h["listDate"], "area": {"key": area}, "estimate": e}
        homes.append(listing_entry(card, h["parcel"]))
    snap = {"format": FORMAT, "kind": "realist live-test snapshot", "date": date, "dryRun": True,
            "takenAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "note": "DRY RUN: synthetic past snapshot built from an old cut of the store; not evidence",
            "cities": cities,
            "listings": {"city": LISTING_CITY, "model": model_block(read_json(Path(data_dir) / LISTING_CITY / "listing-cards.json"), predictor, None),
                         "homes": homes},
            "photoFindings": None, "provenance": {"engine": files_hash(engine_files(), ROOT), "git": git_head()}}
    rule = json.loads(json.dumps(RULE))
    return finish(snap, rule, date)


# ---- CLI ---------------------------------------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--out", default=OUT)
    s.add_argument("--data", default=str(DATA))
    s.add_argument("--store", default=str(STORE))
    s.add_argument("--zhvi", default=ZHVI, help='ZHVI by ZIP (gz CSV); "none" skips it')
    c = sub.add_parser("score")
    c.add_argument("--snapshot", required=True)
    c.add_argument("--asof", default=dt.date.today().isoformat())
    c.add_argument("--horizon", type=int, action="append", choices=[6, 12])
    c.add_argument("--preliminary", action="store_true")
    c.add_argument("--out", default=OUT)
    c.add_argument("--store", default=str(STORE))
    d = sub.add_parser("dry-run")
    d.add_argument("--out", required=True)
    d.add_argument("--data", default=str(DATA))
    d.add_argument("--store", default=str(STORE))
    d.add_argument("--date", default=DRY_DATE)
    args = ap.parse_args(argv)
    log = lambda m: print(m, file=sys.stderr)
    try:
        if args.cmd == "snapshot":
            snap, text = take_snapshot(args.data, args.store, log=log, zhvi_path=args.zhvi)
            path = write_snapshot(args.out, snap, text)
            print(json.dumps({"path": str(path), "sha256": snap["hash"]["sha256"], "counts": snapshot_counts(snap)}, indent=1))
        elif args.cmd == "score":
            for res, text, path in score(args.out, args.snapshot, args.asof, horizons=args.horizon,
                                         preliminary=args.preliminary, store_dir=args.store, log=log):
                print(text)
                if path:
                    print(f"written: {path}")
        else:
            rows = load_rows_by_city(args.store, CITIES, log)
            snap, text = dry_snapshot(args.data, args.store, args.date, rows, log=log)
            snap["date"] = args.date
            out = Path(args.out)
            path = write_snapshot(out, snap, text)
            print(f"DRY RUN snapshot: {path}  counts {json.dumps(snapshot_counts(snap))}")
            for res, text, p in score(out, args.date, dt.date.today().isoformat(), rows_by_city=rows, log=log):
                print(text)
                print(f"written: {p}")
    except NotDue as exc:
        print(str(exc))
        return 0
    except (Refused, FileExistsError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
