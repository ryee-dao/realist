"""Norfolk, Virginia (an independent city): recorded sale prices from the city's yearly property assessment files.

Source: City of Norfolk open data (data.norfolk.gov, Socrata), "Property Assessment and Sales". Each fiscal year's
file holds one row per parcel building (an `extension`: R01, R02 ... for homes, C01 ... for commercial buildings)
with the parcel's MOST RECENT recorded transfer only: its date, price (consideration) and deed document number. The
current file (FY27) is updated daily; the city keeps a frozen copy of each earlier year with the same columns (FY23
names three of them differently: LIVING_COLUMNS).

History is rebuilt in two passes, the idea behind Philadelphia's deeds file plus property records:
  1. the frozen yearly copies (FY19 on), oldest first: each copy shows every parcel's latest sale as of that year, so
     together they hold most sales since about 2018 (a home sold twice between two copies shows only its later sale);
  2. the current file, which adds the newest sales.
The same sale shows up in many copies: it is one sale per (document number, parcel), the latest copy's row winning
(a corrected date or price replaces the earlier one). The city occasionally re-files a sale under a new document
number: two sales of one parcel at the same price within DUPLICATE_DAYS are one sale, and the newer copy's row is
kept (same_sale).

No arm's-length flag is published. A sale is kept when its price is at least $10,000 (schema.MIN_PRICE: $0 and token
transfers go) and its document names only one parcel: a document found on two or more parcels, in any copy, is a
package price, not one home's (shared_documents). Owner, grantor and grantee columns are never requested: every
query names its columns (sales_select).

Locations. The sale rows carry no coordinates. The city's "Address Information" file gives each GPIN (the parcel's
map number) its centroid; the join is by GPIN. Condo units share their building's GPIN, so a condo sale is placed
at its building's centre point: right for the area, and the map shows the building. Each sale's area (the city's
87 Planning Districts, which cover the whole city) comes from those points in the district outlines
(cities.py boundaries, analytics.place_in_boundaries).

Size, year built and assessed value are the parcel's CURRENT figures from the copy that holds the sale (not as of the
sale date), as for Philadelphia's property records. No beds or baths are in these files.

Robots: data.norfolk.gov serves a robots.txt (checked 2026-12-10: the data API is allowed, Crawl-delay 1): it is
obeyed through robots.obey_robots, Crawl-delay included. gisshare.norfolk.gov (the district outlines) has no
robots.txt (404, so no rules); it is on robots.GOVERNMENT_DATA_HOSTS for the city's OpenData folder only. Any
refusal of the data stops the harvest.
"""
import datetime as dt
import json
import os
from collections import defaultdict

from .. import runlog
from ..http import FetchError, arcgis_pages, socrata_pages, socrata_updated_at, sql_date
from ..robots import obey_robots
from ..schema import CONDO, MIN_PRICE, MULTI, SINGLE, clean_text, title, to_int
from . import FormatChanged, SourceRun

CITY = "norfolk"
BASE = "https://data.norfolk.gov"
HOST = "data.norfolk.gov"
CURRENT = "qva7-tzrf"                 # Property Assessment and Sales - FY27, updated daily
YEARLY = [                            # the frozen copies, oldest first (names checked against the portal, 2026-12-10)
    ("FY19", "th3n-jr9u"), ("FY20", "pdf2-gh9c"), ("FY21", "8bfx-a5g8"), ("FY22", "7tu9-2ytx"),
    ("FY23", "yvpm-8aid"), ("FY24", "9gmp-9x4c"), ("FY25", "g7sg-tivf"), ("FY26", "m5ya-5grb"),
]
ADDRESSES = "ere7-kake"               # Address Information: GPIN -> parcel centroid
DISTRICTS = ("https://gisshare.norfolk.gov/pubserver/rest/services/OpenData/Planning/FeatureServer/2/query"
             "?where=1%3D1&outFields=TEXT&returnGeometry=true&outSR=4326&f=geojson")
PACE = 1.0                            # data.norfolk.gov asks for a 1-second gap (Crawl-delay: 1); a longer one wins
ROBOTS_AGENT = "Realist"
DUPLICATE_DAYS = 31                   # one parcel, one price, two documents this close: the same sale filed twice

# FY23 names the living area and year built differently from every other copy
LIVING_COLUMNS = {"yvpm-8aid": ("finished_living_area", "dwelling_year_built")}
DEFAULT_LIVING = ("residential_finished_living", "improvement_year_built")

# Home type by the assessor's class code (the first three characters of property_class_description), which every
# yearly copy writes the same way. The use labels are not stable: FY22 (7tu9-2ytx) labels homes "S/F Detached",
# "Res Duplex Designed", "Res 2-4 Condo Designed" where every other copy says "Single Family - Detached", "Duplex",
# "Condominium" (checked on all nine copies, 2026-12-10). 510-518 single family (511 townhomes, 518 with an added
# dwelling unit), 520-541 duplexes to fourplexes, 550-557 condominiums. Every other class (apartments of 5+ units,
# commercial, vacant land, 522 outbuildings, 547/548, 558 co-ops (one sale since 2019), 559 boat slips, non-taxable)
# is left out. USES is the fallback for a row whose class code cannot be read.
def class_type(code):
    if code is None:
        return None
    if 510 <= code <= 518:
        return SINGLE
    if code in (520, 521, 530, 531, 540, 541):
        return MULTI
    if 550 <= code <= 557:
        return CONDO
    return None


def class_code(text):
    """The class code at the start of property_class_description ("513 S/F Detached =2 but <3 Sty" -> 513)."""
    head = clean_text(text)[:3]
    return int(head) if head.isdigit() else None


# labels of non-home uses seen in the copies when their class code is unreadable (not a format change)
KNOWN_OTHER = {"Vacant Land", "Non-Taxable", "Commercial", "Apartment", "Industrial", "Residential Outbuilding",
               "Residential", "Co-op", "Residential Leasehold", ""}
UNREADABLE_SHARE = 0.02    # more rows than this in a copy with no class code and no known label: the format changed
USES = {
    "Single Family - Detached": SINGLE, "Single Family - Attached": SINGLE,
    "Condominium": CONDO,
    "Duplex": MULTI, "Triplex": MULTI, "Fourplex": MULTI,
}

R_SHARED = "deed covers several properties"
R_NO_DOC = "no document number"
R_REFILED = "same sale filed again under another document"
R_MIXED = "home on a parcel with a non-home building"
R_LOW = "price under half the assessed value (deed type not on record)"
LOW_SHARE = 0.5            # a sale with no deed type on record at under half that year's assessment is not kept


def sales_select(dataset):
    """The columns read from one yearly file, named one by one (never owner, grantor or grantee)."""
    living, built = LIVING_COLUMNS.get(dataset, DEFAULT_LIVING)
    return ("parcel_id, gpin, extension, property_street_number, property_street_direction, property_street_name, "
            f"property_street_type, unit_number, property_zip, property_use, property_class_description, {living} as living, {built} as yb, "
            "current_total_value, transfer_date, consideration, document_number")


def parcel_key(value):
    """A parcel or GPIN number as plain digits: the files give "00027000", "27000" or 27000 for the same parcel."""
    text = clean_text(value)
    if not text:
        return ""
    try:
        return str(int(float(text)))
    except ValueError:
        return text


def doc_key(value):
    """A deed document number as written, without the trailing spaces some copies carry ("180014970 ")."""
    return clean_text(value)


def sale_id(doc, parcel):
    return f"{doc}-{parcel}"


def fold(rows):
    """One record per (document, parcel) from one file's rows: a parcel with several buildings has a row each, all
    carrying the same sale. Living area adds up across buildings; the uses of every building are kept."""
    out = {}
    for row in rows:
        parcel, doc = parcel_key(row.get("parcel_id")), doc_key(row.get("document_number"))
        key = (doc, parcel)
        rec = out.get(key)
        if rec is None:
            rec = out[key] = {
                "parcel": parcel, "doc": doc, "gpin": parcel_key(row.get("gpin")),
                "date": str(row.get("transfer_date") or "")[:10], "price": to_int(row.get("consideration")),
                "address": address_of(row), "zip": clean_text(row.get("property_zip"))[:5],
                "uses": [], "classes": [], "living": 0, "yb": to_int(row.get("yb")), "assessed": to_int(row.get("current_total_value")),
            }
        rec["uses"].append(clean_text(row.get("property_use")))
        rec["classes"].append(class_code(row.get("property_class_description")))
        rec["living"] += to_int(row.get("living")) or 0
        if rec["yb"] is None:
            rec["yb"] = to_int(row.get("yb"))
    return out


def address_of(row):
    number = clean_text(row.get("property_street_number"))
    number = parcel_key(number) if number.replace(".", "").isdigit() else number
    parts = [number, row.get("property_street_direction"), row.get("property_street_name"), row.get("property_street_type")]
    address = title(" ".join(clean_text(p) for p in parts if clean_text(p)))
    unit = clean_text(row.get("unit_number"))
    return f"{address} #{unit}" if unit and address else address


def building_types(uses, classes=None):
    """Each building's home type: by its class code, else by its use label (None: not a home)."""
    classes = list(classes or [])
    classes += [None] * (len(uses) - len(classes))
    return [class_type(c) if c is not None else USES.get(u) for u, c in zip(uses, classes)]


def home_type(uses, classes=None):
    """The home type of a parcel's sale from its buildings (class codes first, use labels as the fallback). Two or more
    homes on one parcel sold together are multi-family (one price for them all); a home on a parcel that also has a
    non-home building is left out."""
    kinds = building_types(uses, classes)
    if not kinds or any(k is None for k in kinds):
        return None
    if len(kinds) > 1 and all(k == SINGLE for k in kinds):
        return MULTI
    return kinds[0]


def shared_documents(copies):
    """Documents found on more than one parcel in any copy: one price for several properties."""
    parcels = defaultdict(set)
    for recs in copies:
        for doc, parcel in recs:
            if doc:
                parcels[doc].add(parcel)
    return {doc for doc, held in parcels.items() if len(held) > 1}


def merge(copies):
    """{(doc, parcel): (record, rank)} over the copies, oldest first: the latest copy holding a sale wins (its date and
    price are the city's newest word on it). rank is the copy's position. Each record also carries "assessed_then":
    the assessment in the FIRST copy that holds the sale (the year of the sale, as near as the copies get)."""
    out = {}
    for rank, recs in enumerate(copies):
        for key, rec in recs.items():
            first = out[key][0].get("assessed_then") if key in out else rec["assessed"]
            out[key] = ({**rec, "assessed_then": first}, rank)
    return out


def copy_check(name, rows_read, unreadable, kept):
    """Fail loudly when a copy's layout changed: too many rows whose home type cannot be read at all, or a copy that
    read rows yet gives not one kept sale (both are what the FY22 labels did before class codes were used)."""
    if rows_read and unreadable > UNREADABLE_SHARE * rows_read:
        raise FormatChanged(f"{name}: {unreadable:,} of {rows_read:,} rows have no readable home type")
    if rows_read >= 100 and not kept:
        raise FormatChanged(f"{name}: {rows_read:,} sales read, none kept")


def _days(a, b):
    try:
        return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except ValueError:
        return 10 ** 6


def same_sale(sales):
    """The ids among `sales` (tuples of id, parcel, date, price, rank) that repeat another sale of the same parcel
    under a different document: the same day, or the same price at most DUPLICATE_DAYS apart (a re-filed deed). The
    one with the highest rank stays (the newest copy; then the later date, then the higher id); every other is
    returned. Two deeds of one home on the same day at different prices (a wholesaler's double closing: the
    assignment leg is not a market sale) count once, at the kept deed's price. A resale at another price on a later
    day (the two legs of a flip) is two sales, both kept. The same rule for the yearly files, the assessor's slots and
    stored sales: no two sales drop each other."""
    by_parcel = defaultdict(list)
    for s in sales:
        if s[1] and s[3]:
            by_parcel[s[1]].append(s)
    drop = set()
    for group in by_parcel.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda s: (s[4], s[2], s[0]), reverse=True)    # the keeper of each cluster comes first
        kept = []
        for s in group:
            if any(k[2] == s[2] or (k[3] == s[3] and _days(k[2], s[2]) <= DUPLICATE_DAYS) for k in kept):
                drop.add(s[0])
            else:
                kept.append(s)
    return drop


def deed_verdict(transfer):
    """Why a recorded transfer is not an ordinary sale, from the assessor's own codes, or None (an ordinary sale, or a
    sale the table does not hold: no slot, or blank codes). See ARMS_LENGTH."""
    if not transfer:
        return None
    kind, deed = transfer.get("tt", "").upper(), transfer.get("deed", "").upper()
    if kind == "M":
        return R_SHARED
    if kind and kind != "S":
        return R_EXCLUDED
    if not deed or deed in ARMS_LENGTH:
        return None
    return R_FORCED if deed in FORCED else R_NOT_SALE


def normalize(norm, rec, places, shared, transfer=None, record=None):
    """One folded record judged into a sale row (or a counted rejection). `transfer`: the assessor table's slot for
    the same document and parcel, if it holds one; `record`: the parcel's current characteristics (beds)."""
    norm.peek(date=rec["date"], price=rec["price"], address=rec["address"], kind=" + ".join(rec["uses"]))
    if not rec["doc"]:
        return norm.reject(R_NO_DOC)
    if rec["doc"] in shared:
        return norm.reject(R_SHARED)
    price = to_int(rec["price"]) or 0
    why = deed_verdict(transfer) if price >= MIN_PRICE else None   # $0 deeds: the price rule says it
    if why:
        return norm.reject(why)
    kind = home_type(rec["uses"], rec.get("classes"))
    if kind is None and any(building_types(rec["uses"], rec.get("classes"))):
        return norm.reject(R_MIXED)
    # no deed type on record (the table keeps a home's last three transfers only): a price under half that year's
    # assessment is the mark of a non-market transfer (gift, family, foreclosure) and is not kept
    then = to_int(rec.get("assessed_then") or rec.get("assessed"))
    unchecked = not transfer or not (transfer.get("tt") or transfer.get("deed"))
    if kind and unchecked and price >= MIN_PRICE and then and price < LOW_SHARE * then:
        return norm.reject(R_LOW)
    lat, lon = places.get(rec["gpin"], (None, None))
    return norm.sale(
        id=sale_id(rec["doc"], rec["parcel"]), date=rec["date"], price=rec["price"], type=kind,
        address=rec["address"], zip=rec["zip"], sqft=rec["living"] or None, year_built=rec["yb"],
        # the shown assessment is today's, the same year for every sale (the assessor's table, fiscal 2027); the
        # year-of-sale value above stays internal (the unchecked-deed rule only)
        beds=(record or {}).get("beds") or None, lat=lat, lon=lon, assessed=(record or {}).get("total") or None,
        parcel=rec["parcel"],
    )


def check_robots(ctx, datasets):
    """data.norfolk.gov's robots.txt through the engine's one rule: every dataset read must be allowed, and its
    Crawl-delay (1 second when checked) is honoured. Anything else stops the harvest."""
    paths = [f"/resource/{d}.json" for d in datasets] + [f"/api/views/{CURRENT}.json"]
    obey_robots(ctx.client, HOST, paths, ROBOTS_AGENT, PACE, log=ctx.log)


def read_copy(ctx, dataset, since):
    return fold(socrata_pages(ctx.client, BASE, dataset, sales_select(dataset),
                              f"transfer_date >= '{sql_date(since)}'"))


def read_places(ctx):
    """{GPIN: (lat, lon)} from the Address Information file. A GPIN with several addresses (a condo building, a
    parcel with several units) keeps its first centroid: they sit metres apart."""
    places = {}
    for row in socrata_pages(ctx.client, BASE, ADDRESSES, "gpin, parcel_centroid_latitude, parcel_centroid_longitude",
                             "parcel_centroid_latitude is not null"):
        gpin = parcel_key(row.get("gpin"))
        if gpin and gpin not in places:
            places[gpin] = (row.get("parcel_centroid_latitude"), row.get("parcel_centroid_longitude"))
    return places


def stored_window(store, since):
    """(id, parcel, date, price, rank -1) of the stored sales from a month before `since` on: an incremental run checks
    its new sales against them for a sale re-filed under another document."""
    start = (dt.date.fromisoformat(since[:10]) - dt.timedelta(days=DUPLICATE_DAYS + 1)).isoformat()[:7]
    out = []
    for month in store.months(CITY):
        if month >= start:
            for r in store.read_month(CITY, month).values():
                out.append((r["id"], r["parcel"], r["date"], to_int(r["price"]), -1))
    return out


# ---- the assessor's real estate table: transfer slots and current characteristics ---------------------------------
# The city's public map server holds the Real Estate Assessor's table behind its property-search site: one row per
# parcel building (74,345 rows, December 2026), with each home's current characteristics (bedrooms, baths, living
# area, year built, condition, grade, stories) and its last three recorded transfers (date, price, document number,
# transfer type, deed type). Read with an explicit field list: owner, mailing, grantee and image fields are never
# requested. Paged by OBJECTID, 1,000 rows a request, RECORDS_PACE seconds apart (about 75 requests, 3 minutes), at
# most weekly. The host has no robots.txt (404); its NORFOLKAIR folder is on robots.GOVERNMENT_DATA_HOSTS. Any refusal
# stops the read; the second service (the same table under another map) is tried only after a failure that is not a
# refusal. REALIST_NORFOLK_RECORDS names a local JSON-lines file of the same rows to read instead (a local build).
RECORDS = ["https://gisshare.norfolk.gov/server/rest/services/NORFOLKAIR/AIR_Basemap2284/MapServer/47",
           "https://gisshare.norfolk.gov/server/rest/services/NORFOLKAIR/AIR_Basemap/MapServer/47"]
RECORDS_HOST = "gisshare.norfolk.gov"
RECORDS_PATH = "/server/rest/services/NORFOLKAIR/"
RECORDS_PACE = 2.5
RECORDS_FILE_ENV = "REALIST_NORFOLK_RECORDS"
RECORDS_REFRESH_DAYS = 7
RECORD_FIELDS = ("LRSN,Parcel_id,extension,improvement_id,extbldgnum,property_class,property_use,"
                 "finish_living_area,dwelling_year_built,dwelling_Condition,Grade,bedrooms,full_baths,half_baths,"
                 "mkt_house_type,story_height,StrtZip,UpdtDate,Total1,"
                 "Pxfer_date1,consideration1,DocNum1,TransType1,deedtype1,"
                 "Pxfer_date2,consideration2,DocNum2,TransType2,deedtype2,"
                 "Pxfer_date3,consideration3,DocNum3,TransType3,deedtype3")
CHAR_COLUMNS = ["beds", "fbaths", "hbaths", "sqft", "yb", "cond", "grade", "stories", "house", "cls", "total"]
TRANSFER_COLUMNS = ["date", "price", "tt", "deed"]
HOME_CLASSES = range(510, 558)        # 510-518 single family, 520-541 two to four units, 550-557 condos

# Transfer and deed types. The city publishes no code list for this table; the meanings below are read from the codes'
# usual Virginia names and checked against the prices (slots dated 2015 on, December 2026; share of transfers priced
# $10,000+, and for homes from 2022 the median price / current assessment):
#   TransType S (single parcel): 70,388 transfers, 70% priced, 0.95 of assessment (with a BS deed)
#             M (several parcels): 2,820, 64% priced; the same documents the yearly files show on several parcels
#             X (excluded): 4,842, 27% priced
#   deed BS bargain and sale (the ordinary sale deed): 53,120, 93% priced, 0.95;  DA deed of assumption: 313, 89%, 0.91
#        FT trustee's (foreclosure) deed: 2,187, 97% priced, 0.70;  SC special commissioner's (court) deed: 232, 69%, 0.62
#        DF deed in lieu of foreclosure: 181, 89%, 0.68;  QC quitclaim: 1,127, 8%, 0.36;  DG gift: 7,925, 0.2%;
#        WI will: 3,249, none priced; DC correction (re-records an earlier deed): 2,675, 3%; LH, DT, NC, DD, DV ... rare
#        and almost never priced.
# Kept: TransType S with a BS or DA deed (or blank codes, i.e. unknown). Foreclosure and court sales are market
# transactions but not ordinary ones (they sell about 30% under assessment and would pull area medians down).
ARMS_LENGTH = {"BS", "DA"}
FORCED = {"FT", "SC", "DF"}
R_FORCED = "foreclosure or court-ordered sale (deed type)"
R_NOT_SALE = "not an ordinary sale (gift, quitclaim, correction or other deed type)"
R_EXCLUDED = "transfer the assessor marks as excluded"
R_NO_RECORD = "no current parcel record to place the sale"


def _ms_date(value):
    try:
        return dt.datetime.fromtimestamp(int(value) / 1000, dt.timezone.utc).date().isoformat() if value else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def transfer_slots(rows):
    """{(document, parcel): {"date", "price", "tt", "deed"}} from the table's three transfer slots. A parcel's building
    rows repeat its slots: one entry each. A slot with no document number cannot be matched or kept."""
    out = {}
    for row in rows:
        parcel = parcel_key(row.get("Parcel_id"))
        for i in (1, 2, 3):
            doc, date = doc_key(row.get(f"DocNum{i}")), _ms_date(row.get(f"Pxfer_date{i}"))
            if not parcel or not doc or not date:
                continue
            out[(doc, parcel)] = {"date": date, "price": to_int(row.get(f"consideration{i}")) or 0,
                                  "tt": clean_text(row.get(f"TransType{i}")).upper(),
                                  "deed": clean_text(row.get(f"deedtype{i}")).upper()}
    return out


def parcel_records(rows):
    """{parcel: current characteristics} for home parcels: bedrooms and baths added over a parcel's dwellings (a
    duplex's two units, two houses on one lot); condition, grade, stories and house type from its first dwelling."""
    out = {}
    for row in sorted(rows, key=lambda r: (to_int(r.get("extbldgnum")) or 99, clean_text(r.get("extension")))):
        cls = to_int(row.get("property_class"))
        parcel = parcel_key(row.get("Parcel_id"))
        if not parcel or cls not in HOME_CLASSES:
            continue
        rec = out.get(parcel)
        if rec is None:
            rec = out[parcel] = {"beds": 0, "fbaths": 0, "hbaths": 0, "sqft": 0, "yb": to_int(row.get("dwelling_year_built")) or "",
                                 "cond": clean_text(row.get("dwelling_Condition")), "grade": clean_text(row.get("Grade")),
                                 "stories": clean_text(row.get("story_height")), "house": clean_text(row.get("mkt_house_type")),
                                 "cls": cls, "total": to_int(row.get("Total1")) or ""}
        for col, field in (("beds", "bedrooms"), ("fbaths", "full_baths"), ("hbaths", "half_baths"), ("sqft", "finish_living_area")):
            rec[col] += to_int(row.get(field)) or 0
    for rec in out.values():
        for col in ("beds", "fbaths", "hbaths", "sqft"):
            rec[col] = rec[col] or ""
    return out


def read_records(ctx):
    """The table's rows: from REALIST_NORFOLK_RECORDS when set, else from the city's map server (see RECORDS)."""
    path = os.environ.get(RECORDS_FILE_ENV)
    if path:
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    obey_robots(ctx.client, RECORDS_HOST, [RECORDS_PATH], ROBOTS_AGENT, RECORDS_PACE, log=ctx.log)
    error = None
    for url in RECORDS:
        try:
            return list(arcgis_pages(ctx.client, {"url": url, "oid": "OBJECTID", "max": 1000}, RECORD_FIELDS, "1=1"))
        except FetchError as e:
            if runlog.is_refusal(e):
                raise
            error = e
    raise error


def load_records(ctx):
    """(characteristics by parcel, transfer slots by (document, parcel)): read again at most weekly, else held."""
    held_chars, held_slots = ctx.store.read_lookup(CHAR_LOOKUP), ctx.store.read_lookup(TRANSFER_LOOKUP)
    pulled = ctx.state.get("records_pulled")
    fresh = pulled and (ctx.today - dt.date.fromisoformat(pulled)).days < RECORDS_REFRESH_DAYS
    if held_chars and fresh and not ctx.full and not os.environ.get(RECORDS_FILE_ENV):
        return held_chars, {tuple(k.split("|", 1)): {**v, "price": to_int(v["price"]) or 0} for k, v in held_slots.items()}
    try:
        rows = read_records(ctx)
    except FetchError as e:     # the yearly files still give every sale; the held table (if any) keeps its rules
        kind, reason = runlog.classify(e)
        ctx.log(f"  assessor table not read ({kind}/{reason}); using the copy held from {pulled or 'never'}")
        return held_chars, {tuple(k.split("|", 1)): {**v, "price": to_int(v["price"]) or 0} for k, v in held_slots.items()}
    chars, slots = parcel_records(rows), transfer_slots(rows)
    ctx.store.write_lookup(CHAR_LOOKUP, chars, CHAR_COLUMNS)
    ctx.store.write_lookup(TRANSFER_LOOKUP, {f"{d}|{p}": v for (d, p), v in slots.items()}, TRANSFER_COLUMNS)
    ctx.state["records_pulled"] = ctx.today.isoformat()
    ctx.log(f"  assessor table: {len(rows):,} rows, {len(chars):,} home parcels, {len(slots):,} recorded transfers")
    return chars, slots


CHAR_LOOKUP = f"{CITY}_characteristics"     # characteristics.lookup_name(CITY): the price model reads it
TRANSFER_LOOKUP = f"{CITY}_transfers"


def recover(norm, slots, merged, latest, places, shared, records, since):
    """Sales the yearly files miss (a home sold twice between two copies, or a deed newer than the current file),
    from the table's transfer slots: an ordinary sale (deed_verdict) of a home parcel, dated from `since` on, whose
    document the files do not hold for that parcel. It is placed and typed by the parcel's current file record
    (`latest`: parcel -> folded record). Returns [(sale, rank)] with rank above every copy's."""
    out = []
    rank = 10 ** 6
    for (doc, parcel), t in slots.items():
        if t["date"] < since or (doc, parcel) in merged or parcel not in records:
            continue
        base = latest.get(parcel)
        if base is None:
            norm.peek(date=t["date"], price=t["price"], address="", kind="")
            norm.reject(R_NO_RECORD)
            continue
        rec = {**base, "doc": doc, "date": t["date"], "price": t["price"]}
        sale = normalize(norm, rec, places, shared, transfer=t, record=records.get(parcel))
        if sale:
            out.append((sale, rank))
    return out


def harvest(ctx):
    run = SourceRun(ctx, CITY, "Property assessment and sales files (current and yearly copies)", CURRENT)
    datasets = [d for _, d in YEARLY] + [CURRENT] if ctx.full else [CURRENT]
    check_robots(ctx, datasets + [ADDRESSES])
    stamp = socrata_updated_at(ctx.client, BASE, CURRENT)
    if not ctx.full and stamp and stamp == ctx.state.get("sales_updated_at"):
        return run.skip("source unchanged since last pull")
    copies = []
    for dataset in datasets:
        copies.append(read_copy(ctx, dataset, ctx.since))
        ctx.log(f"  {dataset}: {len(copies[-1]):,} sales since {ctx.since}")
    shared = shared_documents(copies)
    merged = merge(copies)
    places = read_places(ctx)
    records, slots = load_records(ctx)
    sales, seen = [], set()
    for (doc, parcel), (rec, rank) in merged.items():
        sale = normalize(run.norm, rec, places, shared, transfer=slots.get((doc, parcel)), record=records.get(parcel))
        if doc:
            seen.add(sale_id(doc, parcel))
        if sale:
            sales.append((sale, rank))
    # second source: sales only the assessor table holds (its last three transfers per home); ranked between the
    # stored sales (-1) and the copies (0+), so a copy's own record of a sale is the one kept
    more = SourceRun(ctx, CITY, "Recorded transfers missing from the yearly files (assessor's table)", RECORDS[0].split("/services/")[1])
    latest = {}
    for rec, rank in sorted(merged.values(), key=lambda x: x[1]):
        latest[rec["parcel"]] = rec
    recovered = [(s, -0.5) for s, _ in recover(more.norm, slots, merged, latest, places, shared, records, ctx.since)]
    # one sale filed twice (same day, or same price within a month), whichever source holds each copy, and on an
    # incremental run against the stored sales too; a resale at another price is a second sale
    held = [] if ctx.full else stored_window(ctx.store, ctx.since)
    fresh = {s["id"] for s, _ in sales + recovered}
    repeats = same_sale([(s["id"], s["parcel"], s["date"], s["price"], rank) for s, rank in sales + recovered]
                        + [h for h in held if h[0] not in fresh])
    # a copy whose layout changed (labels, columns) would silently lose its sales: stop before anything is stored
    if ctx.full:
        for i, (dataset, recs) in enumerate(zip(datasets, copies)):
            unreadable = sum(1 for rec in recs.values() for u, c in zip(rec["uses"], rec["classes"])
                             if c is None and u not in USES and u not in KNOWN_OTHER)
            mine = sum(1 for (sale, rank) in sales if rank == i and sale["id"] not in repeats)
            copy_check(dataset, len(recs), unreadable, mine)
    kept = set()
    for target, pool in ((run, sales), (more, recovered)):
        for sale, _ in pool:
            if sale["id"] in repeats:
                target.norm.rejected[R_REFILED] += 1
                continue
            kept.add(sale["id"])
            seen.add(sale["id"])
            target.add(sale)
        target.flush()
    # what this run judged no longer a sale leaves the store: on a full run every stored sale in the window it no
    # longer keeps; on an incremental run (the current file only, which shows a parcel's latest sale alone) only the
    # sales it read and now rejects, and stored copies of a sale it found filed again
    if ctx.full:
        removed = ctx.store.remove(CITY, lambda r: r["date"] >= ctx.since and r["id"] not in kept, since=ctx.since[:7])
    else:
        gone = (seen - kept) | {h[0] for h in held if h[0] in repeats}
        removed = ctx.store.remove(CITY, lambda r: r["id"] in gone, since=min([ctx.since] + [h[2] for h in held])[:7])
    run.report["removed"] = removed
    run.report["located"] = sum(1 for s, _ in sales if s["lat"] is not None)
    run.finish()
    more.finish()
    ctx.state["sales_updated_at"] = stamp


# ---- area names ---------------------------------------------------------------------------------------------------
# The district outlines name each district in capitals ("NORTH CHESAPEAKE BLVD."). The site shows them in ordinary
# case; the key (and every link) keeps the outline's name. Abbreviations stay in capitals; the outline's one misspelling
# ("LAYFAYETTE") is shown as the neighbourhood's own name.
_KEEP_UPPER = {"ODU", "JANAF"}
_FIXES = {"LAYFAYETTE": "Lafayette"}


def district_label(name):
    if name in _FIXES:
        return _FIXES[name]
    words = []
    for word in clean_text(name).split(" "):
        words.append(word if word in _KEEP_UPPER or word in ("/", "-") else title(word))
    return " ".join(words)


DISTRICT_NAMES = (
    "AZALEA", "BALLENTINE PARK", "BEL-AIRE", "BERKLEY", "BRAMBLETON", "CAMPOSTELLA", "CAMPOSTELLA HEIGHTS", "CAPE VIEW",
    "CHESAPEAKE MANOR", "CHESTERFIELD", "COLEMAN PLACE", "COLONIAL PLACE", "COMMODORE PARK", "CORONADO",
    "CROMWELL ROAD INDUSTRIAL", "CROWN POINT", "DENBY PARK", "DOWNTOWN", "EAST 21st STREET / MONTICELLO", "EAST GHENT",
    "EAST NORVIEW", "EASTON", "EDGEWATER - LARCHMONT", "ESTABROOK", "FOXHALL", "GHENT", "GLENROCK", "GLENWOOD PARK",
    "HUNTERSVILLE", "INDUSTRIAL PARK", "INGLESIDE", "JANAF - MILITARY CENTER", "KEMPSVILLE", "LAKE TAYLOR",
    "LAKE TERRACE", "LAKEWOOD", "LAMBERTS POINT / ODU", "LAMBERTS POINT INDUSTRIAL", "LARRYMORE", "LAYFAYETTE",
    "LIBERTY - ROBERTS PARK", "LINDENWOOD", "MAPLE HALL - HOLLYWOOD", "MEDICAL CENTER", "MERRIMAC PARK", "NAVAL BASE",
    "NAVAL BASE ROAD", "NORFOLK INTERNATIONAL AIRPORT", "NORTH CAMELLIA", "NORTH CHESAPEAKE BLVD.", "NORTH COLLEY",
    "NORTH GHENT", "NORTH SHORE", "NORTHSIDE", "NORVELLA", "NORVIEW", "OAKDALE FARMS", "OCEANAIR", "OCEANVIEW",
    "PAMLICO", "PARK PLACE", "PINEWELL", "POPLAR HALLS", "PRETTY LAKE", "RIVER FORREST", "RIVER OAKS", "ROLAND PARK",
    "ROOSEVELT GARDENS", "ROSEMONT", "SEWELLS GARDENS", "SEWELLS POINT", "SHORE DRIVE", "SNUG HARBOR",
    "SOUTH CAMELLIA", "SOUTHERN SHOPPING CENTER", "SUBURBAN", "SUSSEX", "TALBOT PARK", "TIDEWATER - YOUNG PARK",
    "TIDEWATER DRIVE INDUSTRIAL", "TITUSTOWN", "WARDS CORNER", "WEST 21st STREET", "WEST GHENT", "WEST OCEAN VIEW",
    "WILLOUGHBY", "WILLOW TERRACE",
)


def area_names():
    """{outline name: name shown} for the 87 Planning Districts (cities.py area_names)."""
    return {n: district_label(n) for n in DISTRICT_NAMES}
