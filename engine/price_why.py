"""Why an area's 1-year change in median sale price moved: different kinds of homes selling, or similar homes
selling for more (or less).

Ported from the growth audit's descriptive part (tools/growth_why.py, `why_now`), applied to the change the site
shows: the area's own change in median between the latest 12 complete months and the 12 before.

Each sale's "like-for-like" price is its log price minus the citywide median log price of similar homes over both
windows together: same home type, size band (fifths of floor area within the type, or unknown), age band (new, before
1940, 1940-79, 1980 on, unknown) and, where the city records bedrooms reliably, bedroom band. A cell with under 10
sales falls back to type and age, then type. The area's like-for-like change is the change in the median of that
adjusted price; what is left of the change in median is the mix part (which homes happened to sell).

The verdict, from the median change's own likely range (analytics.growth1_range, 95%):
  "few"      the likely range includes no change, or too few sales carry a like-for-like price;
  "mix"      at least 60% of the change is the mix part;
  "similar"  otherwise: similar homes sold for more (or less) than the year before.
Describes the past year only; the audit found none of these predicts the next year. Standard library only.
"""
import math
from collections import defaultdict

from .analytics import quantile

CELL_MIN = 10      # fewest sales in a fine cell before it falls back to a coarser one
MIX_SHARE = 0.6    # the mix part must be at least this share of the change to be "mostly different homes"
BEDS_CITIES = ("philadelphia",)    # bedrooms are recorded for nearly every sale only here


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


def _med(values):
    return quantile(sorted(values), 0.5) if values else None


def size_cuts(sample):
    """Fifths of floor area within each home type (types with 50+ sizes)."""
    by = defaultdict(list)
    for r in sample:
        if r.get("sqft"):
            by[r["type"]].append(r["sqft"])
    return {t: [quantile(sorted(v), q) for q in (0.2, 0.4, 0.6, 0.8)] for t, v in by.items() if len(v) >= 50}


def _cells(r, cuts, use_beds):
    c = cuts.get(r["type"])
    size = str(sum(1 for x in c if r["sqft"] > x)) if r.get("sqft") and c else "u"
    age = age_band(r.get("yb"), int(r["date"][:4]))
    return (r["type"], size, age, beds_band(r.get("beds"), use_beds)), (r["type"], age), (r["type"],)


def norms(sample, use_beds):
    """(cuts, {cell: citywide median log price}) over `sample`; a fine or coarse cell needs CELL_MIN sales."""
    cuts = size_cuts(sample)
    cells = defaultdict(list)
    for r in sample:
        for k in _cells(r, cuts, use_beds):
            cells[k].append(math.log(r["price"]))
    return cuts, {k: _med(v) for k, v in cells.items() if len(v) >= CELL_MIN or len(k) == 1}


def adjusted(r, nm, use_beds):
    cuts, cm = nm
    for k in _cells(r, cuts, use_beds):
        if k in cm:
            return math.log(r["price"]) - cm[k]
    return None


def like_for_like(now, before, nm, use_beds):
    """Change (log points x 100) in the median like-for-like price, or None when under half of either window's sales
    (or under 5) can be adjusted."""
    meds = []
    for rows in (now, before):
        res = [x for x in (adjusted(r, nm, use_beds) for r in rows) if x is not None]
        if len(res) < max(5, len(rows) // 2):
            return None
        meds.append(_med(res))
    return (meds[0] - meds[1]) * 100


def classify(total, lfl, low, high):
    """'few' | 'mix' | 'similar' for a change in median of `total` log points with like-for-like part `lfl`, and the
    change's likely range (low, high) in %."""
    if total is None or lfl is None or low is None or high is None or low <= 0 <= high or total == 0:
        return "few"
    return "mix" if (total - lfl) / total >= MIX_SHARE else "similar"


def describe(city, areas, now_rows, before_rows):
    """Set each area's `medianYoYWhy` (and its like-for-like and mix parts, in %) from the two 12-month windows of
    the city's sales (rows carry key, price, type, sqft, yb, beds, date). Areas with no published change get None."""
    use_beds = city in BEDS_CITIES
    nm = norms(now_rows + before_rows, use_beds)
    now_by, before_by = defaultdict(list), defaultdict(list)
    for r in now_rows:
        now_by[r["key"]].append(r)
    for r in before_rows:
        before_by[r["key"]].append(r)
    for a in areas:
        a["medianYoYWhy"] = a["medianYoYSimilar"] = None
        if a.get("medianYoY") is None:
            continue
        total = math.log(1 + a["medianYoY"] / 100) * 100
        lfl = like_for_like(now_by[a["key"]], before_by[a["key"]], nm, use_beds)
        a["medianYoYWhy"] = classify(total, lfl, a.get("medianYoYLow"), a.get("medianYoYHigh"))
        a["medianYoYSimilar"] = round((math.exp(lfl / 100) - 1) * 100, 1) if lfl is not None else None
    return areas
