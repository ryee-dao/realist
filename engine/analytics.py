"""Turns the harvest store into the small JSON files the site reads."""
import csv
import datetime as dt
import gzip
import io
import json
import math
import os
from collections import Counter, defaultdict

from .cities import CITIES
from .context import CRIME, KIND_WORDS, zip_outline_path
from .geo import Locator
from .schema import CONDO, COOP, MULTI, ROLL_PRICE, TYPES, to_float, to_int
from . import model, stats
from . import rents as rentpic

ALL = "All homes"
MIN_N = 5            # fewest sales for a monthly or quarterly median to be published
AREA_MIN_SALES = 12  # fewest sales in 12 months for an area to be listed
RECENT_DAYS = 180
RECENT_CAP = 12000
YOY_MIN_SALES = 20   # fewest sales in each 12-month window for an area's change in median to be published
# Fewest sales in each 12-month window for an area's 5-year change. Every area at or above it publishes the change
# with its noise; thin areas are hedged by shrinkage in the grades and rank (change5yWeight), not hidden. 10 is the
# floor in force before the 150 cut-off (2026-11, superseded: tools/growth_min_sales.py, check-rules review). At 10 the median's
# bootstrap noise figure (stats.boot_log_median_se) is wide; the weight then says how little such a figure counts.
GROWTH5_MIN_SALES = 10
GROWTH5_RANGE = 0.8      # the published range around a 5-year change: 8 in 10
GROWTH1_RANGE = 0.95     # the published range around a 1-year change ("too few sales to tell" when it holds zero)


def growth5(now_prices, old_prices):
    """An area's 5-year change in median sale price, its 8-in-10 range and its noise, from the prices of the latest 12
    months and of the 12 months five years earlier. ({fields}, (log change, standard error) or None).

    Noise: a seeded bootstrap standard error of each window's log median (stats.boot_log_median_se), added as
    independent; the same method as the 1-year change (growth1_noise). It replaced the bell-curve formula
    (stats.log_median_se) on 2026-11-30: on random half-samples of each window's sales the formula's noise was right on
    average but too small where an area's sales mix very different homes and too large elsewhere, so the wrong grades
    looked firm (analysis/growth-noise)."""
    nows, olds = sorted(now_prices), sorted(old_prices)
    if min(len(nows), len(olds)) < GROWTH5_MIN_SALES:
        return {"change5y": None, "change5yLow": None, "change5yHigh": None}, None
    m_now, m_old = round(quantile(nows, 0.5)), round(quantile(olds, 0.5))
    se_now, se_old = stats.boot_log_median_se(nows), stats.boot_log_median_se(olds)
    noise = (math.log(m_now / m_old), math.hypot(se_now, se_old)) if None not in (se_now, se_old) and m_old > 0 and m_now > 0 else None
    low, high = stats.change_range(noise[0], noise[1], GROWTH5_RANGE) if noise else (None, None)
    return {"change5y": pct_change(m_now, m_old), "change5yLow": low, "change5yHigh": high}, noise


def growth5_weights(areas, noise, field="change5y", weight_field="change5yWeight", samples=None):
    """Set each area's change5yWeight (or `weight_field` for the change in `field`): how much of its change's distance from the city middle
    is likely real (stats.shrink_weights over the city's areas; `noise`: {key: (log change, se)}). The grades and Find
    areas pull the change's percentile toward 50 by it: 50 + w x (percentile - 50). Returns the real spread between
    areas (sd, log).
    With `samples` ({key: (prices now, prices before)}; build_city passes them for both the 1-year and the 5-year
    change) the real spread comes from independent half-samples of each area's sales (stats.half_sample_spread)
    instead of the observed spread less the average noise: no noise model is trusted for it (audit 2026-11-30). Each
    area's own noise (its bootstrap standard error) still sets its weight. Without `samples`, method of moments."""
    keys = [a["key"] for a in areas if a.get(field) is not None and noise.get(a["key"])]
    real, ws = stats.shrink_weights([noise[k][0] for k in keys], [noise[k][1] for k in keys])
    if samples is not None and real is not None:
        split = stats.half_sample_spread([samples[k] for k in sorted(keys) if k in samples])
        if split is not None:
            real, ws = split, [split / (split + noise[k][1] ** 2) for k in keys]
    wk = dict(zip(keys, ws))
    for a in areas:
        w = wk.get(a["key"])
        # a change with no noise figure (never at the sales floor and up) is taken as all luck
        a[weight_field] = round(w, 3) if w is not None else (0.0 if a.get(field) is not None else None)
    return round(math.sqrt(real), 4) if real is not None else None


def growth1_noise(now_prices, before_prices):
    """(log change, standard error) of an area's 1-year change in median sale price, by the same median-noise method
    as the 5-year change (stats.boot_log_median_se on each 12-month window, added as independent), or None. Behind
    change1yWeight and the published 1-year range (stats.change_range at GROWTH1_RANGE)."""
    nows, befores = sorted(now_prices), sorted(before_prices)
    if min(len(nows), len(befores)) < 2:
        return None
    m_now, m_before = quantile(nows, 0.5), quantile(befores, 0.5)
    se_now, se_before = stats.boot_log_median_se(nows), stats.boot_log_median_se(befores)
    if None in (se_now, se_before) or m_now <= 0 or m_before <= 0:
        return None
    return math.log(m_now / m_before), math.hypot(se_now, se_before)


def growth1_range(noise):
    """(low, high) published range, in %, around an area's 1-year change from its growth1_noise, or (None, None)."""
    return stats.change_range(noise[0], noise[1], GROWTH1_RANGE) if noise else (None, None)


class PriceBasis:
    """Which prices a change between periods rests on, in a city whose prices are recorded from one day (`switch`, a
    month) and estimated from the tax roll before it (Alameda County: cfg mixed_prices).

    A level (a median of one period) uses the prices the site shows for that period: estimates before the switch,
    recorded prices from it. A CHANGE between periods compares like with like: both periods before the switch, or both
    from it, use the shown prices; periods on different sides of it (or one that straddles it) use the tax-roll
    estimates at both ends. Estimates and recorded prices differ by an amount that varies by area and price level
    (estimates ran 13% low to 3% high by area where both exist, 2024-25; independent audit 2026-12), so a change from
    an estimate to a recorded price mixes the two methods; no single correction removes that.

    `estimates`: every estimated sale held, including those dated from the switch on (kept in the store, never shown as
    sales, never counted in a shown count, median or list: only a change reads them). A change whose later period
    runs past the newest estimate has no like-for-like basis and is not published (None).
    Where `switch` is None (every other city) every change uses the shown prices."""

    def __init__(self, switch=None, estimates=()):
        self.switch = switch
        self.est = list(estimates) if switch else []
        self.est_last = max((r["month"] for r in self.est), default=None)
        self._by_key, self._by_type, self._by_both = None, None, None

    def _index(self):
        if self._by_key is None:
            self._by_key, self._by_type, self._by_both = defaultdict(list), defaultdict(list), defaultdict(list)
            for r in self.est:
                self._by_key[r["key"]].append(r)
                self._by_type[r["type"]].append(r)
                self._by_both[(r["key"], r["type"])].append(r)

    def kind(self, *wins):
        """"shown", "est" (estimates at every end) or None (no like-for-like basis) for a change between windows
        (first month, last month)."""
        if not self.switch:
            return "shown"
        sides = {"rec" if w[0] >= self.switch else "est" if w[1] < self.switch else "both" for w in wins}
        if len(sides) == 1 and "both" not in sides:
            return "shown"
        if self.est_last and all(w[1] <= self.est_last for w in wins):
            return "est"
        return None

    def counts_comparable(self, *wins):
        """True where a change in the NUMBER of sales between the windows means something: both on one side. Counts
        of estimated sales are not market volume (they include revaluations that were not sales, and miss some
        sales: 2024 to 2025 they rose 2% where recorded sales fell 6%), so no count change spans the switch."""
        return self.kind(*wins) == "shown"

    def estimates(self, key=None, type=None):
        """The estimated sales of one area and/or home type (all of them without either)."""
        if key is None and type is None:
            return self.est
        self._index()
        if key is not None and type is not None:
            return self._by_both.get((key, type), [])
        return self._by_key.get(key, []) if key is not None else self._by_type.get(type, [])

    def pair(self, shown, wins, key=None, type=None):
        """Rows of each window in `wins` for a change between them: the shown ones (`shown`, a list per window, already
        cut to the windows) or the estimates; None where there is no like-for-like basis."""
        how = self.kind(*wins)
        if how == "shown":
            return shown
        if how is None:
            return None
        pool = self.estimates(key, type)
        return [[r for r in pool if w[0] <= r["month"] <= w[1]] for w in wins]


def quantile(sorted_values, q):
    if not sorted_values:
        return None
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def median(values):
    return quantile(sorted(values), 0.5)


def pct_change(now, before):
    if now is None or before in (None, 0):
        return None
    return round((now / before - 1) * 100, 1)


def month_range(first, last):
    y, m = int(first[:4]), int(first[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def shift(month, delta):
    idx = int(month[:4]) * 12 + int(month[5:7]) - 1 + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def quarter(month):
    return f"{month[:4]} Q{(int(month[5:7]) - 1) // 3 + 1}"


COMPLETE_YOY = 0.9      # a recent month counts as filled in once it holds this share of the same month a year earlier
COMPLETE_MEDIAN = 0.75  # ...or, with no year-earlier month, this share of the trailing 12-month median
COMPLETE_MAX_BACK = 6


def month_is_complete(counts, i):
    """Compare a month with the same month a year earlier, so a seasonal low is not mistaken for a gap."""
    if i >= 12 and counts[i - 12] > 0:
        return counts[i] >= COMPLETE_YOY * counts[i - 12]
    prior = sorted(counts[max(0, i - 12):i])
    return i <= 12 or not prior or counts[i] >= COMPLETE_MEDIAN * quantile(prior, 0.5)


def last_complete_month(months, counts):
    """Recent months fill in as deeds are recorded. Walk back from the newest past any that are still thin."""
    end = len(months) - 1
    for _ in range(COMPLETE_MAX_BACK):
        if end <= 0 or month_is_complete(counts, end):
            break
        end -= 1
    return end


def sales_by_month(months, counts, n=24):
    """Sales held per sale month for the latest n months, including the months still filling in."""
    return [{"month": m, "count": c} for m, c in zip(months[-n:], counts[-n:])]


def nice_step(value):
    if value <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(value))
    for mult in (1, 2, 2.5, 5, 10):
        if value <= mult * exp:
            return int(mult * exp)
    return int(10 * exp)


def load(store, city):
    cfg = CITIES[city]
    rows, coords = [], {}
    for r in store.iter_rows(city):
        price, sqft = int(r["price"]), to_int(r["sqft"])
        lat, lon = to_float(r["lat"]), to_float(r["lon"])
        if lat is not None and r["parcel"]:
            coords[r["parcel"]] = (lat, lon)
        if cfg["area_by"] == "zip":
            key = r["zip"]
        else:
            key = f"{r['area']}|{r['group']}" if r["area"] else ""
        ppsf = price / sqft if sqft else None
        if ppsf is not None and not (10 <= ppsf <= 5000):
            ppsf = None
        rows.append({
            "id": r["id"], "date": r["date"], "month": r["date"][:7], "price": price, "type": r["type"],
            "address": r["address"], "zip": r["zip"], "key": key, "sqft": sqft, "ppsf": ppsf,
            "yb": to_int(r["year_built"]), "beds": to_int(r["beds"]), "lat": lat, "lon": lon,
            "assessed": to_int(r["assessed"]), "parcel": r["parcel"], "source": r.get("price_source") or "",
        })
    # a city with recorded and inferred prices (Alameda County) measures one against the other on every stored row,
    # before the record rules below drop the inferred ones the recorded ones cover (read by build_city)
    load.price_check = cfg["price_check"](rows) if cfg.get("price_check") else None
    stored = rows
    if cfg.get("prepare"):   # city-specific record rules (e.g. hand-over between two sources of the same sales)
        rows = cfg["prepare"](rows)
    # the same city: every estimated sale held (area keys set by the record rules), for like-for-like changes across
    # the day recorded prices begin (PriceBasis); never shown as sales
    load.estimates = [r for r in stored if r["source"] == ROLL_PRICE] if cfg.get("mixed_prices") else []
    del stored
    for r in rows:   # a parcel sold before keeps its known location
        if r["lat"] is None and r["parcel"] in coords:
            r["lat"], r["lon"] = coords[r["parcel"]]
    if cfg.get("boundaries") and os.path.exists(store.boundary_path(city)):
        place_in_boundaries(store, city, cfg, rows)
    if cfg.get("zip_outlines") and os.path.exists(zip_outline_path(store, city)):
        place_zips(store, city, cfg, rows)
    return rows


def place_zips(store, city, cfg, rows):
    """Give each sale with no ZIP code the ZIP whose official outline holds it (San Francisco: the roll has none), so
    the ZIP-based rents, listings and buyer competition reach its areas. Cached per parcel like place_in_boundaries; a
    point in no outline (the bay, an island the file leaves out) keeps no ZIP."""
    cache = store.read_lookup(f"{city}_zip")
    locator, added = None, 0
    for r in rows:
        if r["zip"] or r["lat"] is None:
            continue
        ref = r["parcel"] or f"{r['lat']},{r['lon']}"
        hit = cache.get(ref)
        if hit is None:
            locator = locator or Locator(zip_outline_path(store, city), cfg["zip_outlines"]["name"])
            hit = cache[ref] = {"zip": str(locator.find(r["lat"], r["lon"]) or "")}
            added += 1
        r["zip"] = hit["zip"]
    if added:
        store.write_lookup(f"{city}_zip", cache, ["zip"])


def place_in_boundaries(store, city, cfg, rows):
    """Give each sale its neighbourhood from the boundary file. Answers are cached per parcel, so only new homes are worked out."""
    cache = store.read_lookup(f"{city}_neighborhood")
    locator, added = None, 0
    for r in rows:
        ref = r["parcel"] or f"{r['lat']},{r['lon']}"
        hit = cache.get(ref)
        if hit is None and r["lat"] is not None:
            locator = locator or Locator(store.boundary_path(city), cfg["boundaries"]["name"])
            hit = cache[ref] = {"area": locator.find(r["lat"], r["lon"]) or ""}
            added += 1
        r["key"] = f"{hit['area']}|" if hit and hit["area"] else ""
    if added:
        store.write_lookup(f"{city}_neighborhood", cache, ["area"])


def km(a, b):
    """Distance between two (lat, lon) points; flat-earth is accurate enough within a city."""
    dy = (a[0] - b[0]) * 111.2
    dx = (a[1] - b[1]) * 111.2 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


MIN_RESIDENTS = 2000   # below this a per-resident rate says more about visitors than residents
# Property incidents per 1,000 residents, like violent (owner decision 2026-11-30). Dividing by residents plus a share
# of workers (LODES jobs, context harvest_jobs) was tested and dropped: it made office districts rank lowest
# (analysis/property-v2/preregistration-k.md, addendum). Busy shopping and business districts rate high per resident;
# grades are rank-based fifths, so that costs them at most one band.
# Fewest incidents behind a rate for its grade to show (below it the figure shows without a letter). Fixed per city
# (owner decision on the 2026-11-30 audit; the values the pre-registered rule gave once, frozen because recomputing it
# each build hangs on single areas and assumes plain chance noise). Violent incidents: 50 everywhere (site, grades.ts).
PROPERTY_FLOOR = {"philadelphia": 150, "nyc": 75, "chicago": 20,
                  # the same rule applied once to the latest window, 2026-12-03, re-applied the same day after the
                  # move to ~100 m cells and supplement-only incidents (violent at 50 spans 3+ grades for 0% of areas;
                  # property at 20 to 50 for 3% (1 of 33), at 75 for 0%; it was 20 on the ~500 m grid)
                  "san-francisco": 75,
                  # Alameda County (property only): the same rule (stats.grade_floor) applied once, 2026-12-03, to its
                  # corrected areas (23 rated): every step from 20 up leaves 0% of areas spanning 3+ grades, so 20. (It
                  # was 150, a fallback from before the correction, when no step met the benchmark.)
                  "alameda": 20,
                  # Norfolk: the same rule applied once, 2026-12-12, to its 47 rated districts (incidents placed by
                  # block, ~100 m cells): property areas spanning 3+ grades 38% at 20, 37% at 50, 17% at 75, 13% at 100,
                  # 0% at 150 (4 areas), so 150; re-applied 2026-12-13 with incidents kept at their block point: 36%
                  # at 20, 29% at 50, 5% at 75, 7% at 100, 0% at 150 (5 areas), still 150. No district reaches 50
                  # violent incidents a year (most 37).
                  "norfolk": 150}
# Months of unbroken rent-index history a ZIP needs before its index is used (cities listed only: applied everywhere it
# would change 56 published areas' rents in New York, Philadelphia and Chicago). A new ZIP series is a handful of
# listings: Alameda 94502 had 2 months ($5,250 against $2,845 tenants report). Without it the area's rent falls back to
# what tenants report (the Census survey, rents.blend).
# Norfolk: 36 (2026-12-10). Its three series under three years (23502, 23509, 23513; 20-32 months, no 2024 average)
# ran about 1.25 times HUD's two-bedroom fair rent against 1.06 for the eight longer ones, topped the area yields, and
# left the city rent unable to bring the Census figure forward. A per-place setting: no other place changes.
RENT_MIN_MONTHS = {"alameda": 12, "san-francisco": 12, "norfolk": 36}


def thick_rents(city, rents):
    """The rent-index lookup without ZIPs whose series is shorter than RENT_MIN_MONTHS[city]. A lookup written before
    the history count was kept counts a ZIP with a year-ago figure as long enough, and one without as short."""
    need = RENT_MIN_MONTHS.get(city)
    if not need:
        return rents

    def months(r):
        n = to_int(r.get("months"))
        return n if n is not None else (13 if r.get("rent_prev") else 0)
    return {z: r for z, r in rents.items() if months(r) >= need}


NET_SHARE = 0.5        # the investors' "50% rule": about half of rent goes on taxes, insurance, repairs, vacancy and management

# repeat-sales index
RS_MIN_MONTHS = 12          # pairs closer together than this are mostly flips
RS_MAX_LOG_RATE = math.log(1.4)   # more than ~40% a year up (or the mirror image down) is a renovation, distress or an error
RS_MAX_SALES = 5            # a "home" that sold more often than this in the history is almost always a multi-unit record
RS_MIN_PAIRS = 100          # FHFA-style minimums for publishing an area's index
RS_MIN_HALF = 25


def repeat_pairs(rows, through, switch=None, estimates=()):
    """Pairs of consecutive sales of the same home, as (period of first sale, period of second, log price ratio, area key).

    Periods are 12-month windows counted back from `through`, oldest first. Co-op sales are left out (the parcel is the
    whole building), as are parcels whose sales name more than one unit, sell too often, or sell twice within six
    months at different prices (several units recorded on one parcel).

    `switch` (a month; Alameda County, PriceBasis): prices are recorded from it and estimated before it. Pairs whose
    first sale is before it come from the tax-roll `estimates` alone (all of them, including those dated from the switch
    on), so a pair spanning the switch compares two estimates; pairs with both sales from it come from the recorded
    sales (`rows` from the switch on).
    """
    end = int(through[:4]) * 12 + int(through[5:7]) - 1
    index = lambda m: int(m[:4]) * 12 + int(m[5:7]) - 1      # noqa: E731

    def by_parcel(source):
        out = defaultdict(list)
        for r in source:
            mi = index(r["month"])
            if mi <= end and r["parcel"] and r["type"] != COOP:
                out[r["parcel"]].append((r["date"], mi, r["price"], r["key"], r["address"]))
        return out

    first_month = min((index(r["month"]) for r in rows if index(r["month"]) <= end), default=None)
    if first_month is None:
        return [], 0
    span = end - first_month + 1
    periods = span // 12 + (1 if span % 12 >= 6 else 0)   # keep an oldest part-year only if it has at least six months
    if switch:
        cut = index(switch)
        sources = [(by_parcel(estimates), lambda a: a[1] < cut), (by_parcel(r for r in rows if r["month"] >= switch), None)]
    else:
        sources = [(by_parcel(rows), None)]
    pairs = []
    for parcels, starts in sources:
        for sales in parcels.values():
            if len(sales) < 2:
                continue
            sales.sort()
            clean = []
            for s in sales:     # the same deed recorded twice, or re-recorded at the same price, is one sale
                if clean and s[2] == clean[-1][2] and s[1] - clean[-1][1] <= 3:
                    continue
                clean.append(s)
            if len(clean) < 2 or len(clean) > RS_MAX_SALES:
                continue
            if len({_unit(s[4]) for s in clean}) > 1:
                continue
            if any(b[1] - a[1] < 6 for a, b in zip(clean, clean[1:])):
                continue
            for a, b in zip(clean, clean[1:]):
                gap = b[1] - a[1]
                if gap < RS_MIN_MONTHS or (starts is not None and not starts(a)):
                    continue
                y = math.log(b[2] / a[2])
                if abs(y) / (gap / 12) > RS_MAX_LOG_RATE:
                    continue
                t1, t2 = periods - 1 - (end - a[1]) // 12, periods - 1 - (end - b[1]) // 12
                if t1 < 0:
                    continue
                pairs.append((t1, t2, y, b[3]))
    return pairs, periods


def _unit(address):
    a = address.lower()
    for sep in ("#", ","):
        if sep in a:
            return "".join(ch for ch in a.rsplit(sep, 1)[1] if ch.isalnum())
    return ""


def repeat_growth(pairs, periods, min_pairs=RS_MIN_PAIRS, min_half=RS_MIN_HALF):
    """Index changes over the latest year and five years (in %), or None where the data fall short of the minimums."""
    levels, half = stats.repeat_sales_index([p[:3] for p in pairs], periods)
    last = periods - 1

    def change(back):
        then = last - back
        if len(pairs) < min_pairs or then < 0 or half[last] < min_half or half[then] < min_half:
            return None
        if levels[last] is None or levels[then] is None:
            return None
        return round((levels[last] / levels[then] - 1) * 100, 1)

    return change(1), change(5), levels, half


LISTINGS_MIN_COVERAGE = 0.6   # share of an area's sales that must lie in ZIP codes with listing figures
LISTINGS_YOY_COVERAGE = 0.8   # share of that covered weight that must have a year-earlier figure too
# Below these the figure is still given but marked a small sample (`thin`), and the page says so
CUT_MIN_LISTINGS = 50         # a price-cut share resting on fewer listings than this (it swings by 10+ points)
ACTIVE_YOY_MIN_PREV = 20      # a change in homes for sale when the ZIPs held fewer than this a year ago (their own counts)
NEW_SHARE_MIN_ACTIVE = 10     # a newly listed share when fewer homes than this are shown for sale
LISTING_FIELDS = (("active", "active", True), ("new", "newListings", True), ("price", "listPrice", False), ("cut", "priceCutShare", False))


def _num(v):
    return float(v) if v not in (None, "") else None


def listing_figures(zips, listings, zip_sales=None):
    """Zillow's per-ZIP listing figures mapped onto one area, weighted by where the area's recent sales are.

    `zips` counts the area's last-12-month sales per ZIP. Counts (active and new listings) are apportioned: each ZIP
    contributes its count times the share of that ZIP's sales (`zip_sales`, citywide) that fall in this area; with no
    `zip_sales` each ZIP counts in full, which is right for the whole city. Prices and shares are sales-weighted means.
    A figure is left out when under 60% of the area's sales lie in ZIPs that have it; the change on a year is worked
    out over the ZIPs that have both months, and only when they hold 80% of that weight. The price-cut share is a
    percentage and its change is in percentage points.

    The change in homes for sale and the price-cut share are left unrounded, so the page rounds each once. `newShare`
    (0-1, unrounded) is newly listed over for sale from the unrounded counts, both summed over only the ZIPs that have
    both; none where newly listed exceeds them. A figure resting on few homes is kept and named in `thin` (present only
    when not empty), so the page marks it a small sample: the change in homes for sale when the ZIPs' own counts a year
    ago total under 20, the newly listed share under 10 homes shown for sale, the price-cut share under 50 homes for
    sale (unrounded), and its change without 50 in both months. A change with no year-ago count, or a zero one, is
    left out.
    """
    total = sum(zips.values())
    if not total or not listings:
        return None
    have_any = sum(n for z, n in zips.items() if z in listings and _num(listings[z].get("active")) is not None)
    if have_any / total < LISTINGS_MIN_COVERAGE:
        return None
    out = {"month": next(listings[z]["month"] for z in zips if z in listings), "coverage": round(have_any / total * 100)}

    def level(field, pool, key, apportion):
        if apportion:
            return sum(_num(listings[z][key]) * (n / zip_sales[z] if zip_sales else 1) for z, n in pool.items())
        return sum(_num(listings[z][key]) * n for z, n in pool.items()) / sum(pool.values())

    raw = {}                      # unrounded levels: the shares and floors below are worked out from these
    thin = []                     # figures resting on few homes: shown, marked a small sample
    for field, name, apportion in LISTING_FIELDS:
        have = {z: n for z, n in zips.items() if z in listings and _num(listings[z].get(field)) is not None}
        if sum(have.values()) / total < LISTINGS_MIN_COVERAGE:
            out[name] = out[f"{name}YoY"] = None
            continue
        now = level(field, have, field, apportion)
        both = {z: n for z, n in have.items() if _num(listings[z].get(f"{field}_prev")) is not None}
        yoy = None
        if both and sum(both.values()) / sum(have.values()) >= LISTINGS_YOY_COVERAGE:
            a, b = level(field, both, field, apportion), level(field, both, f"{field}_prev", apportion)
            raw[f"{field}_prev"] = b
            if field == "cut":
                yoy = round((a - b) * 100, 1)
            elif field == "active":       # left unrounded: the page rounds it once; a small sample on a thin base
                base = sum(_num(listings[z]["active_prev"]) for z in both)
                yoy = (a / b - 1) * 100 if b and base else None
                if yoy is not None and base < ACTIVE_YOY_MIN_PREV:
                    thin.append("activeYoY")
            else:
                yoy = pct_change(a, b)
        raw[field] = now
        out[name] = now * 100 if field == "cut" else round(now)    # the cut share unrounded: the page rounds it once
        out[f"{name}YoY"] = yoy
    act, new = raw.get("active"), raw.get("new")
    if act is not None and new is not None:       # the share only over ZIPs with both counts (the counts shown keep their own)
        both = {z: n for z, n in zips.items() if z in listings and _num(listings[z].get("active")) is not None
                and _num(listings[z].get("new")) is not None}
        act, new = level("active", both, "active", True), level("new", both, "new", True)
    out["newShare"] = new / act if act is not None and new is not None and act > 0 and new <= act else None
    if out["newShare"] is not None and out["active"] < NEW_SHARE_MIN_ACTIVE:
        thin.append("newShare")
    # the price-cut floors count every ZIP's homes for sale; with no count to rest on, no share
    act, prev = raw.get("active"), raw.get("active_prev")
    if not act:
        out["priceCutShare"] = out["priceCutShareYoY"] = None
    if out["priceCutShareYoY"] is not None and not prev:
        out["priceCutShareYoY"] = None
    if out["priceCutShare"] is not None and act < CUT_MIN_LISTINGS:
        thin.append("priceCutShare")
    if out["priceCutShareYoY"] is not None and min(act, prev) < CUT_MIN_LISTINGS:
        thin.append("priceCutShareYoY")
    if thin:
        out["thin"] = thin
    return out


# Buyer competition: Realtor.com's listing views per property by ZIP (context.harvest_attention), mapped onto areas like
# the listing figures and ranked within the city. A neutral attribute: never a grade, a weight or a forecast.
ATTENTION_FIFTH = 0.2         # the tested contrast (tools/scorecard.py): top fifth against bottom fifth
ATTENTION_SHARE = 1 / 3       # shown on the site: top third of the city's areas = "high", bottom third = "low"
ATTENTION_MIN_AREAS = 5       # fewer areas with a figure than this: no levels (a fifth of them is under one area)


def attention_value(zips, attention, field="demand"):
    """An area's buyer-attention figure: the sales-weighted mean of its ZIPs' 3-month demand figure, or None when under
    60% of its sales lie in ZIPs that have one (the listing figures' rule). `field` "views_vs_us" gives the plain
    number behind it: listing views per property as a multiple of the US figure."""
    total = sum(zips.values())
    if not total or not attention:
        return None
    have = {z: n for z, n in zips.items() if z in attention and _num(attention[z].get(field)) is not None}
    if sum(have.values()) / total < LISTINGS_MIN_COVERAGE:
        return None
    return sum(_num(attention[z][field]) * n for z, n in have.items()) / sum(have.values())


def attention_levels(values, fifth=ATTENTION_FIFTH):
    """{key: figure or None} -> {key: "high" | "typical" | "low" | None}, by percentile rank within the city (ties share
    their average rank): above 1 - fifth is high, at or below fifth is low."""
    held = sorted((v, k) for k, v in values.items() if v is not None)
    out = {k: None for k in values}
    n = len(held)
    if n < ATTENTION_MIN_AREAS:
        return out
    i = 0
    while i < n:
        j = i
        while j + 1 < n and held[j + 1][0] == held[i][0]:
            j += 1
        pct = (i + j + 2) / 2 / n
        for _, k in held[i:j + 1]:
            out[k] = "high" if pct > 1 - fifth else "low" if pct <= fifth else "typical"
        i = j + 1
    return out


def listing_series(zips, listings):
    """Citywide monthly series for a sparkline: active listings summed over ZIPs with a full series, list price sales-weighted."""
    def series(z, field):
        return [_num(v) for v in (listings[z].get(f"{field}_s") or "").split(";")]

    pool = {z: n for z, n in zips.items() if z in listings and listings[z].get("active_s")}
    if not pool:
        return None
    length = max(len(series(z, "active")) for z in pool)
    full = [series(z, "active") for z in pool]
    full = [v for v in full if len(v) == length and None not in v]
    price = []
    for i in range(length):
        pts = [(v[i], n) for v, n in ((series(z, "price"), n) for z, n in pool.items()) if len(v) == length and v[i] is not None]
        price.append(round(sum(v * n for v, n in pts) / sum(n for _, n in pts)) if pts else None)
    end = next(iter(listings.values()))["month"]
    return {"months": [shift(end, i - length + 1) for i in range(length)],
            "active": [round(sum(v[i] for v in full)) for i in range(length)] if full else None, "listPrice": price}


def outline_key(name, keys):
    """The area key for an outline's name ("OHARE" -> "Ohare|"), matched case-insensitively on the part before "|"."""
    low = {k.split("|")[0].lower(): k for k in keys}
    return low.get((name or "").strip().lower())


def make_catchment(store, city, areas, geo):
    """point -> area key or None: which area a resident or an incident counts in.

    Where the city's official outlines are held (Philadelphia neighbourhoods, Chicago community areas), a point counts
    in the outline it falls in, and a point outside every outline (outside the city) counts nowhere. Elsewhere (New
    York) each area's catchment is everything nearer to its centre (the middle of its recent sales) than to any other
    area's, within reach of where its sales happen."""
    cfg = CITIES[city]
    spec = cfg.get("outlines") or cfg.get("boundaries")
    path = store.boundary_path(city)
    if cfg.get("places") and os.path.exists(places_path(store, city)):
        return by_place(store, city, cfg, areas, geo)
    if spec and os.path.exists(path):
        locator = Locator(path, spec["name"])
        keys = [a["key"] for a in areas]
        names = {}

        def by_outline(point):
            name = locator.find(point[0], point[1])
            if name not in names:
                names[name] = outline_key(name, keys) if name else None
            return names[name]
        by_outline.kind = "outlines"
        return by_outline
    centres = [(a["key"], geo[a["key"]]) for a in areas if geo[a["key"]]["centre"]]

    def nearest(point):
        best, best_d = None, 1e9
        for key, g in centres:
            d = km(point, g["centre"])
            if d < best_d:
                best, best_d = key, d
        return best if best and best_d <= max(1.0, 1.6 * geo[best]["radius"]) else None
    nearest.kind = "nearest"
    return nearest


def places_path(store, city):
    return os.path.join(store.root, "_lookups", f"{city}_places.geojson")


def zcta_path(store, city):
    return os.path.join(store.root, "_lookups", f"{city}_zctas.geojson")


def by_place(store, city, cfg, areas, geo):
    """Catchments for areas that are pieces of several towns (Alameda County): a point counts only in the town whose
    Census outline holds it, so no resident or incident is counted across a city line (each police department reports
    its own city only). Within the town it counts in the area of the ZIP code whose outline (Census ZIP code tabulation
    areas, context.harvest_places) holds it: "Oakland 94611|" covers the ZIP's ground inside Oakland, the same ground its
    name, rents and listings describe. A point in a ZIP the town has no area for (a campus or industrial ZIP with no
    sales), or with no ZIP outline held, counts in the town's nearest area. A point in no town's outline
    (unincorporated land) or in a town with no area of its own (Sunol) counts in the nearest unincorporated area
    (cfg["unincorporated"]), within reach of where that area's sales are, or nowhere."""
    locator = Locator(places_path(store, city), cfg["places"]["name"])
    zpath = zcta_path(store, city)
    zips = Locator(zpath, cfg["places"].get("zip_name", "ZCTA5")) if os.path.exists(zpath) else None
    town_of = cfg["area_town"]
    uninc = set(cfg.get("unincorporated", ()))
    by_town = defaultdict(list)
    keys = set()
    for a in areas:
        g = geo[a["key"]]
        keys.add(a["key"])
        if g["centre"]:
            by_town[town_of(a["key"])].append((a["key"], g))
    loose = [x for t in uninc for x in by_town.get(t, [])]

    def nearest(point):
        place = locator.find(point[0], point[1])
        if zips is not None and place in by_town and len(by_town[place]) > 1:
            z = zips.find(point[0], point[1])
            if z and f"{place} {z}|" in keys:
                return f"{place} {z}|"
        pool, capped = (by_town[place], False) if place in by_town else (loose, True)
        best, best_d = None, 1e9
        for key, g in pool:
            d = km(point, g["centre"])
            if d < best_d:
                best, best_d = key, d
        if best and capped and best_d > max(1.0, 1.6 * geo[best]["radius"]):
            return None
        return best
    nearest.kind = "places and ZIP outlines" if zips is not None else "places"
    return nearest


def rent_zip_share(zips, zip_sales):
    """The area's own share of the sales in the ZIP codes its rent comes from, weighted as the rent is (by the area's
    sales per ZIP), in %. A ZIP-wide rent says little about an area that holds a small part of its ZIP."""
    total = sum(n for z, n in zips.items() if zip_sales.get(z))
    if not total:
        return None
    return round(sum(n / total * n / zip_sales[z] for z, n in zips.items() if zip_sales.get(z)) * 100)


def town_of_key(city, key):
    """The town an area lies in, by its key (cities.py "area_town"), or None where areas are not split by town."""
    fn = CITIES[city].get("area_town")
    return fn(key) if fn else None


def incident_cover(city):
    """key -> True where the city's incident data covers the area: every area, unless the data covers only some towns
    (CRIME[city]["covers"]: Alameda County's Oakland, Berkeley and the Sheriff's unincorporated communities)."""
    towns = CRIME.get(city, {}).get("covers")
    if not towns:
        return lambda key: True
    towns = set(towns)
    return lambda key: town_of_key(city, key) in towns


def price_year(cfg, rows):
    """The calendar year a yield's rent is taken from where it must match the prices' year (cfg "yield_rent_year":
    "price"): the year of the 12 months of sales behind the area figures, when they are one calendar year; else None
    (no yield rather than a mismatched one)."""
    if cfg.get("yield_rent_year") != "price" or not rows:
        return None
    months = {r["month"] for r in rows}
    years = {m[:4] for m in months}
    return int(years.pop()) if len(years) == 1 else None


def violent_note(city, state):
    """The short label beside every violent figure (CRIME[city]["violent_note"]), or None. A note naming {violent}
    (Norfolk) is filled from the share of violent incidents the latest harvest left out (state "crime_unplaced"),
    rounded; with no such count held it is not shown."""
    note = CRIME.get(city, {}).get("violent_note")
    if not note or "{" not in note:
        return note
    share = (state.get("crime_unplaced") or {}).get("violent")
    return note.format(violent=round(share)) if share is not None else None


def expected_count(residents, rate):
    """Incidents an area of `residents` would have in 12 months at `rate` per person, one decimal (None without both)."""
    return round(residents * rate, 1) if residents and rate is not None else None


def add_context(store, city, areas, geo, last12, city_median):
    """Attach reported crime, residents and rent to each area.

    Residents and incidents are counted in the same catchments (make_catchment), so the rate between them is
    consistent.
    """
    nearest = make_catchment(store, city, areas, geo)
    groups = store.read_lookup(f"{city}_population")
    tally = {a["key"]: {"pop": 0, "violent_cur": 0, "property_cur": 0, "violent_prev": 0, "property_prev": 0,
                        "change_cur": 0, "change_prev": 0} for a in areas}
    for g in groups.values():
        key = nearest((float(g["lat"]), float(g["lon"])))
        if key:
            tally[key]["pop"] += int(g["pop"])
    crime = store.read_lookup(f"{city}_crime")
    lagged = any(c.get("change_cur") not in (None, "") for c in crime.values())   # a city whose change uses earlier windows
    change_without = CRIME.get(city, {}).get("change_without", ())   # kinds the 1-year change leaves out (Norfolk: shoplifting)
    for cell, c in crime.items():
        la, lo = cell.split(",")
        key = nearest((float(la), float(lo)))
        if key:
            for k in ("violent_cur", "property_cur", "violent_prev", "property_prev"):
                tally[key][k] += int(c[k])
            if lagged:
                tally[key]["change_cur"] += int(c.get("change_cur") or 0)
                tally[key]["change_prev"] += int(c.get("change_prev") or 0)
            else:      # less any kind the change leaves out (CRIME[city]["change_without"]; none in these cities)
                tally[key]["change_cur"] += int(c["violent_cur"]) + int(c["property_cur"]) - \
                    sum(int(c.get(f"{k}_cur") or 0) for k in change_without)
                tally[key]["change_prev"] += int(c["violent_prev"]) + int(c["property_prev"]) - \
                    sum(int(c.get(f"{k}_prev") or 0) for k in change_without)
    rents = thick_rents(city, store.read_lookup(f"{city}_rents"))

    def rent_for(zips):
        """Zillow's asking rent for an area, weighted by where its recent sales are, and its change on a year."""
        total = sum(zips.values())
        have = {z: n for z, n in zips.items() if z in rents}
        if not total or sum(have.values()) / total < 0.5:
            return None, None
        w = sum(have.values())
        now = sum(int(rents[z]["rent"]) * n for z, n in have.items()) / w
        both = {z: n for z, n in have.items() if rents[z]["rent_prev"]}
        yoy = None
        if both and sum(both.values()) / w >= 0.8:
            yoy = pct_change(sum(int(rents[z]["rent"]) * n for z, n in both.items()), sum(int(rents[z]["rent_prev"]) * n for z, n in both.items()))
        return round(now), yoy

    tracts = store.read_lookup(f"{city}_census_rents")
    shares = rentpic.tract_shares(groups, nearest) if tracts else {}
    safmr = store.read_lookup(f"{city}_safmr")

    def rent_picture(zips, tract_share):
        """Asking rent and its change (Zillow), rent paid (Census), and the headline that combines them."""
        asking, yoy = rent_for(zips)
        paid = rentpic.paid_rent(tract_share, tracts) if tract_share else None
        factor = rentpic.roll_factor(zips, rents_zori, paid["year"]) if paid else None
        if paid:
            paid["today"] = round(paid["value"] * factor) if factor and paid["reliable"] else None
        return {"asking": asking, "yoy": yoy, "paid": paid, "hud": rentpic.hud_rents(zips, safmr) if safmr else None,
                "pic": rentpic.blend(asking, paid, factor, average=CITIES[city].get("average_rents", True))}

    cfg = CITIES[city]
    # rent yield on or off for the city (cities.py "rent_yield"); where the prices are of a past year ("yield_rent_year":
    # "price", San Francisco) the yield divides that calendar year's rent by that year's prices, never today's rent
    yield_on = cfg.get("rent_yield", True)
    yield_year = price_year(cfg, last12) if yield_on else None

    def year_picture(zips, tract_share, year):
        """The rent picture as it stood in calendar `year`: Zillow's yearly average asking rent, and the Census
        figure moved to that year by Zillow's own change between the two years."""
        asking = rentpic.asking_in(zips, rents_zori, year)
        if asking is None:      # no asking rent for that year: no yield (a tenants' survey alone runs far below market)
            return None
        paid = rentpic.paid_rent(tract_share, tracts) if tract_share else None
        factor = rentpic.year_factor(zips, rents_zori, paid["year"], year) if paid else None
        return rentpic.blend(asking, paid, factor, average=cfg.get("average_rents", True))

    def put_rent(target, pic, median, then=None):
        b = pic["pic"]
        target["rent"] = b["rent"] if b else None
        target["rentAsking"], target["rentYoY"], target["rentPaid"] = pic["asking"], pic["yoy"], pic["paid"]
        target["rentHud"] = pic["hud"]
        target["rentBasis"] = b["basis"] if b else None
        target["rentLow"], target["rentHigh"] = (b["low"], b["high"]) if b else (None, None)
        target["rentDisagree"] = b["disagree"] if b else None
        y = (lambda r: round(r * 12 / median * 100, 1) if r and median and yield_on else None)
        if yield_year:          # the yield's rent is the prices' year's (then), shown with its year
            target["yieldRent"], target["yieldYear"] = (then["rent"] if then else None), yield_year
            b = then
        target["yield"] = y(b["rent"]) if b else None
        target["yieldLow"], target["yieldHigh"] = (y(b["low"]), y(b["high"])) if b and b["low"] != b["high"] else (None, None)

    rents_zori = rents
    listings = store.read_lookup(f"{city}_listings")
    attention = store.read_lookup(f"{city}_attention")
    zip_sales = Counter(r["zip"] for r in last12 if r["zip"])
    add_context.nearest = nearest
    # incident data may cover only some towns (Alameda County: CRIME[city]["covers"]); areas elsewhere get no incident
    # figure and stay out of every incident total, rate and shrink target (they are not "zero")
    covered = incident_cover(city)
    rated = [a for a in areas if crime and covered(a["key"]) and tally[a["key"]]["pop"] >= MIN_RESIDENTS]
    swing = CRIME.get(city, {}).get("swing")      # None: no incident data held for the city (nothing is rated)
    area_trend = CRIME.get(city, {}).get("area_trend", True)   # False: areas' 1-year changes are shown plain, never marked
    # Small catchments give noisy rates: shrink each toward the rate across all rated areas (global empirical Bayes)
    shrunk, overall = {}, {}
    # a city whose data give no usable violent count (Alameda County: CRIME[city]["violent"] empty) rates property only
    kinds = ("violent", "property") if CRIME.get(city, {}).get("violent", True) else ("property",)
    for kind in kinds:                            # both per resident
        counts = [tally[a["key"]][f"{kind}_cur"] for a in rated]
        pops = [tally[a["key"]]["pop"] for a in rated]
        est, overall[kind], _, _ = stats.eb_rates(counts, pops)
        shrunk[kind] = {a["key"]: v for a, v in zip(rated, est)}
    property_floor = PROPERTY_FLOOR.get(city) if rated else None
    rated_keys = {a["key"] for a in rated}
    # the city's own change over the areas a change can be shown for: an area's change is shown against it
    city_change = stats.city_change([(tally[a["key"]]["change_cur"], tally[a["key"]]["change_prev"]) for a in rated])
    crime_areas = rent_areas = listing_areas = 0
    for a in areas:
        t = tally[a["key"]]
        ok = a["key"] in rated_keys
        a["residents"] = t["pop"] or None
        if crime and not covered(a["key"]):
            a["incidentData"] = False      # the town publishes no open incident data (not a count of zero)
        for kind in ("violent", "property"):
            if kind not in kinds:
                a[f"{kind}Rate"] = a[f"{kind}Raw"] = a[f"{kind}Count"] = a[f"{kind}Expected"] = None
                continue
            seen = ok and t[f"{kind}_cur"] > 0      # no incident placed in the area on the year: no rate (N/A), not a shrunk guess
            a[f"{kind}Rate"] = round(shrunk[kind][a["key"]] * 1000, 1) if seen else None
            a[f"{kind}Raw"] = round(t[f"{kind}_cur"] / t["pop"] * 1000, 1) if seen else None
            a[f"{kind}Count"] = t[f"{kind}_cur"] if ok else None
            # incidents the area would have at the rate across all rated areas (the rate its own is pulled toward):
            # its size, not its outcome. The site draws the grade hollow (rough) only where both this and the own count
            # are under the grade floor (violent 50, property PROPERTY_FLOOR): a small area with few incidents. A large
            # area with a genuinely low count is not called thin.
            a[f"{kind}Expected"] = expected_count(t["pop"], overall[kind]) if ok else None
        a["propertyMin"] = property_floor if ok else None      # the city's grade floor, carried so the site can gate the grade
        if ok:
            a["crimeTrend"], a["crimeYoY"] = stats.swing_trend(t["change_cur"], t["change_prev"], swing, city=city_change)
            if not area_trend:      # the city marks no area up or down (CRIME[city]["area_trend"]): every area neutral
                a["crimeTrend"], a["crimeYoY"] = "flat", None
            a["crimeChange"] = stats.raw_change(t["change_cur"], t["change_prev"])   # always shown; crimeTrend says if it is beyond the usual swing
            a["crimeChangeFewest"] = min(t["change_cur"], t["change_prev"])           # the thinner year, for "only N incidents"
        else:
            a["crimeTrend"], a["crimeYoY"], a["crimeChange"], a["crimeChangeFewest"] = None, None, None, None
        put_rent(a, rent_picture(geo[a["key"]]["zips"], shares.get(a["key"])), a.get("yieldPrice"),
                 year_picture(geo[a["key"]]["zips"], shares.get(a["key"]), yield_year) if yield_year else None)
        a["netYield"] = round(a["yield"] * NET_SHARE, 1) if a["yield"] is not None else None
        crime_areas += ok
        rent_areas += a["rent"] is not None
        a["rentZipShare"] = rent_zip_share(geo[a["key"]]["zips"], zip_sales) if a["rent"] is not None else None
        a["listings"] = listing_figures(geo[a["key"]]["zips"], listings, zip_sales)
        listing_areas += a["listings"] is not None
        a["buyerAttention"] = attention_value(geo[a["key"]]["zips"], attention)
    levels = attention_levels({a["key"]: a["buyerAttention"] for a in areas}, ATTENTION_SHARE)
    for a in areas:
        a["buyerCompetition"] = levels[a["key"]]
        if a["buyerAttention"] is not None:
            a["buyerAttention"] = round(a["buyerAttention"], 1)
    # the plain number behind the level: views per listing as a multiple of the US figure, and the area's place by it
    for a in areas:
        v = attention_value(geo[a["key"]]["zips"], attention, "views_vs_us") if a["buyerCompetition"] else None
        a["buyerViews"] = round(v, 2) if v is not None else None
    ranked = sorted((a for a in areas if a["buyerViews"] is not None), key=lambda a: -a["buyerViews"])
    for a in areas:
        a["buyerRank"] = None
    for i, a in enumerate(ranked):
        a["buyerRank"] = i + 1
    buyer_views = sorted(a["buyerViews"] for a in ranked)

    city_listings = listing_figures(zip_sales, listings)
    if city_listings:
        city_listings["series"] = listing_series(zip_sales, listings)
    pop = sum(t["pop"] for t in tally.values())
    # incident totals and the rate across the city: covered areas only (their residents and their incidents)
    cov = {k: t for k, t in tally.items() if covered(k)}
    cov_pop = sum(t["pop"] for t in cov.values())
    city_share = Counter()        # every tract, counted with the share of it inside some area's catchment
    for sh in shares.values():
        city_share.update(sh)
    city_pic = {**yield_basis(last12)}
    put_rent(city_pic, rent_picture(zip_sales, dict(city_share)), city_pic["yieldPrice"],
             year_picture(zip_sales, dict(city_share), yield_year) if yield_year else None)
    if not city_pic["rentHud"] and "metro" in safmr:       # no ZIP-level FMRs (New York): the metro-wide one, labelled so
        m = safmr["metro"]
        beds = {str(i): int(m[f"b{i}"]) for i in range(5) if m.get(f"b{i}")}
        city_pic["rentHud"] = {"year": m.get("year") or None, "beds": beds, "metroWide": True} if beds else None
    state = store.read_state().get(city, {})
    # the city as a whole: shown when beyond chance alone (the areas' usual swing is a spread between areas)
    city_trend, city_yoy = stats.swing_trend(sum(t["change_cur"] for t in cov.values()),
                                             sum(t["change_prev"] for t in cov.values()), 0.0) if crime else (None, None)
    return {
        "crimeAreas": crime_areas, "rentAreas": rent_areas, "residents": pop or None,
        "crimeThrough": state.get("crime_through") if crime else None,
        # the 1-year change compares the 12 months to this month with the 12 before (earlier than crimeThrough where
        # the latest months are still filling in)
        "crimeChangeThrough": (state.get("crime_change_through") if lagged else state.get("crime_through")) if crime else None,
        "catchments": nearest.kind,
        "violentRate": round(sum(t["violent_cur"] for t in cov.values()) / cov_pop * 1000, 1) if cov_pop and crime and "violent" in kinds else None,
        # a short label beside every violent figure where the open file leaves some reports out (San Francisco)
        **({"violentNote": note} if (note := violent_note(city, state)) and crime and "violent" in kinds else {}),
        "propertyRate": round(sum(t["property_cur"] for t in cov.values()) / cov_pop * 1000, 1) if cov_pop and crime else None,
        # the incidents behind the two rates (every listed area's catchment, rated or not), shown beside them
        "violentTotal": sum(t["violent_cur"] for t in cov.values()) if cov_pop and crime and "violent" in kinds else None,
        "propertyTotal": sum(t["property_cur"] for t in cov.values()) if cov_pop and crime else None,
        "propertyMin": property_floor if crime else None,
        "crimeYoY": city_yoy, "crimeTrend": city_trend,
        # the kinds the 1-year change leaves out, in words ("excl. shoplifting"), shown beside every 1-year change
        **({"crimeAreaTrend": False} if crime and not area_trend else {}),
        **({"crimeChangeNote": "excl. " + " and ".join(KIND_WORDS[k] for k in CRIME[city]["change_without"])}
           if crime and CRIME.get(city, {}).get("change_without") else {}),
        "crimeChange": stats.raw_change(sum(t["change_cur"] for t in cov.values()), sum(t["change_prev"] for t in cov.values())) if crime else None,
        # where incident data covers only some towns: which (the rest show "no open incident data") and their residents
        **({"incidentTowns": CRIME[city]["covers"], "incidentResidents": cov_pop or None,
            "incidentNone": sorted({town_of_key(city, a["key"]) for a in areas if not covered(a["key"])})}
           if crime and CRIME.get(city, {}).get("covers") else {}),
        **({"yieldOff": True} if not yield_on else {}),
        **({"yieldYear": yield_year} if yield_year else {}),
        **city_pic, "rentMonth": next(iter(rents_zori.values()))["month"] if rents_zori else None,
        "attentionMonth": next(iter(attention.values()))["month"] if attention else None,
        "attentionAreas": sum(1 for a in areas if a["buyerCompetition"]),
        "buyerViews": round(median(buyer_views), 2) if buyer_views else None,   # the typical area's multiple
        "buyerRanked": len(buyer_views),
        "listingAreas": listing_areas, "listings": city_listings,   # build_city moves "listings" into overview.json
    }


def build_grid(store, city, rows, since_month, nearest, area_index):
    """A ~500 m grid for the compare map: reported incidents and typical sale price in each cell."""
    cells = {}
    for key, c in store.read_lookup(f"{city}_crime").items():
        la, lo = key.split(",")             # a finer incident grid (Philadelphia) is summed into the map's ~500 m cells
        key = f"{round(float(la) * 200) / 200:.3f},{round(float(lo) * 200) / 200:.3f}"
        cell = cells.setdefault(key, {"v": 0, "p": 0, "b": 0})
        cell["v"] += int(c["violent_cur"]); cell["p"] += int(c["property_cur"])
        cell["b"] += int(c["violent_prev"]) + int(c["property_prev"])
    prices = defaultdict(list)
    for r in rows:
        if r["lat"] is not None and r["month"] >= since_month:
            prices[f"{round(r['lat'] * 200) / 200:.3f},{round(r['lon'] * 200) / 200:.3f}"].append(r["price"])
    for key, values in prices.items():
        if len(values) >= 4:
            cells.setdefault(key, {"v": 0, "p": 0, "b": 0}).update(m=round(median(values)), n=len(values))
    out = {k: [] for k in ("lat", "lon", "violent", "property", "before", "price", "sales", "area")}
    for key in sorted(cells):
        c = cells[key]
        la, lo = key.split(",")
        out["lat"].append(float(la)); out["lon"].append(float(lo))
        out["violent"].append(c["v"]); out["property"].append(c["p"]); out["before"].append(c["b"])
        out["price"].append(c.get("m")); out["sales"].append(c.get("n", 0))
        out["area"].append(area_index.get(nearest((float(la), float(lo))), -1))
    return out


def area_label(cfg, key):
    if cfg["area_by"] == "zip":
        return cfg["area_names"].get(key, f"ZIP {key}"), key
    name, _, group = key.partition("|")
    return cfg.get("area_names", {}).get(name, name), group   # display override (see cities.py); the key is unchanged


YIELD_FLOOR = 50000    # sales below this are mostly homes needing work: left out of the price a yield divides by
APARTMENT_TYPES = (CONDO, COOP)


def yield_basis(rows):
    """The typical sale price a rent yield divides by (sales of YIELD_FLOOR and up), the share of sales under the floor
    and the share that are condos or co-ops (whose monthly fees a gross yield ignores), in %."""
    n = len(rows)
    kept = sorted(r["price"] for r in rows if r["price"] >= YIELD_FLOOR)
    return {
        "yieldPrice": round(quantile(kept, 0.5)) if len(kept) >= MIN_N else None,
        "under50kShare": round(sum(r["price"] < YIELD_FLOOR for r in rows) / n * 100) if n else None,
        "apartmentShare": round(sum(r["type"] in APARTMENT_TYPES for r in rows) / n * 100) if n else None,
    }


def window_stats(rows):
    prices = sorted(r["price"] for r in rows)
    ppsf = sorted(r["ppsf"] for r in rows if r["ppsf"])
    return {
        "n": len(prices),
        "median": round(quantile(prices, 0.5)) if len(prices) >= MIN_N else None,
        "ppsf": round(quantile(ppsf, 0.5)) if len(ppsf) >= MIN_N else None,
        "nPpsf": len(ppsf),
    }


def hide_provisional(t, months, year):
    """Blank one home type's price figures (series points and headline levels) for months in a provisional `year`;
    its sale counts stay."""
    for i, m in enumerate(months):
        if m[:4] >= year:
            for k in ("median", "p25", "p75", "ppsf"):
                t["series"][k][i] = None
    if months and months[-1][:4] >= year:
        for k in ("median", "medianYoY", "ppsf", "ppsfYoY", "median12", "ppsf12", "median12YoY"):
            t["kpi"][k] = None
        t["hist"]["counts"] = [0] * len(t["hist"]["counts"])


def build_city(store, city, out_dir):
    cfg = CITIES[city]
    rows = load(store, city)
    if not rows:
        return None
    rows.sort(key=lambda r: r["date"])
    latest = rows[-1]["date"]
    months = month_range(rows[0]["month"], latest[:7])
    midx = {m: i for i, m in enumerate(months)}
    counts = [0] * len(months)
    for r in rows:
        counts[midx[r["month"]]] += 1
    end = last_complete_month(months, counts)
    recent_months = sales_by_month(months, counts)
    months = months[:end + 1]
    through = months[-1]
    cur3, prev3 = (shift(through, -2), through), (shift(through, -14), shift(through, -12))
    cur12, prev12 = (shift(through, -11), through), (shift(through, -23), shift(through, -12))
    old12 = (shift(through, -71), shift(through, -60))
    # a city whose counts are not market volume (San Francisco: sales seen in the tax roll) publishes no change in the
    # number of sales; one whose newest sale year is provisional publishes no area-level counts or multi-family medians
    # for it (the 12-month window then lies in that year)
    no_volume = bool(cfg.get("counts_not_volume"))
    # Alameda County: prices are recorded from this day on and inferred from the tax roll before it
    recorded_from = min((r["date"] for r in rows if r["source"] != ROLL_PRICE), default=None) if cfg.get("mixed_prices") else None
    provisional = latest[:4] if cfg.get("provisional_newest_year") else None
    # Alameda County: the day the county last updated its transfer list, the snapshot the newest sales come from
    list_as_of = cfg["list_as_of"](store.read_state().get(city, {})) if cfg.get("list_as_of") else None
    counts_hidden = provisional is not None and cur12[1][:4] >= provisional
    # every change between two periods compares like with like (PriceBasis): across the day recorded prices begin,
    # tax-roll estimates at both ends
    pb = PriceBasis(recorded_from[:7] if recorded_from else None, load.estimates if recorded_from else ())

    def within(r, win):
        return win[0] <= r["month"] <= win[1]

    # ---- citywide series and headline numbers, per home type ----
    present = [t for t in TYPES if any(r["type"] == t for r in rows)]
    overview_types = {}
    for label in [ALL] + present:
        subset = [r for r in rows if label == ALL or r["type"] == label]
        by_month = defaultdict(list)
        for r in subset:
            by_month[r["month"]].append(r)
        series = {k: [] for k in ("median", "p25", "p75", "count", "ppsf")}
        for m in months:
            group = by_month.get(m, [])
            prices = sorted(r["price"] for r in group)
            ppsf = sorted(r["ppsf"] for r in group if r["ppsf"])
            ok = len(prices) >= MIN_N
            series["count"].append(len(prices))
            series["median"].append(round(quantile(prices, 0.5)) if ok else None)
            series["p25"].append(round(quantile(prices, 0.25)) if ok else None)
            series["p75"].append(round(quantile(prices, 0.75)) if ok else None)
            series["ppsf"].append(round(quantile(ppsf, 0.5)) if len(ppsf) >= MIN_N else None)
        tkey = None if label == ALL else label
        rows3 = [[r for r in subset if within(r, w)] for w in (cur3, prev3)]
        last12 = [r for r in subset if within(r, cur12)]
        rows12 = [last12, [r for r in subset if within(r, prev12)]]
        now3, now12 = window_stats(rows3[0]), window_stats(last12)
        # the changes: like with like (basis); None where there is none
        c3, c12 = pb.pair(rows3, (cur3, prev3), type=tkey), pb.pair(rows12, (cur12, prev12), type=tkey)
        none = {"n": 0, "nPpsf": 0}
        a3, was3 = (window_stats(c3[0]), window_stats(c3[1])) if c3 else (none, none)
        a12, was12 = (window_stats(c12[0]), window_stats(c12[1])) if c12 else (none, none)
        prices12 = sorted(r["price"] for r in last12)
        step = nice_step((quantile(prices12, 0.95) or 1) / 14)
        edges = [step * i for i in range(16)]
        hist = [0] * 16
        for p in prices12:
            hist[min(15, p // step)] += 1
        overview_types[label] = {
            "series": series,
            "kpi": {
                # a year-on-year figure needs enough sales on both sides to mean anything
                "median": now3["median"], "medianYoY": pct_change(a3["median"], was3["median"]) if min(a3["n"], was3["n"]) >= 30 else None,
                # ...counted in sales with a floor area (condos and co-ops seldom have one)
                "ppsf": now3["ppsf"], "ppsfYoY": pct_change(a3["ppsf"], was3["ppsf"]) if min(a3["nPpsf"], was3["nPpsf"]) >= 30 else None,
                "sales12": now12["n"], "salesYoY": pct_change(a12["n"], was12["n"]) if pb.counts_comparable(cur12, prev12) else None,
                "median12": now12["median"], "ppsf12": now12["ppsf"],
                # the 12-month median against the 12 months before: the figure the Areas and Market area views use
                "median12YoY": pct_change(a12["median"], was12["median"]) if min(a12["n"], was12["n"]) >= 30 else None,
            },
            "hist": {"edges": edges, "counts": hist},
        }
        if no_volume:
            overview_types[label]["kpi"]["salesYoY"] = None
        if provisional and label == MULTI:
            hide_provisional(overview_types[label], months, provisional)
        if recorded_from and label != ALL and cfg.get("estimated_types") is not None and label not in cfg["estimated_types"]:
            # Alameda County condos: their estimates ran too low, so their own series starts at recorded prices
            for i, m in enumerate(months):
                if m < recorded_from[:7]:
                    for k in ("median", "p25", "p75", "ppsf"):
                        overview_types[label]["series"][k][i] = None

    # ---- areas ----
    by_area = defaultdict(list)
    for r in rows:
        if r["key"]:
            by_area[r["key"]].append(r)
    quarters = sorted({quarter(m) for m in months if m[:4] >= str(int(through[:4]) - 6)})
    # only quarters fully inside the complete range
    quarters = [q for q in quarters if shift(f"{q[:4]}-{int(q[-1]) * 3:02d}", 0) <= through]
    # ---- repeat sales: pairs built once for the city, then grouped by area ----
    # (a pair spanning the day recorded prices begin compares two tax-roll estimates: repeat_pairs, PriceBasis)
    pairs, periods = repeat_pairs(rows, through, pb.switch, pb.est)
    pairs_by_area = defaultdict(list)
    for p in pairs:
        if p[3]:
            pairs_by_area[p[3]].append(p)
    city_g1, city_g5, city_levels, city_half = repeat_growth(pairs, periods)
    repeat_index = None
    if any(v is not None for v in city_levels):
        first = next(i for i, v in enumerate(city_levels) if v is not None)
        repeat_index = {
            "years": [shift(through, -12 * (periods - 1 - t)) for t in range(first, periods)],   # end month of each 12-month period
            "index": [round(v / city_levels[first] * 100, 1) if v is not None else None for v in city_levels[first:]],
            "halfPairs": city_half[first:], "pairs": len(pairs), "growth1": city_g1, "growth5": city_g5,
        }

    areas, area_medians, area_index, geo, g5_noise, g1_noise, g1_samples, g5_samples = [], {}, {}, {}, {}, {}, {}, {}
    for key, group in by_area.items():
        last12 = [r for r in group if within(r, cur12)]
        if len(last12) < AREA_MIN_SALES:
            continue
        prev_rows = [r for r in group if within(r, prev12)]
        now12 = window_stats(last12)
        old_rows = [r for r in group if within(r, old12)]
        # the changes, like with like (PriceBasis): the area's 1-year and 5-year windows, or None
        c1 = pb.pair([last12, prev_rows], (cur12, prev12), key=key)
        c5 = pb.pair([last12, old_rows], (cur12, old12), key=key)
        n1, b1 = c1 if c1 else ([], [])
        n5, b5 = c5 if c5 else ([], [])
        a12, was12 = window_stats(n1), window_stats(b1)
        by_q = defaultdict(list)
        for r in group:
            by_q[quarter(r["month"])].append(r["price"])
        located = [r for r in group if r["lat"] is not None and r["month"] >= shift(through, -35)]
        name, sub = area_label(cfg, key)
        mix = Counter(r["type"] for r in last12)
        for t in present:   # medians per type for the "vs area" signal on each sale
            ws = window_stats([r for r in last12 if r["type"] == t])
            if ws["n"] >= 8:
                area_medians[(key, t)] = ws
        centre = (median([r["lat"] for r in located]), median([r["lon"] for r in located])) if located else None
        spread = sorted(km(centre, (r["lat"], r["lon"])) for r in located) if located else []
        geo[key] = {"centre": centre, "radius": max(0.6, quantile(spread, 0.9) or 0), "zips": Counter(r["zip"] for r in last12 if r["zip"])}
        area_index[key] = len(areas)
        low, high = stats.median_ci(sorted(r["price"] for r in last12)) if now12["median"] is not None else (None, None)
        median_yoy = pct_change(a12["median"], was12["median"]) if min(a12["n"], was12["n"]) >= YOY_MIN_SALES else None
        g1_noise[key] = growth1_noise([r["price"] for r in n1], [r["price"] for r in b1]) if median_yoy is not None else None
        yoy_low, yoy_high = growth1_range(g1_noise[key])
        if c1:
            g1_samples[key] = ([r["price"] for r in n1], [r["price"] for r in b1])
        if c5:
            g5_samples[key] = ([r["price"] for r in n5], [r["price"] for r in b5])
        g5_fields, g5_noise[key] = growth5([r["price"] for r in n5], [r["price"] for r in b5])
        change5y = g5_fields["change5y"]
        area_pairs = pairs_by_area.get(key, [])
        g1, g5, _, _ = repeat_growth(area_pairs, periods) if len(area_pairs) >= RS_MIN_PAIRS else (None, None, None, None)
        repeat = g1 is not None
        top_type = mix.most_common(1)[0][0]
        prev_mix = Counter(r["type"] for r in prev_rows)
        areas.append({
            "key": key, "name": name, "group": sub,
            "lat": round(median([r["lat"] for r in located]), 4) if located else None,
            "lon": round(median([r["lon"] for r in located]), 4) if located else None,
            "sales12": now12["n"],
            # the floor area-series.json uses for the same change (area_trends.YOY_FLOOR), so the Areas and Market
            # pages never disagree on whether an area has one
            "salesYoY": pct_change(a12["n"], was12["n"]) if was12["n"] >= YOY_MIN_SALES and not no_volume and pb.counts_comparable(cur12, prev12) else None,
            "median12": now12["median"],
            "medianLow": low, "medianHigh": high,
            "medianYoY": median_yoy, "medianYoYLow": yoy_low, "medianYoYHigh": yoy_high,
            # sales in the thinner of the two 12-month windows behind each change (the site's "only N sales" line)
            # sales in the thinner window, also where the change is too thin to publish ("Only N sales")
            "change1ySales": min(len(n1), len(b1)) if c1 else None,
            "change5ySales": min(len(n5), len(b5)) if c5 else None,
            "ppsf12": now12["ppsf"],
            **g5_fields,   # change5y, change5yLow, change5yHigh; change5yWeight and change1yWeight are set below, once all areas are in
            # same-home figures, shown beside the median changes where enough homes sold twice (never ranked)
            "repeat1": g1, "repeat5": g5,
            # kept for pages that still read them: same-home where available, else the median change
            "growthMethod": "repeat" if repeat else "median", "repeatPairs": len(area_pairs),
            "priceGrowth1": g1 if repeat else median_yoy,
            "priceGrowth5": (g5 if repeat else change5y),
            "zips": [z for z, _ in geo[key]["zips"].most_common(2)],
            "topType": top_type, "topTypeShare": round(mix[top_type] / len(last12) * 100),
            "topTypeSharePrev": round(prev_mix[top_type] / len(prev_rows) * 100) if prev_rows else None,
            **yield_basis(last12),
            "quarterly": [round(median(by_q[q])) if len(by_q.get(q, [])) >= MIN_N else None for q in quarters],
            # Alameda County: the neighbourhood shares behind a name like "Rockridge · Oakland" (% of the area's residential land)
            **({"nameParts": cfg["area_name_parts"][key.split("|")[0]]}
               if key.split("|")[0] in cfg.get("area_name_parts", {}) else {}),
        })
    # both changes weighted one way: each area's bootstrap noise against the real spread from half-samples; the
    # 1-year change is graded and weightable in Find areas, never in a forecast
    growth5_spread = growth5_weights(areas, g5_noise, samples=g5_samples)
    growth1_spread = growth5_weights(areas, g1_noise, field="medianYoY", weight_field="change1yWeight", samples=g1_samples)
    context = add_context(store, city, areas, geo, [r for r in rows if within(r, cur12)], overview_types[ALL]["kpi"]["median12"])
    from . import price_why   # imported here: it builds on this module's helpers
    why = pb.pair([[r for r in rows if r["key"] and within(r, w)] for w in (cur12, prev12)], (cur12, prev12))
    if why and pb.kind(cur12, prev12) == "est":
        why = [[r for r in w if r["key"]] for w in why]
    price_why.describe(city, areas, *(why or ([], [])))
    areas.sort(key=lambda a: -a["sales12"])
    area_index = {a["key"]: i for i, a in enumerate(areas)}

    # ---- recent individual sales ----
    cutoff = (dt.date.fromisoformat(latest) - dt.timedelta(days=RECENT_DAYS)).isoformat()
    recent = [r for r in rows if r["date"] >= cutoff][-RECENT_CAP:][::-1]
    cols = {k: [] for k in ("date", "price", "type", "address", "zip", "area", "sqft", "yb", "beds", "lat", "lon", "vs", "basis", "ratio",
                            "inferred")}
    for r in recent:
        ref = area_medians.get((r["key"], r["type"]))
        vs = basis = None
        if ref and r["ppsf"] and ref["ppsf"]:
            vs, basis = round((r["ppsf"] / ref["ppsf"] - 1) * 100), 1
        elif ref and ref["median"]:
            vs, basis = round((r["price"] / ref["median"] - 1) * 100), 0
        cols["date"].append(r["date"])
        cols["price"].append(r["price"])
        cols["type"].append(TYPES.index(r["type"]))
        cols["address"].append(r["address"])
        cols["zip"].append(r["zip"])
        cols["area"].append(area_index.get(r["key"], -1))
        cols["sqft"].append(r["sqft"])
        cols["yb"].append(r["yb"])
        cols["beds"].append(r["beds"])
        cols["lat"].append(round(r["lat"], 4) if r["lat"] is not None else None)
        cols["lon"].append(round(r["lon"], 4) if r["lon"] is not None else None)
        cols["vs"].append(vs)
        cols["basis"].append(basis)
        cols["ratio"].append(round(r["price"] / r["assessed"] * 100) if r["assessed"] and r["assessed"] >= 10000 else None)
        cols["inferred"].append(1 if r.get("source") == ROLL_PRICE else 0)    # 1: price inferred from the tax roll
    if not any(cols["inferred"]):
        del cols["inferred"]
    if not any(v is not None for v in cols["ratio"]):
        del cols["ratio"]
    if not any(v is not None for v in cols["beds"]):
        del cols["beds"]

    os.makedirs(os.path.join(out_dir, city), exist_ok=True)
    meta = {"city": city, "name": cfg["name"], "through": through, "latestSale": latest,
            **({"priceSource": cfg["price_source"]} if cfg.get("price_source") else {}),
            # every file of a city with inferred prices says so in words, beside priceSource
            **({"priceNote": cfg["price_note"]} if cfg.get("price_note") else {}),
            # the newest sale year, still filling in (San Francisco: late sales come with the next roll)
            **({"provisionalYear": int(provisional)} if provisional else {}),
            # prices recorded from this day, inferred from the tax roll (≈) before it; counts are market volume only
            # from it on
            **({"recordedFrom": recorded_from} if recorded_from else {}),
            **({"listAsOf": list_as_of} if list_as_of else {})}
    _dump(os.path.join(out_dir, city, "overview.json"),
          {**meta, "months": months, "typeOrder": [ALL] + present, "types": overview_types, "repeatIndex": repeat_index,
           "listings": context.pop("listings", None)})
    # citywide price growth to set beside each area's, by both methods so an area is compared like with like
    city_rows = {w: [r for r in rows if within(r, w)] for w in (cur12, prev12, old12)}
    city_c1 = pb.pair([city_rows[cur12], city_rows[prev12]], (cur12, prev12))
    city_c5 = pb.pair([city_rows[cur12], city_rows[old12]], (cur12, old12))
    del city_rows

    def city_change(c):
        return pct_change(*(window_stats(w)["median"] for w in c)) if c else None
    city_growth = {"repeat1": city_g1, "repeat5": city_g5,
                   "median1": city_change(city_c1), "median5": city_change(city_c5),
                   # real spread of the areas' 5-year changes (sd of the log change, noise taken out): behind change5yWeight
                   "spread5": growth5_spread,
                   # the same for the 1-year change in median (behind change1yWeight)
                   "spread1": growth1_spread}
    _dump(os.path.join(out_dir, city, "areas.json"), {**meta, "quarters": quarters, "cityGrowth": city_growth, "areas": areas})
    _dump(os.path.join(out_dir, city, "sales.json"),
          {**meta, "from": recent[-1]["date"] if recent else None, "typeNames": TYPES, "count": len(recent), "columns": cols})
    from . import area_trends   # imported here: it builds on this module's helpers
    _dump(os.path.join(out_dir, city, "area-series.json"),
          {**meta, **area_trends.area_series(rows, areas, months, through, no_volume=no_volume, counts_hidden=counts_hidden,
                                             basis=pb)})
    _dump(os.path.join(out_dir, city, "sold.json"),
          {**meta, **area_trends.sold_summary(rows, areas, through, no_volume=no_volume, counts_hidden=counts_hidden,
                                              basis=pb)})

    write_query_files(out_dir, city, cfg, rows, areas, meta, counts_hidden=counts_hidden)
    # San Francisco: homes sold since the newest roll the prices come from (sources/sf_newer_roll.py): counted, and a
    # few priced one by one; never part of the figures above
    newer = None
    if cfg.get("newer_roll"):
        newer = cfg["newer_roll"](store, store.read_state().get(city, {}), {a["key"].split("|")[0]: a["key"] for a in areas},
                                  dt.date.today().isoformat())
        path = os.path.join(out_dir, city, "newer-roll.json")
        if newer:
            _dump(path, {**meta, **newer})
        elif os.path.exists(path):
            os.remove(path)
    check = load.price_check     # Alameda County: inferred against recorded prices where both exist (sources/alameda.py)
    if check:
        names = area_display_names(cfg, {a["key"][1] for a in check["byArea"]})
        _dump(os.path.join(out_dir, city, "price-check.json"),
              {**meta, **check, "byArea": [{**a, "key": [a["key"][0], names.get(a["key"][1], a["key"][1])]} for a in check["byArea"]]})

    _dump(os.path.join(out_dir, city, "grid.json"), {**meta, "cell": 0.005, "crimeThrough": context["crimeThrough"],
                                                      "columns": build_grid(store, city, rows, shift(through, -23), add_context.nearest, area_index)})

    # ---- what drives price (only where the city has a property-characteristics lookup) ----
    try:
        model.write_city(store, city, rows, out_dir, through, area_names={k: area_label(cfg, k)[0] for k in {r["key"] for r in rows} if k})
    except Exception as e:     # the model is an extra; it must never block the site's other data
        print(f"  model: FAILED {type(e).__name__}: {e}", flush=True)

    # ---- facts for quality checks and the index ----
    last12 = [r for r in rows if within(r, cur12)]
    n12 = max(1, len(last12))
    all_kpi = overview_types[ALL]["kpi"]
    spark = overview_types[ALL]["series"]["median"][-36:]
    return {
        "city": city, "rows": len(rows), "firstSale": rows[0]["date"], "latestSale": latest, "through": through,
        **({"provisionalYear": int(provisional)} if provisional else {}),
        **({"recordedFrom": recorded_from} if recorded_from else {}),
        **({"listAsOf": list_as_of} if list_as_of else {}),
        # index.json carries the summary; the per-area table is in <city>/price-check.json
        **({"priceCheck": {k: v for k, v in check.items() if k != "byArea"}} if check else {}),
        # San Francisco: the newer roll's counts in brief (the rest in <city>/newer-roll.json)
        **({"newerRoll": {"lienYear": newer["lienYear"], "pending": newer["pending"]["total"], "pendingSince": newer["pendingSince"],
                          "datesThrough": newer["datesThrough"], "priced": newer["priced"]["count"]}} if newer else {}),
        "areas": len(areas), "kpi": all_kpi, "spark": spark, "context": context, "byMonth": recent_months,
        "coverage": {
            "zip": round(sum(1 for r in last12 if r["zip"]) / n12 * 100, 1),
            "area": round(sum(1 for r in last12 if r["key"]) / n12 * 100, 1),
            "coordinates": round(sum(1 for r in last12 if r["lat"] is not None) / n12 * 100, 1),
            "sqft": round(sum(1 for r in last12 if r["sqft"]) / n12 * 100, 1),
        },
    }


# ---- query files for the in-browser SQL page (Explore) ----
# price_source: "recorded" (deeds, sales files) or "tax roll" (inferred from the assessor's roll: San Francisco)
QUERY_COLUMNS = ["date", "price", "type", "address", "zip", "area", "sqft", "year_built", "beds", "lat", "lon", "assessed", "parcel",
                 "price_source"]
AREA_COLUMNS = ["area", "area_group", "sales_12m", "median_12m", "median_12m_low", "median_12m_high", "median_yoy_pct",
                "median_yoy_low", "median_yoy_high", "ppsf_12m", "median_5y_pct", "same_home_1y_pct", "same_home_5y_pct", "top_type",
                "rent", "rent_asking", "rent_paid_survey", "rent_paid_today", "gross_yield_pct", "under_50k_pct", "lat", "lon"]
QUERY_RECENT_YEARS = 3


def area_display_names(cfg, keys):
    """One unique, readable name per area key: the plain name, or "name, group" where two groups share a name."""
    labels = {k: area_label(cfg, k) for k in keys if k}
    seen = Counter(name for name, _ in labels.values())
    return {k: (f"{name}, {group}" if seen[name] > 1 and group else name) for k, (name, group) in labels.items()}


def _cell(v):
    return "" if v is None else v


def _write_csv_gz(path, columns, rows):
    """Gzipped CSV with a zeroed timestamp and no file name, so unchanged data gives identical bytes. Returns (gzip, raw) sizes."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    w.writerows(rows)
    data = buf.getvalue().encode("utf-8")
    with open(path + ".tmp", "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="", compresslevel=9) as gz:
            gz.write(data)
    os.replace(path + ".tmp", path)
    return os.path.getsize(path), len(data)


# column types for both the Parquet export and the browser's read_csv; keep in step with web/src/lib/querySchema.ts
QUERY_TYPES = {"date": "DATE", "price": "INTEGER", "type": "VARCHAR", "address": "VARCHAR", "zip": "VARCHAR", "area": "VARCHAR",
               "sqft": "INTEGER", "year_built": "INTEGER", "beds": "INTEGER", "lat": "DOUBLE", "lon": "DOUBLE", "assessed": "BIGINT",
               "parcel": "VARCHAR", "price_source": "VARCHAR"}
PARQUET_ROW_GROUP = 32768


def write_parquet(csv_path, parquet_path):
    """Sales as Parquet, when the optional `duckdb` package is installed; otherwise nothing (the CSV is enough).

    Rows are sorted by area, then date, so each row group covers few areas and a short span and the browser can skip
    most of the file over HTTP range requests. One thread keeps the output identical for identical input. Returns the
    size in bytes, or None when the package is missing or the export failed (a stale file is removed either way).
    """
    try:
        import duckdb
    except ImportError:
        duckdb = None
    if duckdb is not None:
        try:
            types = ", ".join(f"'{c}': '{t}'" for c, t in QUERY_TYPES.items())
            con = duckdb.connect()
            try:
                con.execute("SET threads TO 1")
                con.execute("SET preserve_insertion_order TO true")
                src, dst = (p.replace("'", "''") for p in (csv_path, parquet_path + ".tmp"))
                con.execute(
                    f"COPY (SELECT * FROM read_csv('{src}', header = true, delim = ',', quote = '\"', escape = '\"', "
                    f"columns = {{{types}}}, nullstr = '') "
                    f"ORDER BY area NULLS LAST, date, parcel, price) "
                    f"TO '{dst}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {PARQUET_ROW_GROUP})")
            finally:
                con.close()
            os.replace(parquet_path + ".tmp", parquet_path)
            return os.path.getsize(parquet_path)
        except Exception as e:   # an extra: never block the site's other data
            print(f"  parquet: FAILED {type(e).__name__}: {e}", flush=True)
    for path in (parquet_path, parquet_path + ".tmp"):
        if os.path.exists(path):
            os.remove(path)
    return None


def write_query_files(out_dir, city, cfg, rows, areas, meta, counts_hidden=False):
    """Every sale the analytics use, as gzipped CSV for DuckDB in the browser, plus a recent slice and the area table.

    `sales.csv.gz` is the full history, `sales-recent.csv.gz` the last few years (the default on small screens),
    `areas.csv.gz` the published 12-month figures per area, and `sales.parquet` the full history again when the optional
    package is installed. `query.json` describes them; `rawBytes` (the uncompressed size) keeps the page's download
    progress right when a server undoes the gzip in transit.
    """
    names = area_display_names(cfg, {r["key"] for r in rows})
    ordered = sorted(rows, key=lambda r: (r["date"], r["id"]))
    table = [[r["date"], r["price"], r["type"], r["address"], r["zip"], names.get(r["key"], ""), _cell(r["sqft"]), _cell(r["yb"]),
              _cell(r["beds"]), _cell(r["lat"]), _cell(r["lon"]), _cell(r["assessed"]), r["parcel"], r.get("source") or "recorded"] for r in ordered]
    latest = meta["latestSale"]
    since = f"{int(latest[:4]) - QUERY_RECENT_YEARS}{latest[4:]}"   # compared as text, so a 29 February needs no special case
    recent = [t for t in table if t[0] >= since]
    base = os.path.join(out_dir, city)
    full_bytes, full_raw = _write_csv_gz(os.path.join(base, "sales.csv.gz"), QUERY_COLUMNS, table)
    recent_bytes, recent_raw = _write_csv_gz(os.path.join(base, "sales-recent.csv.gz"), QUERY_COLUMNS, recent)
    # counts_hidden: the 12 months lie in a provisional sale year, so no area-level count is published
    area_rows = [[names.get(a["key"], a["name"]), a["group"], None if counts_hidden else a["sales12"], a["median12"], a.get("medianLow"), a.get("medianHigh"),
                  a.get("medianYoY"), a.get("medianYoYLow"), a.get("medianYoYHigh"), a["ppsf12"], a.get("change5y"), a.get("repeat1"),
                  a.get("repeat5"), a["topType"],
                  a.get("rent"), a.get("rentAsking"), (a.get("rentPaid") or {}).get("value"), (a.get("rentPaid") or {}).get("today"),
                  a.get("yield"), a.get("under50kShare"), a["lat"], a["lon"]] for a in sorted(areas, key=lambda a: a["key"])]
    area_bytes, _ = _write_csv_gz(os.path.join(base, "areas.csv.gz"), AREA_COLUMNS, [[_cell(v) for v in r] for r in area_rows])
    parquet = write_parquet(os.path.join(base, "sales.csv.gz"), os.path.join(base, "sales.parquet"))
    _dump(os.path.join(base, "query.json"), {
        **meta, "columns": QUERY_COLUMNS, "areaColumns": AREA_COLUMNS,
        "parquet": {"file": "sales.parquet", "rows": len(table), "bytes": parquet, "sortedBy": ["area", "date"]} if parquet else None,
        "full": {"file": "sales.csv.gz", "rows": len(table), "from": table[0][0] if table else None, "bytes": full_bytes,
                 "rawBytes": full_raw},
        "recent": {"file": "sales-recent.csv.gz", "rows": len(recent), "from": since, "bytes": recent_bytes, "rawBytes": recent_raw,
                   "years": QUERY_RECENT_YEARS},
        "areas": {"file": "areas.csv.gz", "rows": len(area_rows), "bytes": area_bytes},
    })


def _dump(path, obj):
    # allow_nan=False: a NaN or infinity stops the build here, where Python would otherwise write a bare NaN that the
    # browser's JSON.parse rejects (the whole page fails to load). Serialised first, so a failure leaves the old file.
    text = json.dumps(obj, separators=(",", ":"), allow_nan=False)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def build_index(out_dir, facts, runs, generated_at):
    """index.json drives the city switcher and home page; status.json drives the pipeline page."""
    from .listing_cards import CITY_IDS as LISTING_CITIES   # imported here: listing_cards builds on this module
    cities = []
    for city, cfg in CITIES.items():
        f = facts.get(city)
        if not f:
            continue
        cities.append({
            "id": city, "name": cfg["name"], **({"shortName": cfg["short_name"]} if cfg.get("short_name") else {}),
            "state": cfg["state"], "center": cfg["center"], "zoom": cfg["zoom"],
            "areaNoun": cfg["area_noun"], "notes": cfg["notes"],
            "sources": cfg["sources"], "crimeSource": CRIME.get(city, {}).get("publisher"), "crimeLink": CRIME.get(city, {}).get("link"),
            # several police departments (Alameda County): each named and linked
            **({"crimeSources": [{"name": a["name"], "url": a["link"], "licence": a.get("licence")} for a in CRIME[city]["agencies"]]}
               if CRIME.get(city, {}).get("agencies") else {}),
            "timeZone": cfg["timezone"],
            # False where no listing reader covers the city yet: New listings says so instead of failing to load
            "hasListings": city in LISTING_CITIES,
            "hasPhotoEffects": os.path.exists(os.path.join(out_dir, city, "photo-effects.json")),
            # "tax roll" where every price is inferred from the assessor's roll (San Francisco); absent where recorded
            **({"priceSource": cfg["price_source"]} if cfg.get("price_source") else {}),
            **({"priceNote": cfg["price_note"]} if cfg.get("price_note") else {}),
            # the newest sale year, still filling in: shown as provisional, its area-level counts withheld
            **({"provisionalYear": f["provisionalYear"]} if f.get("provisionalYear") else {}),
            # the counts are sales seen in records that are not market volume: no change in them is published
            **({"countsNotVolume": True} if cfg.get("counts_not_volume") else {}),
            # Alameda County: prices recorded from this day, inferred (≈) before it, and the two compared where both exist
            **({k: f[k] for k in ("recordedFrom", "priceCheck", "listAsOf") if f.get(k)}),
            **({"estimatedTypes": sorted(cfg["estimated_types"])} if cfg.get("estimated_types") else {}),
            # San Francisco: homes sold since the newest priced roll, counted from the newer roll on sf.gov
            **({"newerRoll": f["newerRoll"]} if f.get("newerRoll") else {}),
            **{k: f[k] for k in ("rows", "firstSale", "latestSale", "through", "areas", "kpi", "spark", "coverage", "context", "byMonth")},
        })
    _dump(os.path.join(out_dir, "index.json"), {"generatedAt": generated_at, "cities": cities})
    history = [{
        "id": r["run_id"], "started": r["started"], "duration": r["duration_s"], "mode": r["mode"], "ok": r["ok"],
        "requests": r["http"]["requests"], "retries": r["http"]["retries"],
        "new": sum(s["new"] for c in r["cities"].values() for s in c["sources"]),
        "updated": sum(s["updated"] for c in r["cities"].values() for s in c["sources"]),
        "fetched": sum(s["fetched"] for c in r["cities"].values() for s in c["sources"]),
        "warnings": sum(1 for c in r["checks"] if c["status"] == "warn"),
        "failures": sum(1 for c in r["checks"] if c["status"] == "fail"),
    } for r in runs[-60:]]
    _dump(os.path.join(out_dir, "status.json"),
          {"generatedAt": generated_at, "last": runs[-1] if runs else None, "history": history})
