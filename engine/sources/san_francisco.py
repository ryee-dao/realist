"""San Francisco: sale prices inferred from the Assessor's secured tax rolls (DataSF).

The city publishes no sale prices. California reassesses a home to its purchase price when it sells (Proposition 13)
and otherwise raises the assessed value by one uniform factor a year (at most 2%). So comparing each parcel's roll with
the year before shows which homes sold, and the new assessed value shows roughly what they sold for.

closed_roll_year Y is the roll with lien date 1 January Y. A home counts as sold in calendar year Y-1 when, on roll Y,
  * its assessed total (land + improvements) moved from roll Y-1 by something other than that year's factor (unchanged
    parcels sit within 0.05% of it; TOLERANCE allows 0.2%), and
  * its recorded sale date (current_sales_date) falls in Y-1. Value change alone also catches temporary reductions and
    their restoration and new construction (21-39% of such changes in a two-county test were not sales).
The price is the roll-Y total, less one year's factor for a January-June sale (the factor has been applied to it once
by the lien date), or as it stands for a July-December sale. The factor is read from the data each year: the most
common ratio between consecutive rolls among unchanged parcels.

Late sales (an audit of 2026-12 found a few hundred a year, most in 2021-2023). Some sales of Y-1 reach the roll a year
late, on roll Y+1; each such sale is kept with valued_late set:
  * LATE_VALUE: roll Y shows the Y-1 sale date but the old value (factored as usual); roll Y+1 shows the same date and
    the new value.
  * LATE_DATE: roll Y shows neither (old value, no Y-1 sale date); roll Y+1 shows the Y-1 date and the new value.
Either way the roll Y+1 total has had one more year's factor applied: the price is that total divided by roll Y+1's
factor, and by roll Y's factor as well for a January-June sale. A sale already found on roll Y is never counted again,
and a roll Y+1 date in year Y is a year-Y sale (the main rule's), not a late one. So the newest sale year is
provisional: its late sales are known only when the next roll is published, about a year later.

Tested on two nearby counties that publish both rolls and real prices (rule fixed there, not re-tuned here): 96% and
89% of inferred prices fell within 2% of the real price where the sale date was known. It cannot be checked in San
Francisco itself. percent_of_ownership is not used: it describes how the parcel is held (one row per parcel; a fifth of
houses read 0.5), not a share that changed hands, and the same audit found those sales priced like the rest. Left out:
homes sold more than once in the year, non-residential and price-restricted (BMR) classes, co-ops, tenancy-in-common
buildings and buildings of five or more units. Each kept sale carries price_source "tax roll" (schema.ROLL_PRICE).

The roll is a snapshot taken when DataSF loads it (about 18 months after the lien date), so a sale date can be later
than the lien date (the 2024 roll holds about 3,900 such dates, from 2024 and 2025, against about 100 on the 2023
roll). Such a parcel's sale on the roll year cannot be told apart, so it is left out (R_REFRESHED); its later sale is
picked up from the next roll. Owner names are not in the columns read.
"""
import re
import statistics
import sys
from collections import Counter

from ..http import FetchError, socrata_pages, socrata_updated_at, sql_int
from ..robots import RobotsFile
from ..schema import CONDO, MULTI, ROLL_PRICE, SINGLE, clean_text, title, to_float, to_int
from . import SourceRun

BASE = "https://data.sf.gov"
HOST = "data.sf.gov"
ROLLS = "wv5m-vpq2"           # Assessor Historical Secured Property Tax Rolls (PDDL)
NEIGHBORHOODS = "j2bu-swwd"   # Analysis Neighborhoods (PDDL)
CRAWL_DELAY = 1.0             # data.sf.gov robots.txt asks for a 1-second gap; a longer one there wins
ROBOTS_AGENT = "Realist"

# property_class_code -> home type. BMR (price-restricted) classes, co-ops, TIC buildings, flats with a store, 5+ unit
# apartments and every non-residential class are not fetched.
CLASSES = {
    "D": SINGLE, "TH": SINGLE, "PD": SINGLE,               # dwelling, town house, planned unit development
    "Z": CONDO, "LZ": CONDO,                               # condominium, live/work condominium
    "F": MULTI, "A": MULTI, "DA": MULTI, "DD": MULTI,      # flats and duplexes, apartments of 4 units or less,
    "DF": MULTI, "FA": MULTI,                              # two dwellings or a dwelling and a flat on one parcel
}
FIELDS = ("parcel_number, property_location, property_class_code, year_property_built, number_of_bedrooms, "
          "property_area, percent_of_ownership, current_sales_date, assessed_land_value, assessed_improvement_value, "
          "analysis_neighborhood, the_geom")

TOLERANCE = 0.002       # a total within 0.2% of last year's times the factor is unchanged
INFLATION_CAP = 1.02    # Proposition 13's yearly limit
MAX_FACTOR_SPREAD = 0.00015   # ratios this close to the most common one are averaged into the year's factor
REPULL_ROLLS = 3        # an ordinary run, when the dataset changed, re-derives the sales of the newest rolls only

R_REFRESHED = "sale date later than the roll (sale year unknown)"
R_NO_DATE = "value changed with no sale that year (reassessment, new building, appeal)"
R_NO_CHANGE = "sale date with no new value (not reassessed)"
R_NEW_PARCEL = "parcel not on the previous roll"
R_TWICE = "sold more than once in the year"
# late sales (kept, with valued_late set to one of these)
LATE_VALUE = "value a roll late"
LATE_DATE = "date and value a roll late"
LATE = (LATE_VALUE, LATE_DATE)


def roll_total(row):
    """Assessed land plus improvements, or None when neither is given."""
    land, imps = to_int(row.get("assessed_land_value")), to_int(row.get("assessed_improvement_value"))
    return None if land is None and imps is None else (land or 0) + (imps or 0)


def lien_factor(ratios):
    """The year's uniform factor: the most common ratio of a parcel's total to the year before (to 0.0001), refined
    to the median of the ratios within MAX_FACTOR_SPREAD of it. None without ratios."""
    held = [r for r in ratios if 0.9 < r < 1.1]
    if not held:
        return None
    mode = Counter(round(r, 4) for r in held).most_common(1)[0][0]
    return round(statistics.median([r for r in held if abs(r - mode) <= MAX_FACTOR_SPREAD]), 5)


def inflation_divisor(sale_date, factor):
    """What a sale's roll value is divided by: one year's factor (at most 2%) for a January-June sale, else 1."""
    return min(factor, INFLATION_CAP) if int(sale_date[5:7]) <= 6 else 1.0


def inferred_price(total, sale_date, factor, later=None):
    """The price behind a roll total. `factor` is the factor of the roll that should have shown the sale; `later`,
    for a sale valued a roll late, the next roll's factor, applied to every late sale once more."""
    extra = min(later, INFLATION_CAP) if later else 1.0
    return round(total / (inflation_divisor(sale_date, factor) * extra))


def parse_location(text):
    """The roll's fixed-width situs as an address: "0000 0748 NORTH POINT         ST0001" -> "748 North Point St #1".
    Columns: 0-3 the top of a number range, 5-8 the number, 9 a number letter ("836A"), 10-29 the street, 30-31 its
    suffix, 32 on the unit ("0101B", "110 F")."""
    text = str(text or "")
    if len(text) < 32 or text[4] != " ":
        return title(text)
    top, number, letter, street, suffix, unit = text[0:4], text[5:9], text[9], text[10:30], text[30:32], text[32:]
    number = (number.strip().lstrip("0") or top.strip().lstrip("0")) + letter.strip()
    street = re.sub(r"\b0+(?=\d)", "", street.strip())          # "04TH" -> "4TH"
    out = title(" ".join(p for p in (number, street, suffix.strip()) if p))
    unit = unit.replace(" ", "").lstrip("0")
    return f"{out} #{unit}" if unit else out


class Held:
    """The few fields kept from one roll row, read like a dict (held["total"]). Slots, small ints and shared strings:
    two rolls of about 180,000 homes are held at once."""
    __slots__ = ("total", "date", "own", "class_", "location", "area", "sqft", "yb", "beds", "lon", "lat")

    def __init__(self, **fields):
        for k, v in fields.items():
            setattr(self, "class_" if k == "class" else k, v)

    def __getitem__(self, key):
        return getattr(self, "class_" if key == "class" else key)

    def get(self, key, default=None):
        return getattr(self, "class_" if key == "class" else key, default)


def held_record(row):
    """The few fields kept from one roll row."""
    geom = row.get("the_geom") or {}
    coords = geom.get("coordinates") if isinstance(geom, dict) else None
    return Held(
        total=roll_total(row), date=sys.intern(str(row.get("current_sales_date") or "")[:10]),
        own=to_float(row.get("percent_of_ownership")), **{"class": sys.intern(clean_text(row.get("property_class_code")).upper())},
        location=row.get("property_location") or "", area=sys.intern(clean_text(row.get("analysis_neighborhood"))),
        sqft=to_int(row.get("property_area")), yb=to_int(row.get("year_property_built")), beds=to_int(row.get("number_of_bedrooms")),
        lon=coords[0] if coords else None, lat=coords[1] if coords else None,
    )


def roll_factor(prev, cur):
    """Factor between two rolls ({parcel: held record}), from every parcel on both with a total."""
    return lien_factor([c["total"] / prev[p]["total"] for p, c in cur.items()
                        if c["total"] and prev.get(p) and prev[p]["total"]])


def steady(prev, cur, factor):
    """{parcel: its date on `prev`} for every parcel whose total on `cur` is `prev`'s times the factor (no new value).
    Kept for one roll: a sale of the year before `cur` whose value shows only on the roll after it is found there."""
    out = {}
    for parcel, c in cur.items():
        p = prev.get(parcel)
        if p and p["total"] and c["total"] and abs(c["total"] / p["total"] / factor - 1) <= TOLERANCE:
            out[parcel] = p["date"]
    return out


def detect(prev, cur, year, factor, require_date=True, held=None):
    """Judge roll `year` against roll `year`-1. Yields (parcel, None) for an inferred sale in `year`-1, (parcel, LATE_*)
    for a sale in `year`-2 that reached the roll a year late, or (parcel, reason) for a parcel that looked like a sale
    but was left out. Parcels that plainly did not sell are not yielded. `held` is steady(roll `year`-2, roll `year`-1):
    without it no late sale is looked for. `require_date` False drops the sale-date condition (the value change
    alone), for comparison only."""
    lien, sale_year, late_year = f"{year:04d}-01-01", f"{year - 1:04d}", f"{year - 2:04d}"
    for parcel, c in cur.items():
        date = c["date"]
        in_year = date[:4] == sale_year
        p = prev.get(parcel)
        if not p or not p["total"] or not c["total"]:
            if in_year:
                yield parcel, R_NEW_PARCEL
            continue
        changed = abs(c["total"] / p["total"] / factor - 1) > TOLERANCE
        if date >= lien:              # a sale after the lien date: the roll's snapshot was refreshed later
            if changed:
                yield parcel, R_REFRESHED
            continue
        if not changed:
            if in_year:
                yield parcel, R_NO_CHANGE
            continue
        if require_date and not in_year:
            if held is not None and date[:4] == late_year and parcel in held:
                # a sale of `year`-2 valued on this roll only: roll `year`-1 kept the old value (held), with this date
                # (value late) or with no date in that year (date and value late)
                if (p["date"][:4] == late_year and p["date"] != date) or (held[parcel][:4] == late_year and held[parcel] != date):
                    yield parcel, R_TWICE     # an earlier roll shows another sale in that year
                else:
                    yield parcel, LATE_VALUE if p["date"] == date else LATE_DATE
                continue
            yield parcel, R_NO_DATE
            continue
        if require_date and p["date"][:4] == sale_year and p["date"] != date:
            yield parcel, R_TWICE     # the previous roll (refreshed) already showed another sale in the same year
            continue
        yield parcel, None


def normalize(norm, parcel, c, factor, reason=None, area="", prev_factor=None):
    """One judged parcel as a sale row (or a counted rejection). `reason` None or LATE_* is a sale; for a LATE_* sale
    `factor` is the roll it was found on and `prev_factor` the roll before (the one that should have shown it)."""
    date = c["date"]
    late = reason in LATE
    priced = reason in (None, R_TWICE) or late     # otherwise the roll value is not a sale price: none shown
    price = None
    if priced and c["total"] and date:
        price = inferred_price(c["total"], date, prev_factor, later=factor) if late else inferred_price(c["total"], date, factor)
    address = parse_location(c["location"])
    norm.peek(date=date, price=price, address=address or f"Parcel {parcel}", kind=f"Class {c['class'] or '?'}")
    if reason and not late:
        return norm.reject(reason)
    return norm.sale(
        id=f"{parcel}-{date}", date=date, price=price, type=CLASSES.get(c["class"]), address=address,
        area=c["area"] or area, sqft=c["sqft"], year_built=c["yb"], beds=c["beds"], lat=c["lat"], lon=c["lon"],
        parcel=parcel, price_source=ROLL_PRICE, valued_late=reason if late else "",
    )


def check_robots(ctx):
    """Read data.sf.gov's robots.txt through the engine's client: stop if it disallows the API, honour its delay."""
    text = ctx.client.get_bytes(f"{BASE}/robots.txt").decode("utf-8", "replace")
    robots = RobotsFile(text)
    if not robots.allowed(ROBOTS_AGENT, f"/resource/{ROLLS}.json"):
        raise FetchError(f"robots.txt on {HOST} disallows the dataset API")
    delay = robots.crawl_delay(ROBOTS_AGENT)
    if delay is not None and delay > 60:
        raise FetchError(f"robots.txt on {HOST} asks for {delay}s between requests")
    ctx.client.slow_host(HOST, max(CRAWL_DELAY, delay or 0))


def fetch_roll(ctx, year):
    """{parcel: held record} for the home classes on one roll year."""
    classes = ", ".join(f"'{c}'" for c in sorted(CLASSES))
    out = {}
    for row in socrata_pages(ctx.client, BASE, ROLLS, FIELDS,
                             f"closed_roll_year = {sql_int(year)} and property_class_code in ({classes})"):
        parcel = clean_text(row.get("parcel_number"))
        if parcel and parcel not in out:
            out[parcel] = held_record(row)
    return out


def harvest(ctx):
    run = SourceRun(ctx, "san-francisco", "Assessor tax rolls (sale prices inferred)", ROLLS)
    stamp = socrata_updated_at(ctx.client, BASE, ROLLS)
    if not ctx.full and stamp and stamp == ctx.state.get("rolls_updated_at"):
        report = run.skip("source unchanged since last pull")
        newer_roll(ctx, ctx.state.get("roll_latest"))
        return report
    check_robots(ctx)
    found = ctx.client.get_json(f"{BASE}/resource/{ROLLS}.json",
                                {"$query": "select max(closed_roll_year) as y, max(data_as_of) as as_of"})
    latest = to_int(found[0]["y"])
    as_of = str(found[0].get("as_of") or "")[:10]
    # sales in calendar year Y-1 come from roll Y, compared with roll Y-1; its late sales from roll Y+1
    first = int(ctx.since[:4]) if ctx.full else latest - REPULL_ROLLS
    years, sales = {}, []
    found = set()                 # (parcel, sale year) of every sale kept: a late sale is never a second copy of one
    prev = fetch_roll(ctx, first)
    held, prev_factor = None, None   # steady(roll Y-2, roll Y-1) and roll Y-1's factor, once two rolls are read
    for year in range(first + 1, latest + 1):
        cur = fetch_roll(ctx, year)
        factor = roll_factor(prev, cur)
        if factor is None:
            raise FetchError(f"roll {year}: no parcels to read the annual factor from")
        kept, reasons, kinds, late = 0, Counter(), Counter(), Counter()
        for parcel, reason in detect(prev, cur, year, factor, held=held):
            c = cur[parcel]
            if reason in LATE and (parcel, year - 2) in found:
                reasons["already counted"] += 1
                continue
            sale = normalize(run.norm, parcel, c, factor, reason, area=prev.get(parcel, {}).get("area", ""),
                             prev_factor=prev_factor)
            if reason in LATE:
                if sale:
                    late[reason] += 1
                    found.add((parcel, year - 2))
                    sales.append(sale)
            elif reason:
                reasons[reason] += 1
            elif sale:
                kept += 1
                kinds[sale["type"]] += 1
                found.add((parcel, year - 1))
                sales.append(sale)
        refreshed = sum(1 for c in cur.values() if c["date"] >= f"{year:04d}-01-01")
        years[str(year)] = {"factor": factor, "parcels": len(cur), "sales": kept, "byType": dict(kinds),
                            "left": dict(reasons), "datesAfterLien": refreshed}
        if held is not None:          # sales of year-2 found a roll late (they belong with roll year-1's sales)
            years[str(year)]["late"] = {"saleYear": year - 2, "value": late[LATE_VALUE], "dateAndValue": late[LATE_DATE]}
        late_text = f"{late[LATE_VALUE]:,} + {late[LATE_DATE]:,} late sales of {year - 2}, " if held is not None else ""
        ctx.log(f"  roll {year}: factor {factor}, {kept:,} sales in {year - 1} ({dict(kinds)}), {late_text}"
                f"{refreshed:,} sale dates after the lien date")
        held, prev_factor = steady(prev, cur, factor), factor
        prev = cur
    # every roll read: a stored sale in the re-derived years that is no longer inferred goes (a roll correction)
    ids = {s["id"] for s in sales}
    run.report["removed"] = ctx.store.remove("san-francisco", lambda r: r["id"] not in ids, since=f"{first:04d}-01")
    for sale in sales:
        run.add(sale)
    run.finish()
    # the newest sale year is provisional: its late sales come with the next roll
    ctx.state.update(rolls_updated_at=stamp, roll_latest=latest, roll_as_of=as_of, provisional_year=latest - 1,
                     rolls={**ctx.state.get("rolls", {}), **years})
    newer_roll(ctx, latest, prev)


def newer_roll(ctx, latest, held_roll=None):
    """Homes sold since DataSF's newest roll (`latest`), from the newer roll the Assessor posts on sf.gov
    (sf_newer_roll.py): a few priced, most "sold, price pending". `held_roll`: that DataSF roll when already read."""
    from . import sf_newer_roll   # imported here: it builds on this module
    if not latest:
        return

    def fetch(year):
        if held_roll is not None:
            return held_roll
        check_robots(ctx)
        return fetch_roll(ctx, year)
    sf_newer_roll.harvest(ctx, int(latest), fetch)
