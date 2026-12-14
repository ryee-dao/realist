"""Property characteristics per parcel, harvested for the price-drivers model (engine/model.py).

Each city that has them registers a harvester (fills a store lookup keyed by parcel) and a feature function (turns one
sale plus its lookup row into the model's inputs). A city with no entry simply gets no model.

Caveat carried into the output: these are the CURRENT property records, not the record as of each sale date. A home
renovated after a 2020 sale shows today's condition against the 2020 price.

Philadelphia: the Office of Property Assessment's `opa_properties_public` table on the city's Carto SQL API. Only
residential parcels (single and multi family) are read, and only parcels that appear in the stored sales are kept, so
the lookup stays small. Owner and mailing fields are never requested. The listing cards (engine/listing_cards.py)
also look up the record of a listed home that has not sold within the stored sales, by its street address
(phl_records_by_location), so the model can price it from the same fields, and the parcel's position for a listing
whose publisher gave no coordinates.
"""
import datetime as dt
import math
import re

from .http import FetchError, sql_int
from .schema import CONDO, MULTI, SINGLE, to_int

PHL_API = "https://phl.carto.com/api/v2/sql"
PHL_PAGE = 20000
PHL_FIELDS = """
       interior_condition ic, exterior_condition ec, number_of_bathrooms baths,
       number_of_bedrooms beds, number_stories stories, total_livable_area sqft, total_area lot, garage_spaces garage,
       central_air air, basements bsmt, quality_grade grade, view_type vw, fireplaces fp, year_built yb,
       building_code_description_new bdesc, building_code_description bdesc_old, market_value mv
"""
PHL_SQL = "select cartodb_id cid, parcel_number p, " + PHL_FIELDS + """
from opa_properties_public
where category_code_description in ('SINGLE FAMILY', 'MULTI FAMILY') and cartodb_id > {last}
order by cartodb_id limit {page}
"""
PHL_COLUMNS = ["ic", "ec", "baths", "beds", "stories", "sqft", "lot", "garage", "air", "bsmt", "grade", "vw", "fp",
               "yb", "form", "mv"]
REFRESH_DAYS = 7      # the assessor's file changes slowly; pull it at most weekly


def lookup_name(city):
    return f"{city}_characteristics"


def building_form(new_desc, old_desc):
    """Row, twin, detached or apartments, from the assessor's building description (newer coding first)."""
    d = (new_desc or "").upper()
    if d.startswith("ROW") or d.startswith("DOWNTOWN ROW"):
        return "Row"
    if d.startswith("TWIN"):
        return "Twin"
    if d.startswith("APART") or d.startswith("APTS"):
        return "Apartments"
    if d in {"CONVENTIONAL", "CAPE", "COLONIAL", "SPLIT LEVEL", "RANCH", "OLD STYLE", "BUNGALOW", "BI LEVEL",
             "CONTEMPORARY", "TUDOR"}:
        return "Detached"
    if d:
        return "Other"
    o = (old_desc or "").upper()
    if o.startswith("ROW"):
        return "Row"
    if o.startswith("S/D"):
        return "Twin"
    if o.startswith("DET"):
        return "Detached"
    return ""


def phl_record(row):
    """One lookup row (PHL_COLUMNS, all strings) from a row selected with PHL_FIELDS."""
    rec = {c: "" if row.get(c) is None else str(row[c]).strip() for c in PHL_COLUMNS if c != "form"}
    rec["form"] = building_form(row.get("bdesc"), row.get("bdesc_old"))
    return rec


# ---- property records by street address (listings whose home has not sold within the stored sales) ---------------

# Every category is read: single and multi family parcels carry the record the model prices (condos are single family
# parcels with a condo building description), any other parcel (mixed use, vacant land, apartments...) only its
# position, for a map pin. the_geom is the parcel's point in WGS84 (SRID 4326, checked against the live table).
PHL_BY_LOCATION_SQL = " ".join(("""
select parcel_number p, location loc, unit, zip_code zip, category_code_description cat,
       ST_Y(the_geom) lat, ST_X(the_geom) lng, """ + PHL_FIELDS + """
from opa_properties_public
where location in ({locations})
""").split())
PHL_RESIDENTIAL = {"SINGLE FAMILY": SINGLE, "MULTI FAMILY": MULTI}
PHL_BOUNDS = (39.86, 40.14, -75.29, -74.95)   # south, north, west, east: the city boundary's extent, a little padded
PHL_LOCATION_OK = re.compile(r"[0-9]+[A-Z]? [0-9A-Z][0-9A-Z ]{0,58}")   # what phl_location builds; nothing else is sent
PHL_LOCATION_CHUNK = 100       # addresses per query: ~3 kB of URL, well inside Carto's limits


def _ordinal(n):
    n = int(n)
    return f"{n}{'TH' if 10 <= n % 100 <= 20 else {1: 'ST', 2: 'ND', 3: 'RD'}.get(n % 10, 'TH')}"


def phl_location(key):
    """The assessor's `location` text ("1214 S 21ST ST") for a listing_analysis.normalize_address key, or None when
    the result holds anything but capital letters, digits and single spaces (addresses come from listing sites, so
    they are treated as untrusted input)."""
    if not key or not key[0] or not key[1]:
        return None
    words = [_ordinal(w) if w.isdigit() and len(w) <= 4 else w for w in key[1].split()]
    loc = f"{key[0]} {' '.join(words)}"
    return loc if PHL_LOCATION_OK.fullmatch(loc) and "  " not in loc else None


def phl_records_by_location(client, locations):
    """Current OPA parcels at exact street addresses, one Carto query.

    Returns [{"p", "location", "unit", "zip", "lat", "lon", "type", "rec"}]. lat/lon are the parcel's point (absent when
    the table has none). For a single or multi family parcel, rec is a lookup row as harvest_philadelphia writes it and
    type is "Single family", "Multi-family" or "Condo" (single family with a condo building description, as
    engine/sources/philadelphia.py classifies sales; the model is fitted without condos); any other parcel has neither
    (type None): only its position is used. Owner and mailing fields are never requested. Raises ValueError for a
    location outside PHL_LOCATION_OK, FetchError on a bad response."""
    locations = list(locations)
    if not locations or any(not isinstance(loc, str) or not PHL_LOCATION_OK.fullmatch(loc) for loc in locations):
        raise ValueError("refusing an address outside the allowed characters")
    quoted = ", ".join("'" + loc.replace("'", "''") + "'" for loc in locations)   # no quote can pass the check; belt and braces
    return _phl_parcels(client.get_json(PHL_API, {"q": PHL_BY_LOCATION_SQL.format(locations=quoted)}).get("rows"))


def _phl_parcels(rows):
    """The parcels phl_records_by_location returns, from the rows PHL_BY_LOCATION_SQL (or PHL_NEAR_SQL) selects. A row
    without a parcel number and location raises FetchError: an answer that cannot be read is never taken (and cached)
    as "no parcel here"."""
    if not isinstance(rows, list):
        raise FetchError("opa_properties_public: unexpected response")
    out = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("p") or not isinstance(row.get("loc"), str) or not row["loc"].strip():
            raise FetchError("opa_properties_public: unreadable row")
        cat = " ".join(str(row.get("cat") or "").upper().split())
        condo = "CONDO" in f"{row.get('bdesc') or ''} {row.get('bdesc_old') or ''}".upper()
        p = {"p": str(row["p"]), "location": " ".join(str(row["loc"]).upper().split()),
             "unit": str(row.get("unit") or "").strip(), "zip": str(row.get("zip") or "").strip()[:5], "type": None}
        lat, lon = row.get("lat"), row.get("lng")
        if type(lat) in (int, float) and type(lon) in (int, float) and math.isfinite(lat) and math.isfinite(lon):
            p.update(lat=round(lat, 6), lon=round(lon, 6))
        if cat in PHL_RESIDENTIAL:
            p.update(type=CONDO if cat == "SINGLE FAMILY" and condo else PHL_RESIDENTIAL[cat], rec=phl_record(row))
        out.append(p)
    return out


# ---- the second try: same house number and street name, in the listing's ZIP, whatever the direction or suffix -----
#
# Publishers print some addresses differently from the assessor: a direction the city does not use ("4815 E Howell
# St" is 4815 HOWELL ST) or one they leave out ("5219 Roosevelt Blvd" is 5219 E ROOSEVELT BLVD), another suffix
# ("5502 Belmar Ter" is 5502 BELMAR ST), a range ("5116-18 Wakefield St", "1001 13 Chestnut St" is 1001-13 CHESTNUT
# ST). For an address the exact query does not find in the listing's ZIP, two more queries ask for the parcels in that
# ZIP with the same house number (or a range starting with it), and for the ZIP's streets of the same name with their
# ranges of house numbers. phl_pick_near keeps a location only when nothing else in the ZIP could be the home (see
# there). A wrong match prices the wrong home, so anything less certain is no match.

PHL_DIRS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
PHL_SUFFIXES = {"ST", "AVE", "RD", "LN", "DR", "PL", "BLVD", "SQ", "TER", "WAY", "CT", "CIR", "PIKE", "WALK", "PKWY",
                "PLZ", "MEWS", "CRESCENT", "CRES", "ALY", "MALL", "HTS", "PATH", "ROW", "PIER", "HWY", "EXPY", "TPKE",
                "LOOP", "PARK", "TRL", "OVAL", "CLOSE"}
PHL_NEAR_NUMBER = re.compile(r"[0-9]{1,6}[A-Z]?")
PHL_NEAR_CORE = re.compile(r"[0-9A-Z]{1,30}(?: [0-9A-Z]{1,30}){0,5}")
PHL_ZIP = re.compile(r"[0-9]{5}")
PHL_NEAR_SQL = " ".join(("""
select parcel_number p, location loc, unit, zip_code zip, category_code_description cat,
       ST_Y(the_geom) lat, ST_X(the_geom) lng, """ + PHL_FIELDS + """
from opa_properties_public
where {conditions}
""").split())
# every street of a name in a ZIP, and the ranges of house numbers on it ("207-09"; NULL for a single number)
PHL_STREETS_SQL = ("select distinct zip_code zip, regexp_replace(location, '^[^ ]+ ', '') street, "
                   "case when location ~ '^[0-9]+-[0-9]+ ' then split_part(location, ' ', 1) end span "
                   "from opa_properties_public where {conditions}")
PHL_NEAR_CHUNK = 40            # addresses per query: ~3.5 kB of URL


def phl_street_core(street):
    """The street name without its direction and suffix: "S 21ST ST" -> "21ST", "E ROOSEVELT BLVD" -> "ROOSEVELT",
    "SOUTH ST" -> "SOUTH". A one-word name keeps its word ("ST" stays "ST")."""
    words = street.split()
    if len(words) > 1 and words[0] in PHL_DIRS:
        words = words[1:]
    if len(words) > 1 and words[-1] in PHL_SUFFIXES:
        words = words[:-1]
    return " ".join(words)


def phl_near_ask(key, address):
    """What the second try asks for a listing_analysis.normalize_address key: {"number", "end" (a range's second
    number, or ""), "street" (as phl_location prints it, without the number), "core"}; None when any part falls
    outside the allowed characters. The range's second number comes from the listing's text ("5116-18 Wakefield St";
    normalize_address keeps the first) or from a bare number before the street's name ("1001 13 Chestnut St")."""
    loc = phl_location(key)
    if not loc:
        return None
    number, _, street = loc.partition(" ")
    m = re.match(r"\s*0*" + re.escape(number) + r"-(\d{1,4})\b", str(address or "").upper())
    end = m.group(1) if m else ""
    words = street.split()
    bare = re.fullmatch(r"(\d{1,2})(?:ST|ND|RD|TH)", words[0]) if len(words) > 2 else None
    if bare and words[1] not in PHL_DIRS | PHL_SUFFIXES and str(address or "").upper().split()[1:2] == [bare.group(1)]:
        end, street = end or bare.group(1), " ".join(words[1:])     # "1001 13 CHESTNUT ST": a range, 1001-13
    core = phl_street_core(street)
    if not (PHL_NEAR_NUMBER.fullmatch(number) and PHL_NEAR_CORE.fullmatch(core) and PHL_LOCATION_OK.fullmatch(f"1 {street}")
            and (not end or end.isdigit()) and core not in PHL_DIRS | PHL_SUFFIXES):
        return None
    return {"number": number, "end": end, "street": street, "core": core}


def _near_check(asks):
    """(number, core, zip) or (core, zip) tuples, each part checked against its pattern; ValueError otherwise."""
    for ask in asks:
        *number, core, zip_code = ask
        if (any(not isinstance(n, str) or not PHL_NEAR_NUMBER.fullmatch(n) for n in number)
                or not isinstance(core, str) or not PHL_NEAR_CORE.fullmatch(core)
                or not isinstance(zip_code, str) or not PHL_ZIP.fullmatch(zip_code)):
            raise ValueError("refusing an address outside the allowed characters")


def phl_records_near(client, asks):
    """Parcels in a ZIP whose location starts with a house number (or a range starting with it), for
    [(number, core, zip)] (the core is only checked: phl_pick_near chooses the street), one Carto query. Same output as
    phl_records_by_location. Every part is checked against its pattern first (ValueError), so nothing else reaches the
    query, and none of them can hold a quote or a LIKE wildcard."""
    asks = list(asks)
    if not asks:
        return []
    _near_check(asks)
    conditions = " or ".join(sorted({f"(zip_code = '{z}' and (location like '{n} %' or location like '{n}-%'))"
                                     for n, c, z in asks}))
    return _phl_parcels(client.get_json(PHL_API, {"q": PHL_NEAR_SQL.format(conditions=conditions)}).get("rows"))


def phl_streets_near(client, asks):
    """Every street (without house number) in a ZIP whose name contains a given name, with the ranges of house numbers
    on it, for [(core, zip)], one query: {zip: {street: {"207-09", ...}}}. A ZIP with no such street is absent. Checked
    like phl_records_near; an unreadable row raises FetchError (never read as "no such street")."""
    asks = list(asks)
    if not asks:
        return {}
    _near_check(asks)
    conditions = " or ".join(sorted({f"(zip_code = '{z}' and location like '%{c}%')" for c, z in asks}))
    rows = client.get_json(PHL_API, {"q": PHL_STREETS_SQL.format(conditions=conditions)}).get("rows")
    if not isinstance(rows, list):
        raise FetchError("opa_properties_public: unexpected response")
    out = {}
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("street"), str) or not row["street"].strip()
                or not isinstance(row.get("zip"), str) or not PHL_ZIP.fullmatch(row["zip"].strip()[:5])
                or not (row.get("span") is None or isinstance(row["span"], str))):
            raise FetchError("opa_properties_public: unreadable street row")
        spans = out.setdefault(row["zip"].strip()[:5], {}).setdefault(" ".join(row["street"].upper().split()), set())
        if row.get("span"):
            spans.add(row["span"].strip())
    return out


def one_letter_off(a, b):
    """True when two street names of letters (and spaces) differ by exactly one letter added or dropped, past the first
    letter, in names of 5+ letters with no one-letter word: "VICE ADMIRAL" / "VICE ADMIRALS", "BONAFFON" /
    "BONNAFFON". Never a changed letter (CLIFTON and CLINTON, HARMER and HARPER are real street pairs), never digits
    (21ST and 31ST are different streets), never a trailing direction (CENTENNIAL SQ E / N)."""
    if (a == b or a[:1] != b[:1] or min(len(a), len(b)) < 5 or not re.fullmatch(r"[A-Z ]+", a + b)
            or any(len(w) == 1 for w in a.split() + b.split())):
        return False
    short, long_ = sorted((a, b), key=len)
    if len(long_) - len(short) != 1:
        return False
    i = next((k for k, (x, y) in enumerate(zip(short, long_)) if x != y), len(short))
    return i > 0 and short[i:] == long_[i + 1:]


def _span(number):
    """(first, last) house numbers of a range "207-09" -> (207, 209); None for anything else."""
    m = re.fullmatch(r"(\d+)-(\d+)", number)
    if not m:
        return None
    a, b = m.groups()
    last = int(a[:max(len(a) - len(b), 0)] + b)
    return (int(a), last) if last > int(a) else None


def _covers(number, n):
    """True when the range `number` holds house number n on its side of the street (first < n <= last, same parity)."""
    s = _span(number)
    return bool(s) and s[0] < n <= s[1] and (n - s[0]) % 2 == 0


def phl_pick_near(ask, zip_code, parcels, streets):
    """What the second try found for one listing in its ZIP: {"parcels": the home's parcels or [], "rival": True when
    anything in the ZIP could be the home (or the street list is unknown), "street": True when the listing's street,
    as printed, exists in the ZIP, "similar": True when anything in the ZIP at that number (or a range holding it)
    stands on a street of the listing's name or one letter off it, even one the pick may not use}.

    Candidates: locations in the ZIP on a street whose name without direction and suffix is the listing's (or, only
    when no street of the listing's name exists in the ZIP, one letter off it: one_letter_off) at the listing's house
    number, a range starting with it, or a range holding it (207-09 holds 209; from `streets`). The home is taken
    only when exactly ONE candidate location exists and it is the listing's number (or the listing's own range; a
    range starting with the listing's number is marked "span", never priced), and, when it is printed differently from
    the listing's street: the listing's street does not exist in the ZIP, and the ZIP has only one street of that name
    (else N 22nd vs S 22nd, St vs Ave: which one?). `streets` is phl_streets_near's answer for the ZIP (None when
    unknown: nothing is taken)."""
    out = {"parcels": [], "rival": True, "street": False, "similar": True}
    if streets is None:
        return out
    number, end, core = ask["number"], ask["end"], ask["core"]
    out["street"] = ask["street"] in streets
    named = {s for s in streets if phl_street_core(s) == core}
    near_named = set() if named else {s for s in streets if one_letter_off(phl_street_core(s), core)}
    ok_street = named or near_named
    at = [p for p in parcels if isinstance(p, dict) and p.get("location") and (p.get("zip") or "")[:5] == zip_code
          and p["location"].partition(" ")[2] in ok_street
          and re.fullmatch(re.escape(number) + r"(?:-\d+)?", p["location"].partition(" ")[0])]
    rivals = {p["location"] for p in at}
    if number.isdigit():
        rivals |= {f"{r} {s}" for s in ok_street for r in streets[s] if _covers(r, int(number))}
    out["rival"] = bool(rivals)
    similar = {s for s in streets if phl_street_core(s) == core or one_letter_off(phl_street_core(s), core)}
    out["similar"] = bool(rivals) or any(
        (p.get("zip") or "")[:5] == zip_code and p["location"].partition(" ")[2] in similar
        and re.fullmatch(re.escape(number) + r"(?:-\d+)?", p["location"].partition(" ")[0])
        for p in parcels if isinstance(p, dict) and p.get("location")) or (number.isdigit() and any(
            _covers(r, int(number)) for s in similar for r in streets[s]))
    home = f"{number}-{end}" if end else number
    own = {loc for loc in rivals
           if loc.partition(" ")[0] == home or (not end and re.fullmatch(re.escape(number) + r"-\d+", loc.partition(" ")[0]))}
    if len(rivals) != 1 or len(own) != 1:
        return out
    loc = own.pop()
    street = loc.partition(" ")[2]
    if street != ask["street"] and (out["street"] or len({s for s in streets if phl_street_core(s) == phl_street_core(street)}) > 1):
        return out
    span = loc.partition(" ")[0] != home
    out["parcels"] = [{**p, "span": True} if span else p for p in at if p["location"] == loc]
    return out


def phl_near_lookup(client, items):
    """The second try for [(phl_near_ask answer, ZIP)]: one phl_pick_near answer per item, from two queries (the
    parcels at the house numbers, the streets of those names with their ranges). The street list must name every
    street a found parcel of a matching name stands on; when it does not, it cannot be trusted to say what else is in
    the ZIP, and FetchError is raised (nothing is cached; the next build asks again)."""
    items = list(items)
    if not items:
        return []
    found = phl_records_near(client, sorted({(a["number"], a["core"], z) for a, z in items}))
    cores = {}
    for a, z in items:
        cores.setdefault(z, set()).add(a["core"])
    named = set()            # (street, its name, ZIP) of every found parcel on a street of a listing's name, or one letter off
    for p in found:
        street = p["location"].partition(" ")[2]
        core = phl_street_core(street)
        if (p["zip"] in cores and PHL_NEAR_CORE.fullmatch(core)
                and any(core == c or one_letter_off(core, c) for c in cores[p["zip"]])):
            named.add((street, core, p["zip"]))
    streets = phl_streets_near(client, sorted({(c, z) for z, cs in cores.items() for c in cs}
                                              | {(c, z) for _, c, z in named}))
    if any(street not in streets.get(z, {}) for street, _, z in named):
        raise FetchError("opa_properties_public: street list incomplete")
    return [phl_pick_near(a, z, found, streets.get(z)) for a, z in items]


def harvest_philadelphia(ctx, report, city="philadelphia"):
    name = lookup_name(city)
    held = ctx.store.read_lookup(name)
    pulled = ctx.state.get("characteristics_pulled")
    fresh = pulled and (ctx.today - dt.date.fromisoformat(pulled)).days < REFRESH_DAYS
    if held and fresh and not ctx.full:
        report["skipped"] = f"pulled {pulled}; refreshed at most weekly"
        return
    wanted = {r["parcel"] for r in ctx.store.iter_rows(city) if r["parcel"]}
    out, last = {}, 0
    while True:
        sql = " ".join(PHL_SQL.format(last=last, page=PHL_PAGE).split())
        rows = ctx.client.get_json(PHL_API, {"q": sql}).get("rows")
        if rows is None:
            raise FetchError("opa_properties_public: unexpected response")
        for row in rows:
            report["fetched"] += 1
            if row.get("p") not in wanted:
                report["rejected"]["parcel has no stored sale"] = report["rejected"].get("parcel has no stored sale", 0) + 1
                continue
            out[row["p"]] = phl_record(row)
            report["kept"] += 1
        if len(rows) < PHL_PAGE:
            break
        last = sql_int(rows[-1]["cid"])
    if not out:
        raise FetchError("no characteristics matched the stored sales")
    report["new"] = sum(1 for k in out if k not in held)
    report["updated"] = sum(1 for k, v in out.items() if k in held and any(held[k].get(c, "") != v[c] for c in PHL_COLUMNS))
    report["unchanged"] = len(out) - report["new"] - report["updated"]
    ctx.store.write_lookup(name, out, PHL_COLUMNS)
    ctx.state["characteristics_pulled"] = ctx.today.isoformat()


HISTORY_SQL = """
select parcel_number p, string_agg(year || ':' || round(market_value), ';' order by year) v
from assessments where year >= '{first}' and parcel_number > '{last}'
group by 1 order by 1 limit {page}
"""
HISTORY_FIRST = "2018"


def history_name(city):
    return f"{city}_assessment_history"


def harvest_assessment_history(ctx, report, city="philadelphia"):
    """Each sold parcel's certified market value per tax year (the `assessments` table), so a sale can be compared
    with the value certified BEFORE it rather than today's. Re-pulled only when a new tax year appears or the stored
    sales name parcels the lookup does not hold."""
    name = history_name(city)
    held = ctx.store.read_lookup(name)
    latest = str(ctx.client.get_json(PHL_API, {"q": "select max(year) y from assessments"})["rows"][0]["y"])
    wanted = {r["parcel"] for r in ctx.store.iter_rows(city) if r["parcel"]}
    missing = len(wanted - set(held))
    if held and latest == ctx.state.get("assessment_year") and missing < 0.01 * len(wanted) and not ctx.full:
        report["skipped"] = f"tax year {latest} already held ({missing:,} newer parcels wait for the next tax year)"
        return
    out, last = {}, "0"
    while True:
        sql = " ".join(HISTORY_SQL.format(first=HISTORY_FIRST, last=last, page=PHL_PAGE).split())
        rows = ctx.client.get_json(PHL_API, {"q": sql}).get("rows")
        if rows is None:
            raise FetchError("assessments: unexpected response")
        for row in rows:
            report["fetched"] += 1
            if row["p"] not in wanted:
                report["rejected"]["parcel has no stored sale"] = report["rejected"].get("parcel has no stored sale", 0) + 1
                continue
            out[row["p"]] = {"mv": row.get("v") or ""}
            report["kept"] += 1
        if len(rows) < PHL_PAGE:
            break
        last = str(rows[-1]["p"]).replace("'", "''")   # inside quotes in HISTORY_SQL
    if not out:
        raise FetchError("no assessment history matched the stored sales")
    report["new"] = sum(1 for k in out if k not in held)
    report["updated"] = sum(1 for k, v in out.items() if k in held and held[k].get("mv") != v["mv"])
    report["unchanged"] = len(out) - report["new"] - report["updated"]
    ctx.store.write_lookup(name, out, ["mv"])
    ctx.state["assessment_year"] = latest


def harvest_condos(ctx, report, city="philadelphia"):
    """Condo units, their certified values and the condo deeds, stored apart from the house sales (engine/condos.py)."""
    from .condos import harvest
    return harvest(ctx, report, city)


def value_for_year(history_row, year):
    """The certified market value for one tax year from a history row ("2024:150000;2025:180000"), or None."""
    for part in (history_row or {}).get("mv", "").split(";"):
        y, _, v = part.partition(":")
        if y == str(year):
            v = to_int(v)
            return v if v and v >= 10000 else None
    return None


# ---- features: one sale + its lookup row -> the model's inputs ------------------------------------------------------

def _band(value, edges, labels):
    for edge, label in zip(edges, labels):
        if value < edge:
            return label
    return labels[-1]


# OPA condition codes. The official dictionary (metadata.phila.gov) could not be read; labels follow OPA's guidance as
# quoted by NBC10 and phillypropertytax.com (1 new construction, 2 rehabbed/updated, 3 above average, 4 average,
# 5 below average, 6 vacant/substantial damage, 7 sealed/structurally compromised).
CONDITION = {"1": "New construction", "2": "Rehabbed", "3": "Above average", "4": "Average",
             "5": "Below average", "6": "Vacant or damaged", "7": "Sealed or compromised"}
BASEMENT = {"A": "Full, finished", "B": "Full, other", "C": "Full, other", "D": "Full, other",
            "E": "Partial", "F": "Partial", "G": "Partial", "H": "Partial"}
VIEW = {"I": "Typical", "A": "City skyline", "B": "Water", "C": "Park", "D": "Commercial", "E": "Industrial",
        "H": "Landmark"}
GRADE = {"A+": "A", "A": "A", "A-": "A", "B+": "B", "B": "B", "B-": "B", "C+": "C+", "C": "C", "C-": "C-",
         "D+": "D or E", "D": "D or E", "D-": "D or E", "E+": "D or E", "E": "D or E", "E-": "D or E"}

# Driver groups, in display order. kind "log": log of a positive number (effect shown per +10%); "cat": levels against
# a reference level; "headline" names the one contrast shown for the driver in the ranked chart.
PHL_SPEC = [
    {"name": "Floor area", "kind": "log", "unit": "+10% floor area"},
    {"name": "Lot size", "kind": "log", "unit": "+10% lot area"},
    {"name": "Interior condition", "kind": "cat", "ref": "Average", "headline": "Below average",
     "order": ["New construction", "Rehabbed", "Above average", "Average", "Below average", "Vacant or damaged",
               "Sealed or compromised"]},
    {"name": "Exterior condition", "kind": "cat", "ref": "Average", "headline": "Below average",
     "order": ["Rehabbed", "Above average", "Average", "Below average", "Vacant or damaged",
               "Sealed or compromised"]},
    {"name": "Quality grade", "kind": "cat", "ref": "C", "headline": "B", "order": ["A", "B", "C+", "C", "C-", "D or E"]},
    {"name": "Age at sale", "kind": "cat", "ref": "75-99 yrs", "headline": "Under 5 yrs",
     "order": ["Under 5 yrs", "5-19 yrs", "20-49 yrs", "50-74 yrs", "75-99 yrs", "100-124 yrs", "125+ yrs"]},
    {"name": "Building form", "kind": "cat", "ref": "Row", "headline": "Detached",
     "order": ["Row", "Twin", "Detached", "Apartments", "Other"]},
    {"name": "Home type", "kind": "cat", "ref": "Single family", "headline": "Multi-family",
     "order": ["Single family", "Multi-family"]},
    {"name": "Bedrooms", "kind": "cat", "ref": "3", "headline": "4", "order": ["1", "2", "3", "4", "5+"],
     "note": "at the same floor area"},
    {"name": "Bathrooms", "kind": "cat", "ref": "1", "headline": "2", "order": ["1", "2", "3+"]},
    {"name": "Stories", "kind": "cat", "ref": "2", "headline": "3+", "order": ["1", "2", "3+"]},
    {"name": "Garage", "kind": "cat", "ref": "None", "headline": "1", "order": ["None", "1", "2+"]},
    {"name": "Central air", "kind": "cat", "ref": "No", "headline": "Yes", "order": ["No", "Yes"]},
    {"name": "Basement", "kind": "cat", "ref": "Full, other", "headline": "Full, finished",
     "order": ["Full, finished", "Full, other", "Partial"]},
    {"name": "Fireplace", "kind": "cat", "ref": "No", "headline": "Yes", "order": ["No", "Yes"]},
    {"name": "View", "kind": "cat", "ref": "Typical", "headline": "City skyline",
     "order": ["Typical", "City skyline", "Water", "Park", "Landmark", "Commercial", "Industrial"]},
]


def philadelphia_features(sale, ch):
    """Model inputs for one Philadelphia sale. None means not recorded (the model gives it its own level)."""
    sqft = to_int(ch.get("sqft")) or sale.get("sqft")
    lot = to_int(ch.get("lot"))
    yb = to_int(ch.get("yb")) or sale.get("yb")
    year = int(sale["date"][:4])
    age = year - yb if yb and 1700 <= yb <= year + 1 else None
    beds = to_int(ch.get("beds")) or sale.get("beds")
    baths = to_int(ch.get("baths"))
    stories = to_int(ch.get("stories"))
    garage = to_int(ch.get("garage"))
    fp = to_int(ch.get("fp"))
    return {
        "Floor area": math.log(sqft) if sqft and 200 <= sqft <= 20000 else None,
        "Lot size": math.log(lot) if lot and 200 <= lot <= 500000 else None,
        "Interior condition": CONDITION.get(ch.get("ic", "")),
        # exterior "new construction" is almost always the same homes as interior "new construction"; keeping both
        # would split one effect between two near-identical columns, so the exterior code joins "rehabbed"
        "Exterior condition": CONDITION.get("2" if ch.get("ec") == "1" else ch.get("ec", "")),
        "Quality grade": GRADE.get(ch.get("grade", "")),
        "Age at sale": _band(max(age, 0), [5, 20, 50, 75, 100, 125],
                             ["Under 5 yrs", "5-19 yrs", "20-49 yrs", "50-74 yrs", "75-99 yrs", "100-124 yrs", "125+ yrs"])
        if age is not None else None,
        "Building form": ch.get("form") or None,
        "Home type": "Multi-family" if sale["type"] == MULTI else "Single family",
        "Bedrooms": (str(beds) if beds < 5 else "5+") if beds and 0 < beds <= 20 else None,
        "Bathrooms": (str(baths) if baths < 3 else "3+") if baths and 0 < baths <= 20 else None,
        "Stories": (str(stories) if stories < 3 else "3+") if stories and 0 < stories <= 10 else None,
        "Garage": ("None" if garage == 0 else "1" if garage == 1 else "2+") if garage is not None and garage <= 10 else None,
        "Central air": {"Y": "Yes", "N": "No"}.get(ch.get("air", "")),
        "Basement": BASEMENT.get(ch.get("bsmt", "")),
        "Fireplace": ("Yes" if fp > 0 else "No") if fp is not None else None,
        "View": VIEW.get(ch.get("vw", "")),
    }


def philadelphia_value(ch):
    """The assessor's current market value, the second baseline."""
    mv = to_int(ch.get("mv"))
    return mv if mv and mv >= 10000 else None


# ---- Norfolk: the Real Estate Assessor's table (engine/sources/norfolk.py writes the lookup with the sales) ---------
NFK_CONDITION = {"EX": "Very good or better", "VG": "Very good or better", "G": "Good", "AV": "Average",
                 "F": "Fair or poor", "P": "Fair or poor", "VP": "Fair or poor"}
NFK_GRADE = {"Exc": "Very good or better", "VGd": "Very good or better", "Good": "Good", "Avg": "Average",
             "Fair": "Fair or low", "Low": "Fair or low"}
NFK_SPEC = [
    {"name": "Floor area", "kind": "log", "unit": "+10% floor area"},
    {"name": "Condition", "kind": "cat", "ref": "Average", "headline": "Good",
     "order": ["Very good or better", "Good", "Average", "Fair or poor"]},
    {"name": "Quality grade", "kind": "cat", "ref": "Average", "headline": "Good",
     "order": ["Very good or better", "Good", "Average", "Fair or low"]},
    {"name": "Age at sale", "kind": "cat", "ref": "50-74 yrs", "headline": "Under 5 yrs",
     "order": ["Under 5 yrs", "5-19 yrs", "20-49 yrs", "50-74 yrs", "75-99 yrs", "100-124 yrs", "125+ yrs"]},
    {"name": "Building form", "kind": "cat", "ref": "Older 1 story", "headline": "Newer 2 story",
     "order": ["Older 1 story", "Older 2 story", "Newer 1 story", "Newer 1.5 story", "Newer 2 story", "Townhouse",
               "Split level", "Other"]},
    {"name": "Home type", "kind": "cat", "ref": "Single family", "headline": "Condo",
     "order": ["Single family", "Condo", "Multi-family"]},
    {"name": "Bedrooms", "kind": "cat", "ref": "3", "headline": "4", "order": ["1", "2", "3", "4", "5+"],
     "note": "at the same floor area"},
    {"name": "Bathrooms", "kind": "cat", "ref": "1", "headline": "2", "order": ["1", "2", "3+"]},
    {"name": "Half bath", "kind": "cat", "ref": "No", "headline": "Yes", "order": ["No", "Yes"]},
    {"name": "Stories", "kind": "cat", "ref": "1", "headline": "2", "order": ["1", "1.5", "2", "2.5+"]},
]
NFK_FORM = {"11": "Older 1 story", "21": "Older 2 story", "31": "Older 2 story", "41": "Newer 1 story",
            "51": "Newer 1.5 story", "61": "Newer 2 story", "80": "Townhouse", "72": "Split level", "74": "Other"}


def _nfk_stories(text):
    n = to_float_(str(text or "").replace("+", " ").split(" ")[0])
    if not n or n <= 0:
        return None
    return "1" if n < 1.5 else "1.5" if n < 2 else "2" if n < 2.5 else "2.5+"


def to_float_(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def norfolk_features(sale, ch):
    """Model inputs for one Norfolk sale from the parcel's CURRENT assessor record (as Philadelphia's)."""
    sqft = to_int(ch.get("sqft")) or sale.get("sqft")
    yb = to_int(ch.get("yb")) or sale.get("yb")
    year = int(sale["date"][:4])
    age = year - yb if yb and 1700 <= yb <= year + 1 else None
    beds, baths, half = to_int(ch.get("beds")), to_int(ch.get("fbaths")), to_int(ch.get("hbaths"))
    grade = (ch.get("grade") or "").rstrip("+-").strip()
    return {
        "Floor area": math.log(sqft) if sqft and 200 <= sqft <= 20000 else None,
        "Condition": NFK_CONDITION.get((ch.get("cond") or "").strip()),
        "Quality grade": NFK_GRADE.get(grade),
        "Age at sale": _band(max(age, 0), [5, 20, 50, 75, 100, 125],
                             ["Under 5 yrs", "5-19 yrs", "20-49 yrs", "50-74 yrs", "75-99 yrs", "100-124 yrs", "125+ yrs"])
        if age is not None else None,
        # the house form describes single-family homes only: a condo or a multi-family building takes the reference
        # form, so its difference shows once, in Home type (left blank it became a "not recorded" form level that
        # carried the condo effect)
        "Building form": NFK_FORM.get((ch.get("house") or "")[:2], None) if sale["type"] == SINGLE else "Older 1 story",
        "Home type": {MULTI: "Multi-family", CONDO: "Condo"}.get(sale["type"], "Single family"),
        "Bedrooms": (str(beds) if beds < 5 else "5+") if beds and 0 < beds <= 20 else None,
        "Bathrooms": (str(baths) if baths < 3 else "3+") if baths and 0 < baths <= 20 else None,
        "Half bath": ("Yes" if half > 0 else "No") if half is not None else "No",
        "Stories": _nfk_stories(ch.get("stories")),
    }


def norfolk_value(ch):
    """The assessor's current assessment (fiscal 2027, effective 1 July 2026), the second baseline."""
    v = to_int(ch.get("total"))
    return v if v and v >= 10000 else None


# city -> how to harvest its characteristics and turn them into model inputs. NYC and Chicago join by adding an entry.
CITIES = {
    "philadelphia": {
        "source": "Property characteristics", "dataset": "City of Philadelphia, OPA property records (opa_properties_public)",
        "harvest": harvest_philadelphia, "features": philadelphia_features, "spec": PHL_SPEC,
        # current listings whose home has not sold within the stored sales: its record, looked up by street address
        # (and its position, for a listing whose publisher gave none)
        "by_address": {"location": phl_location, "fetch": phl_records_by_location, "chunk": PHL_LOCATION_CHUNK,
                       # the second try, for an address the exact query does not find in the listing's ZIP
                       "near_ask": phl_near_ask, "near": phl_near_lookup, "near_chunk": PHL_NEAR_CHUNK},
        "bounds": PHL_BOUNDS,     # a position from the city's records outside this box is not used for a pin
        "jobs": [("Property characteristics", "City of Philadelphia, OPA property records (opa_properties_public)",
                  harvest_philadelphia),
                 ("Assessment history", "City of Philadelphia, OPA certified values by tax year (assessments)",
                  harvest_assessment_history),
                 # condo estimates for the listing cards: kept apart from the house sales and the house model
                 ("Condo units, values, and sales", "City of Philadelphia, OPA condo units and certified values "
                  "(opa_properties_public, assessments) and recorded deeds (rtt_summary)", harvest_condos)],
        "history": history_name("philadelphia"), "value_for_year": value_for_year,
        "value": philadelphia_value, "value_name": "Assessor's market value",
        "caveat": "Characteristics are the city's current property record, not the record at the time of each sale.",
    },
    # Norfolk: the lookup is written by the sales harvest (engine/sources/norfolk.py reads the assessor's table once for
    # its transfer slots and these characteristics), so no job of its own. No address lookup for listings: a listed
    # home is priced only through a recorded sale of the same address.
    "norfolk": {
        "source": "Property characteristics", "dataset": "City of Norfolk, Real Estate Assessor property table",
        "harvest": None, "features": norfolk_features, "spec": NFK_SPEC, "jobs": [],
        "value": norfolk_value, "value_name": "Assessor's value",
        "caveat": "Characteristics are the city's current property record, not the record at the time of each sale.",
    },
}
