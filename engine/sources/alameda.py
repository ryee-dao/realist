"""Alameda County, California: recorded sale prices from the Assessor's ownership transfer list, and earlier sales
inferred from the Assessor's yearly secured tax rolls.

Recorded prices. The "Ownership Transfer List" holds every recorded ownership transfer of a rolling two years (April
2024 to March 2026 when this was written), one row per buyer or seller: rows are folded to one per document and
parcel. A transfer carries a price (value_from_trans_tax, the price behind the documentary transfer tax) only when it
is a sale; trusts, spouses and other non-sales carry none, and a document covering several parcels never carries one.
A sale here is a single-parcel transfer with a price. Owner names are never requested.

Because the list rolls, a sale that drops out of it is not dropped from the store: Store.upsert never deletes, and
a recorded row is removed only when it is dated inside the list's current window and the list no longer holds it as
a sale (a price later blanked, a re-numbered parcel: drop_withdrawn). The store lives on the data branch between runs
(pipeline.yml), so recorded sales accumulate from the first run on.

Inferred prices, for the years before the list. California resets a home's assessed value to its price when it sells
(Proposition 13) and otherwise raises it by one uniform factor a year (at most 2%). Roll year Y holds values on
1 January Y (service "..._Tax_Roll_Y_to_Y+1"). A parcel counts as sold in calendar year Y-1 when, on roll Y,
  * its Latest_Document_Date falls in Y-1 (the rows read from roll Y are only those: the query asks for them), on a
    document that roll Y shows on no other parcel (a multi-parcel document never carries one home's price), and
  * its assessed total (land + improvements) moved from roll Y-1 by something other than that year's factor (unchanged
    parcels sit within 0.05% of it; TOLERANCE allows 0.2%). The factor is read from the data: the most common ratio
    among the year's transfers, most of which (trusts, spouses) are not reassessed.
The price is the roll-Y total, less one year's factor for a January-June sale, as it stands for July-December (the
same rule as San Francisco, engine/sources/san_francisco.py). Ownership share is not looked at.

Validated in this county against the recorded prices (owner's test, 2026-12): 96% within 2% where the sale is known.
Known weakness: the rule also catches revaluations that were not sales (inheritances and other changes of ownership
with no price): about 21% (houses) to 30% (condos) of what it finds. So inferred rows carry price_source "tax roll"
(schema.ROLL_PRICE) and are shown with "≈", and they are used only for months before the recorded list begins
(prepare_rows); inside the list's period they are kept in the store, never shown or counted, to measure the rule
(price_check) and so that a change between periods on both sides of April 2024 compares estimates at both ends
(analytics.PriceBasis).

Areas: the stored row keeps its parcel's situs city today (area) and ZIP code (group) (locate); prepare_rows turns them
into the area unit (AREA_DOC).
No beds, baths or floor area are published in any free file, so no size-based figure exists for this county.
"""
import datetime as dt
import json
import math
import os
import re
import statistics
import sys
from collections import Counter, defaultdict

from ..http import FetchError, arcgis_layer, arcgis_pages, arcgis_post_rows
from ..robots import obey_robots
from ..schema import CONDO, MULTI, ROLL_PRICE, SINGLE, clean_text, title, to_int
from . import SourceRun
from .san_francisco import inferred_price, lien_factor

CITY = "alameda"
BASE = "https://services5.arcgis.com/ROBnTHSNjoZ2Wm1P/arcgis/rest/services"
HOST = "services5.arcgis.com"
TRANSFERS = "Assessor_Office_Ownership_Transfer_List"
PARCELS = "Parcels"                   # parcel outlines; only their attribute centroids are read
FIRST_ROLL = 2019                     # the oldest roll published (2019-20): the first sales inferred are 2019's
PACE = 1.0                            # about one request a second
ROBOTS_AGENT = "Realist"
BATCH = 1000                          # parcels named in one POSTed query
TOLERANCE = 0.002


def roll_service(year):
    return f"Assessor_Office_Secured_Tax_Roll_{year}_to_{year + 1}"


# Assessor use codes -> home type. Townhouses in planned developments (1500 "Twnhse-PUD") and half-duplexes (1400
# "SFR-Duet") are single family, as attached one-family homes on their own lot are in every city here (Philadelphia
# rowhouses and twins, Chicago townhomes and row houses (classes 210, 295), New York one-family homes, San Francisco
# town houses and PUDs). Decision 2026-12-03, after an audit found house medians below industry figures for DETACHED
# houses: without 1500 and 1400 the 2025 recorded house median is $1,249,000 against $1,200,000 with them (+4%); the
# difference is what "single family" covers, not an error. Condo-townhouses (7305) are condos (shared ownership).
# Left out: vacant land, boarding houses, live/work and mixed-use units, co-ops,
# buildings of 5+ units, every non-residential code, and the special categories the assessor marks "RI", "CA" and
# "Land Trust" (under 1% of priced sales; a land trust home's price is restricted).
SINGLE_CODES = {"1100", "1101", "1120", "1130", "1150", "1200", "1201", "1300", "1400", "1500", "1600", "1620", "1800",
                "1900", "1901", "5100"}
CONDO_CODES = {"7300", "7305", "7325"}
MULTI_CODES = {"1850", "2100", "2200", "2300", "2400", "2500", "2501", "2502", "2600", "2700", "2800", "2900"}
HOME_CODES = SINGLE_CODES | CONDO_CODES | MULTI_CODES


def use_code(value):
    """The four-character use code: older rolls hold it as a number (1100, 500), newer ones as text ("0500")."""
    text = clean_text(value)
    if re.fullmatch(r"\d+(\.0+)?", text):
        return f"{int(float(text)):04d}"
    return text


def home_type(code):
    code = use_code(code)
    return SINGLE if code in SINGLE_CODES else CONDO if code in CONDO_CODES else MULTI if code in MULTI_CODES else None


def day(value):
    """An ISO date from an ArcGIS date (epoch milliseconds, UTC) or date-only field ("2017-06-21")."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).date().isoformat()
    text = str(value)[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else ""


def zip5(value):
    text = re.sub(r"\D", "", str(value if value is not None else ""))[:5]
    return text if len(text) == 5 else ""


def parcel_id(value):
    return clean_text(value).upper()


def street_address(*parts, unit=""):
    out = title(" ".join(clean_text(p) for p in parts if clean_text(p) and clean_text(p) != "0"))
    unit = clean_text(unit).lstrip("#")
    return f"{out} #{unit}" if out and unit else out


def mercator_to_lat_lon(x, y):
    """Web Mercator metres (the parcel layer's CENTROID_X / CENTROID_Y) -> (lat, lon)."""
    r = 6378137.0
    return math.degrees(2 * math.atan(math.exp(y / r)) - math.pi / 2), math.degrees(x / r)


# ---- robots ------------------------------------------------------------------------------------------------------
def check_robots(ctx):
    """The API host's robots.txt, through the engine's one rule (robots.obey_robots): a readable file is obeyed
    (Crawl-delay included); ArcGIS Online answers robots.txt on this host with 403 "Invalid URL" (it serves only
    /<org>/arcgis/rest/...), and the host is on robots.GOVERNMENT_DATA_HOSTS (public county data, linked from the
    county's portal), so reading then goes ahead at one request a second. A 429 or 5xx, or no answer, stops the
    harvest; so does any refusal of the data itself (http.arcgis_json)."""
    obey_robots(ctx.client, HOST, ["/ROBnTHSNjoZ2Wm1P/arcgis/rest/services/"], ROBOTS_AGENT, PACE, log=ctx.log)


# ---- recorded prices: the ownership transfer list ----------------------------------------------------------------
TRANSFER_FIELDS = ("apn,use_cd,street_num,pre_dir,street_name,street_suffix,post_dir,unit_desig,unit_num,city_name,"
                   "zip_cd,doc_dt,doc_prefix,doc_series,value_from_trans_tax,doc_parcel_count")
R_SEVERAL = "document covers several parcels"
R_NOT_HOME = "not a home (use code)"


def fold_transfers(rows):
    """One row per document and parcel (the list repeats each per buyer and seller). The price is the largest
    given on any of its rows."""
    out = {}
    for row in rows:
        key = (parcel_id(row.get("apn")), clean_text(row.get("doc_prefix")), clean_text(row.get("doc_series")))
        if not all(key):
            continue
        held = out.get(key)
        if held is None:
            out[key] = dict(row)
        elif (to_int(row.get("value_from_trans_tax")) or 0) > (to_int(held.get("value_from_trans_tax")) or 0):
            held["value_from_trans_tax"] = row.get("value_from_trans_tax")
    return out


def normalize_transfer(norm, key, row):
    apn, prefix, series = key
    date = day(row.get("doc_dt"))
    price = to_int(row.get("value_from_trans_tax"))
    address = street_address(row.get("street_num"), row.get("pre_dir"), row.get("street_name"), row.get("street_suffix"),
                             row.get("post_dir"), unit=row.get("unit_num"))
    code = use_code(row.get("use_cd"))
    norm.peek(date=date, price=price, address=address or f"Parcel {apn}", kind=f"Use {code or '?'}")
    if (to_int(row.get("doc_parcel_count")) or 1) > 1:
        return norm.reject(R_SEVERAL)
    kind = home_type(code)
    if kind is None:
        return norm.reject(R_NOT_HOME)
    return norm.sale(id=f"doc-{prefix}-{series}-{apn}", date=date, price=price, type=kind, address=address,
                     zip=zip5(row.get("zip_cd")), area=title(row.get("city_name")), group=zip5(row.get("zip_cd")),
                     parcel=apn)


WITHDRAWN_GUARD = 0.5     # a list read holding under half the stored sales of its own dates is not trusted to remove


def drop_withdrawn(ctx, rows, kept):
    """Remove stored recorded sales dated inside the list's current window (its oldest priced row on) that the list
    no longer holds as a sale: a price later blanked, a transfer re-numbered (a parcel renumbered: the same sale under
    a new parcel id) or re-coded as a non-home. A sale older than the window has only rolled out of the list and stays:
    the store holds the only copy (Store.upsert never deletes). `rows`: the priced rows read; `kept`: the ids of the
    sales built from them. Nothing is removed when the read looks short (WITHDRAWN_GUARD). Returns how many went."""
    first = min((day(r.get("doc_dt")) for r in rows if day(r.get("doc_dt"))), default=None)
    if not first:
        return 0
    stored = [r["id"] for m in ctx.store.months(CITY) if m >= first[:7]
              for r in ctx.store.read_month(CITY, m).values() if r["price_source"] != ROLL_PRICE and r["date"] >= first]
    if len(kept) < WITHDRAWN_GUARD * len(stored):
        ctx.log(f"  transfer list: {len(kept):,} sales read against {len(stored):,} stored for the same dates; "
                "nothing removed")
        return 0
    gone = {i for i in stored if i not in kept}
    return ctx.store.remove(CITY, lambda r: r["id"] in gone, since=first[:7]) if gone else 0


def read_transfers(ctx):
    """Every priced row of the transfer list (an unpriced transfer is not a sale)."""
    layer = arcgis_layer(ctx.client, f"{BASE}/{TRANSFERS}/FeatureServer")
    rows = list(arcgis_pages(ctx.client, layer, TRANSFER_FIELDS, "value_from_trans_tax > '0'"))
    return rows, layer


# ---- inferred prices: the yearly rolls ---------------------------------------------------------------------------
ROLL_FIELDS = ("Print_Parcel,Land,Imps,Latest_Document_Date,Latest_Document_Prefix,Latest_Document_Series,Use_Code,"
               "Situs_Street_Number,Situs_Street_Name,Situs_Unit,Situs_City,Situs_Zip")
PREV_FIELDS = "Print_Parcel,Land,Imps,Latest_Document_Date"

R_NEW_PARCEL = "parcel not on the previous roll"
R_NO_CHANGE = "transfer with no new value (not reassessed: not a sale)"
R_TWICE = "sold more than once in the year"


class Held:
    """The few fields kept from one roll row. Slots and shared strings: a year's transfers on two rolls."""
    __slots__ = ("total", "date", "code", "address", "city", "zip", "doc")

    def __init__(self, total, date, code="", address="", city="", zip="", doc=""):
        self.total, self.date, self.code, self.address, self.city, self.zip, self.doc = total, date, code, address, city, zip, doc


def roll_total(row):
    land, imps = to_int(row.get("Land")), to_int(row.get("Imps"))
    return None if land is None and imps is None else (land or 0) + (imps or 0)


def held_record(row, full=True):
    date = sys.intern(day(row.get("Latest_Document_Date")))
    if not full:
        return Held(roll_total(row), date)
    return Held(roll_total(row), date, sys.intern(use_code(row.get("Use_Code"))),
                street_address(row.get("Situs_Street_Number"), row.get("Situs_Street_Name"), unit=row.get("Situs_Unit")),
                sys.intern(title(row.get("Situs_City"))), sys.intern(zip5(row.get("Situs_Zip"))), document(row))


def document(row):
    """The latest document's number on a roll row ("2025-123456"), or "" when the roll gives none."""
    prefix, series = clean_text(row.get("Latest_Document_Prefix")), clean_text(row.get("Latest_Document_Series"))
    return f"{prefix}-{series}" if prefix and series.strip("0") else ""


def roll_factor(prev, cur):
    return lien_factor([c.total / prev[p].total for p, c in cur.items() if c.total and prev.get(p) and prev[p].total])


def detect(prev, cur, year, factor, shared=frozenset()):
    """Judge roll `year`'s parcels whose latest document is dated `year`-1 against roll `year`-1. Yields
    (parcel, None) for an inferred sale, or (parcel, reason) for one left out. `shared`: document numbers that roll
    `year` shows on more than one parcel. Such a document never carries one home's price (the transfer list prices
    none of them), and in the months the list covers none of these parcels matched a recorded sale (2024 and 2025:
    0 of about 830), while they pulled the condo median down by a tenth (bulk transfers of new or converted units)."""
    sale_year = f"{year - 1:04d}"
    for parcel, c in cur.items():
        if c.date[:4] != sale_year:
            continue
        if c.doc and c.doc in shared:
            yield parcel, R_SEVERAL
            continue
        p = prev.get(parcel)
        if not p or not p.total or not c.total:
            yield parcel, R_NEW_PARCEL
            continue
        if abs(c.total / p.total / factor - 1) <= TOLERANCE:
            yield parcel, R_NO_CHANGE
            continue
        if p.date[:4] == sale_year and p.date != c.date:
            yield parcel, R_TWICE         # the previous roll (read later than its lien date) shows another sale
            continue
        yield parcel, None


def normalize_inferred(norm, parcel, c, factor):
    price = inferred_price(c.total, c.date, factor) if c.total and c.date else None
    norm.peek(date=c.date, price=price, address=c.address or f"Parcel {parcel}", kind=f"Use {c.code or '?'}")
    kind = home_type(c.code)
    if kind is None:
        return norm.reject(R_NOT_HOME)
    return norm.sale(id=f"roll-{parcel}-{c.date}", date=c.date, price=price, type=kind, address=c.address, zip=c.zip,
                     area=c.city, group=c.zip, parcel=parcel, price_source=ROLL_PRICE)


def read_roll_transfers(ctx, layer, year):
    """({parcel: Held} for roll `year`'s homes whose latest document is dated in `year`-1, the document numbers shown
    on more than one parcel of any use). Every use is read so that a document shared with a non-home parcel (a
    condo's common area) is seen as shared."""
    where = f"Latest_Document_Date >= DATE '{year - 1:04d}-01-01' AND Latest_Document_Date < DATE '{year:04d}-01-01'"
    homes, docs = {}, Counter()
    for row in arcgis_pages(ctx.client, layer, ROLL_FIELDS, where):
        parcel = parcel_id(row.get("Print_Parcel"))
        doc = document(row)
        if doc:
            docs[doc] += 1
        if parcel and parcel not in homes and home_type(row.get("Use_Code")):
            homes[parcel] = held_record(row)
    return homes, frozenset(d for d, n in docs.items() if n > 1)


def read_roll_parcels(ctx, layer, parcels):
    """{parcel: Held (total and date only)} for the named parcels on one roll."""
    out = {}
    for row in arcgis_post_rows(ctx.client, layer, PREV_FIELDS, "Print_Parcel", sorted(parcels), BATCH):
        parcel = parcel_id(row.get("Print_Parcel"))
        if parcel and parcel not in out:
            out[parcel] = held_record(row, full=False)
    return out


def roll_years(ctx):
    """Roll years published on the host (each its own service), from FIRST_ROLL on."""
    listing = ctx.client.get_json(f"{BASE}", {"f": "json"})
    years = []
    for s in listing.get("services") or []:
        m = re.fullmatch(r"Assessor_Office_Secured_Tax_Roll_(\d{4})_to_(\d{4})", str(s.get("name")))
        if m and int(m.group(2)) == int(m.group(1)) + 1 and int(m.group(1)) >= FIRST_ROLL:
            years.append(int(m.group(1)))
    return sorted(set(years))


# ---- parcel locations --------------------------------------------------------------------------------------------
LOCATIONS = f"{CITY}_parcels"


def locate(ctx, sales):
    """Give each sale its parcel's centroid and its area (the parcel's situs city and ZIP code today), from the store's
    lookup of parcels sold before or else the county's parcel layer (one POSTed query per BATCH parcels).

    The area comes from today's parcel record, not the sale's own, so a home stays in one area over the years: the
    2026-27 roll began naming unincorporated communities (Ashland, Cherryland, Fairview) that earlier rolls filed
    under Hayward, San Leandro or Castro Valley. A parcel no longer on the layer (split or merged) keeps the city and
    ZIP its own record gives, and no location."""
    known = ctx.store.read_lookup(LOCATIONS)
    missing = sorted({s["parcel"] for s in sales if s["parcel"] and (s["parcel"] not in known or known[s["parcel"]].get("city") is None)})
    if missing:
        layer = arcgis_layer(ctx.client, f"{BASE}/{PARCELS}/FeatureServer")
        for row in arcgis_post_rows(ctx.client, layer, "APN,CENTROID_X,CENTROID_Y,SitusCity,SitusZip", "APN", missing, BATCH):
            x, y = row.get("CENTROID_X"), row.get("CENTROID_Y")
            place = {"lat": "", "lon": "", "city": title(row.get("SitusCity")), "zip": zip5(row.get("SitusZip"))}
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and x and y:
                lat, lon = mercator_to_lat_lon(x, y)
                if 37.3 < lat < 38.0 and -122.5 < lon < -121.4:     # inside the county's box
                    place.update(lat=f"{lat:.5f}", lon=f"{lon:.5f}")
            known[parcel_id(row.get("APN"))] = place
        for parcel in missing:          # asked once: a parcel the layer lacks is not asked for again
            if known.get(parcel, {}).get("city") is None:
                known[parcel] = {"lat": "", "lon": "", "city": "", "zip": ""}
        ctx.store.write_lookup(LOCATIONS, known, ["lat", "lon", "city", "zip"])
    for s in sales:
        hit = known.get(s["parcel"])
        if hit and hit["lat"]:
            s["lat"], s["lon"] = float(hit["lat"]), float(hit["lon"])
        if hit and hit["city"] and hit["zip"]:
            s["area"], s["group"] = hit["city"], hit["zip"]
    return sum(1 for p in missing if known[p]["lat"])


# ---- the harvest -------------------------------------------------------------------------------------------------
def harvest_transfers(ctx):
    run = SourceRun(ctx, CITY, "Ownership transfer list (recorded prices)", TRANSFERS)
    rows, layer = read_transfers(ctx)
    stamp = layer.get("edited")
    sales = []
    for key, row in sorted(fold_transfers(rows).items()):
        sale = normalize_transfer(run.norm, key, row)
        if sale:
            sales.append(sale)
    placed = locate(ctx, sales)
    run.report["withdrawn"] = drop_withdrawn(ctx, rows, {s["id"] for s in sales})
    for sale in sales:
        run.add(sale)
    run.report["located"] = placed
    run.finish()
    dates = [s["date"] for s in sales]
    ctx.state.update(transfers_edited=stamp, transfers_first=min(dates) if dates else None,
                     transfers_last=max(dates) if dates else None)


def harvest_rolls(ctx):
    """Infer each roll year's sales of the year before (roll Y against roll Y-1). An ordinary run re-derives only the
    years whose roll, or the roll before it, changed since the last run (or is new)."""
    run = SourceRun(ctx, CITY, "Secured tax rolls (earlier prices inferred)", "Assessor_Office_Secured_Tax_Roll_*")
    done = ctx.state.setdefault("rolls", {})
    years = roll_years(ctx)
    if len(years) < 2:
        raise FetchError("fewer than two tax rolls published")
    layers = {}

    def layer(year):
        if year not in layers:
            layers[year] = arcgis_layer(ctx.client, f"{BASE}/{roll_service(year)}/FeatureServer")
        return layers[year]

    todo = []
    for year in years[1:]:
        if year - 1 not in years:
            continue
        held = done.get(str(year), {})
        if ctx.full or held.get("edited") != layer(year)["edited"] or held.get("prevEdited") != layer(year - 1)["edited"]:
            todo.append(year)
    if not todo:
        return run.skip("rolls unchanged since last pull")
    for year in todo:          # one roll year at a time: the year's transfers on roll Y, then the same parcels on Y-1
        cur, shared = read_roll_transfers(ctx, layer(year), year)
        prev = read_roll_parcels(ctx, layer(year - 1), cur)
        factor = roll_factor(prev, cur)
        if factor is None:
            raise FetchError(f"roll {year}: no parcels to read the annual factor from")
        sales, reasons, kinds = [], Counter(), Counter()
        for parcel, reason in detect(prev, cur, year, factor, shared):
            if reason:
                c = cur[parcel]
                run.norm.peek(date=c.date, address=c.address or f"Parcel {parcel}", kind=f"Use {c.code or '?'}")
                run.norm.reject(reason)
                reasons[reason] += 1
                continue
            sale = normalize_inferred(run.norm, parcel, cur[parcel], factor)
            if sale:
                sales.append(sale)
                kinds[sale["type"]] += 1
        locate(ctx, sales)
        ids = {s["id"] for s in sales}
        # a stored inferred sale of this year that the roll no longer shows goes (a roll correction); recorded rows
        # are never removed
        sale_year = f"{year - 1:04d}"
        removed = ctx.store.remove(CITY, lambda r: r["price_source"] == ROLL_PRICE and r["date"][:4] == sale_year
                                   and r["id"] not in ids, since=f"{sale_year}-01")
        for sale in sales:
            run.add(sale)
        run.flush()
        done[str(year)] = {"edited": layer(year)["edited"], "prevEdited": layer(year - 1)["edited"], "factor": factor,
                           "transfers": len(cur), "sales": len(sales), "byType": dict(kinds), "left": dict(reasons),
                           "removed": removed}
        ctx.log(f"  roll {year}: factor {factor}, {len(cur):,} transfers dated {sale_year}, {len(sales):,} inferred "
                f"sales ({dict(kinds)})")
        del cur, prev
    run.finish()
    ctx.state.update(roll_latest=years[-1])


def harvest(ctx):
    check_robots(ctx)
    harvest_transfers(ctx)
    harvest_rolls(ctx)


# ---- at load time (engine/analytics.py load): areas, and which price each month uses ------------------------------
AREA_DOC = """Areas are ZIP codes, named by their city: the county has no county-wide neighbourhood map, one area per
city is too coarse for Oakland (about 430,000 residents), and ZIP codes are official (USPS; Census ZIP code tabulation
areas, public domain), printed on every sale and parcel, and known to everyone. A ZIP code shared by two cities is
split between them (Oakland and Piedmont share 94610 and 94611), so every area lies in one city or community (the
parcel's situs city today). The small cities and unincorporated communities in WHOLE are one area each: their ZIP shares
are slivers of a few dozen sales a year."""
# about 30,000 residents or fewer (2020 Census) and spread over several ZIP codes, or one ZIP code shared with a city
WHOLE = {"Albany", "Ashland", "Cherryland", "Emeryville", "Fairview", "Hayward Acres", "Piedmont", "San Lorenzo", "Sunol"}


# Shown names (owner decisions 2026-12-03 and 2026-12-04): areas stay ZIP codes (the keys above never change), but no
# shown name holds a ZIP code (the ZIP is shown beside the name on the site). An area in a city that publishes
# neighbourhood outlines is labelled by its main neighbourhood(s) by share of the area's residential land ("Rockridge ·
# Oakland" where one or two cover at least half of it, else its two largest still unused: "Montclair & Piedmont Pines ·
# Oakland"; no neighbourhood names two areas); a town's only area by the town ("Dublin"); a town without outlines by
# the compass ("North Livermore"); a sliver of a few parcels as an edge of its town ("Southeast edge of Castro
# Valley"). Chosen once by tools/alameda_area_names.py and kept in alameda_names.json with every share, the rule used
# and the weighting basis.
NAMES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alameda_names.json")


def _names_doc():
    try:
        with open(NAMES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"areas": {}, "sources": {}}


def city_of(area):
    """"Oakland 94618" -> "Oakland"; "Piedmont" -> "Piedmont"."""
    head, _, tail = area.rpartition(" ")
    return head if tail.isdigit() and len(tail) == 5 else area


def area_town(key):
    """An area key's town: "Oakland 94618|" -> "Oakland", "San Lorenzo|" -> "San Lorenzo"."""
    return city_of(key.split("|")[0])


# The county's towns as the 2020 Census outlines them (incorporated cities, then census-designated places for the
# unincorporated communities); the rest of the county is unincorporated land with no place outline.
TOWNS = ["Alameda", "Albany", "Berkeley", "Dublin", "Emeryville", "Fremont", "Hayward", "Livermore", "Newark", "Oakland",
         "Piedmont", "Pleasanton", "San Leandro", "Union City",
         "Ashland", "Castro Valley", "Cherryland", "Fairview", "San Lorenzo", "Sunol"]
# unincorporated communities (policed by the Sheriff's Office): their areas share the county's land outside every town
UNINCORPORATED = ["Ashland", "Castro Valley", "Cherryland", "Fairview", "Hayward Acres", "San Lorenzo", "Sunol"]


def area_names():
    """{key name ("Oakland 94618"): shown name ("Rockridge · Oakland", "North Livermore", "Dublin")} for every area."""
    return {k: v["label"] for k, v in _names_doc()["areas"].items() if v.get("label")}


def area_name_parts():
    """{key name: [[neighbourhood, % of the area's residential land], ...] (largest three, then any other named)} behind
    each name chosen by neighbourhood."""
    return {k: v["parts"] for k, v in _names_doc()["areas"].items() if v.get("named")}


def name_sources():
    """The neighbourhood outline layers behind the names, for the sources list (licence "" where none is stated)."""
    return [{"name": f"Neighborhood outlines, {city} (area names only)", "publisher": v["publisher"], "url": v["page"],
             "licence": v["licence"] or "none stated"} for city, v in _names_doc()["sources"].items()]


def list_as_of(state):
    """The day (ISO) the county last edited its transfer list, as last read (state "transfers_edited", epoch ms), or
    None: the newest sales the site shows are a snapshot of that day, not of today."""
    stamp = state.get("transfers_edited")
    if not isinstance(stamp, (int, float)):
        return None
    return dt.datetime.fromtimestamp(stamp / 1000, dt.timezone.utc).date().isoformat()


def recorded_from(rows):
    """The first day of recorded prices held (the transfer list's earliest sale kept), or None."""
    dates = [r["date"] for r in rows if r.get("source") != ROLL_PRICE]
    return min(dates) if dates else None


def area_of(row):
    """A row's area key: "City ZIP|" ("Oakland 94611|"), or "City|" for a place in WHOLE (analytics.load gives
    "City|ZIP" from the store). The key holds the ZIP code; the shown name never does (area_names)."""
    city, _, zip_code = row["key"].partition("|")
    return f"{city}|" if city in WHOLE else f"{city} {zip_code}|" if city and zip_code else ""


# Home types whose own price series (Market, by home type) show tax-roll estimates before recorded prices begin.
# Decision (2026-12-03, from price_check on the stored sales): over April 2024 - December 2025 the yearly median of
# estimates ran 3.2% and 2.7% below recorded prices for houses, -2.4% and +0.2% for 2-4 units, but 7.1% and 5.5% below
# for condos (after leaving out shared documents; 12.7% and 15.8% before). So the condo series starts where recorded
# prices do. Condo estimates still count in the all-homes and area figures, each marked "≈": leaving them out there
# would raise those medians before April 2024 by about a tenth (condos are a fifth of sales at about 0.55 times the
# house price), a far larger error than the condo estimates' (all-homes estimates ran 4.0% and 3.3% low).
ESTIMATED_TYPES = (SINGLE, MULTI)


def prepare_sales(rows):
    """cities.py's record rule for the county (prepare_rows, every home type kept)."""
    return prepare_rows(rows)


def prepare_rows(rows, roll_types=None):
    """The sales the site uses. Recorded prices from the first recorded day on; before it, prices inferred from the
    roll (`roll_types`: the home types whose inferred prices are used; default all). An inferred sale of a parcel
    and month with a recorded one is dropped too. Each row's area key is its city and ZIP code (area_of)."""
    for r in rows:
        r["key"] = area_of(r)
    start = recorded_from(rows)
    recorded = {(r["parcel"], r["month"]) for r in rows if r.get("source") != ROLL_PRICE}
    twins = repeated_documents(rows)
    out = []
    for r in rows:
        if r["id"] in twins:
            continue
        if r.get("source") == ROLL_PRICE:
            if start and r["date"] >= start:
                continue
            if (r["parcel"], r["month"]) in recorded:
                continue
            if roll_types is not None and r["type"] not in roll_types:
                continue
        out.append(r)
    return out


def document_of(row_id):
    """The recorded document behind a transfer-list row id ("doc-<prefix>-<series>-<parcel>") as "prefix-series", or
    None for any other row."""
    parts = str(row_id).split("-", 3)
    return f"{parts[1]}-{parts[2]}" if len(parts) == 4 and parts[0] == "doc" else None


def repeated_documents(rows):
    """Ids of recorded rows to drop because another row holds the same document, date and price: a sale kept is always
    a document on one parcel, so two such rows are one sale seen under two parcel ids (the county renumbered the parcel
    while the sale was on its list). The row kept: the one with a location, then the later id."""
    by_doc = defaultdict(list)
    for r in rows:
        doc = document_of(r["id"]) if r.get("source") != ROLL_PRICE else None
        if doc:
            by_doc[(doc, r["date"], r["price"])].append(r)
    drop = set()
    for same in by_doc.values():
        if len(same) > 1:
            same.sort(key=lambda r: (r.get("lat") is not None, r["id"]))
            drop.update(r["id"] for r in same[:-1])
    return drop


# ---- the rule measured in the engine's own records ----------------------------------------------------------------
def _median(values):
    return round(statistics.median(values)) if values else None


def price_check(rows, min_n=20):
    """Inferred against recorded prices over the months both cover (the transfer list's start to the last inferred
    sale), from the stored rows (before prepare_rows). Per home type and year, and per home type and area: sales
    and medians on each side and the inferred median's gap (%). Per home: the share of inferred sales with a
    recorded sale of the same parcel within 31 days, and of those, the share within 2% and 5% of the recorded price."""
    start = recorded_from(rows)
    inferred = [r for r in rows if r.get("source") == ROLL_PRICE and start and r["date"] >= start]
    keys = {id(r): area_of(r) for r in rows}
    if not inferred:
        return None
    end = max(r["date"] for r in inferred)
    recorded = [r for r in rows if r.get("source") != ROLL_PRICE and start <= r["date"] <= end]

    def gap(a, b):
        return round((a / b - 1) * 100, 1) if a and b else None

    def table(key):
        inf, rec = defaultdict(list), defaultdict(list)
        for r in inferred:
            inf[key(r)].append(r["price"])
        for r in recorded:
            rec[key(r)].append(r["price"])
        out = []
        for k in sorted(set(inf) | set(rec), key=str):
            a, b = inf.get(k, []), rec.get(k, [])
            out.append({"key": list(k), "inferred": len(a), "recorded": len(b), "inferredMedian": _median(a),
                        "recordedMedian": _median(b),
                        "gap": gap(_median(a), _median(b)) if min(len(a), len(b)) >= min_n else None})
        return out

    by_parcel = defaultdict(list)
    for r in recorded:
        by_parcel[r["parcel"]].append(r)
    homes = {}
    for t in sorted({r["type"] for r in inferred}):
        mine = [r for r in inferred if r["type"] == t]
        matched = []
        for r in mine:
            d = dt.date.fromisoformat(r["date"])
            near = [x for x in by_parcel.get(r["parcel"], []) if abs((dt.date.fromisoformat(x["date"]) - d).days) <= 31]
            if near:
                matched.append(r["price"] / near[0]["price"] - 1)
        homes[t] = {"inferred": len(mine), "matched": len(matched),
                    "matchedPct": round(len(matched) / len(mine) * 100, 1) if mine else None,
                    "within2": round(sum(abs(x) <= 0.02 for x in matched) / len(matched) * 100, 1) if matched else None,
                    "within5": round(sum(abs(x) <= 0.05 for x in matched) / len(matched) * 100, 1) if matched else None}
    areas = table(lambda r: (r["type"], keys[id(r)]))
    spread = {}
    for t in sorted({r["type"] for r in inferred}):
        gaps = sorted(a["gap"] for a in areas if a["key"][0] == t and a["gap"] is not None)
        spread[t] = {"areas": len(gaps), "medianGap": round(statistics.median(gaps), 1) if gaps else None,
                     "within5": round(sum(abs(g) <= 5 for g in gaps) / len(gaps) * 100) if gaps else None}
    by_year = table(lambda r: (r["type"], r["date"][:4])) + table(lambda r: ("All homes", r["date"][:4]))
    return {"from": start, "to": end, "byYear": by_year, "homes": homes,
            "byArea": areas, "areaGaps": spread}
