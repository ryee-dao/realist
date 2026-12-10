"""The latest recorded sale of a listed home, however old, for the listing card's "Last sold" line only.

    python3 -m engine.last_sales --city philadelphia --store store --listings web/public/data
    python3 -m engine.last_sales --store store --listings harvested-listings      every city that has one

The store's sales (store/<city>/) start in 2019 (engine/__main__.py BACKFILL_START) and are what the analytics, the
price model and every published figure are built from. This module does not touch them. It answers one question per
listed address, "what is the latest arm's-length recorded sale of this exact home?", from the same government sources
the harvest reads, as far back as each source goes, and keeps the answers in <store>/_lookups/<city>_last_sales.json.
listing_cards reads that file only for a card's lastSale, and only when the store has no sale of the address.

How far back each source reaches (checked against the live tables, December 2026):
  Philadelphia  the Department of Records deed file (rtt_summary) is complete from 2000 (about 8,000 deeds in 1999,
                40,000 a year after); before that, the Office of Property Assessment's record of each parcel
                (opa_properties_public) keeps the parcel's latest sale, decades back, with its deed book and page.
  New York      ACRIS deeds with a price from 2003 (about 6,000 in 2002, 43,000 in 2003), for houses and condo units;
                co-op apartments are sold as shares, not by deed, so for them only the Department of Finance sales
                files reach back, to 2016.
  Chicago       the Cook County Assessor's parcel sales, from 2000 (a few hundred earlier records, not a full year).

The match is the strict one the cards already use (listing_cards.StoreSales): the same house number, street, ZIP code
and unit, the unit given on both sides or on neither. A listing with no unit at an address whose records have units
(a condo or co-op building) gets nothing: a building's sale is never any one apartment's. An address that names more
than one home (two parcels, two units with the same name) gets nothing.

A sale counts only when it passes the rules the harvest applies to the same source (engine/sources/*.py):
  * every city: a price of at least schema.MIN_PRICE ($10,000; below it a deed is a nominal transfer) and at most
    schema.MAX_PRICE; a date from OLDEST on, not in the future, and not 1 January before 2000 (the placeholder old
    records use for an unknown day, 1999-01-01 in Cook County's file; Cook County dates older sales to the month, so
    from 2000 a first of January is January); a residential home;
  * Philadelphia: a plain DEED (no sheriff's, miscellaneous or other deed types), covering one property. A parcel's
    latest sale from its property record is used only before 2000, where the deed file cannot be asked, and only when
    no other parcel shares the same deed (book and page, date and price). When that record shows a later sale with a
    real price that the deed file does not confirm, the home gets nothing: an older sale would not be its last;
  * New York: a DEED (not a timeshare, life-estate or other deed) covering one whole lot, of a house or residential
    condo unit; for co-ops, the Department of Finance's own sale rows, matched on the apartment;
  * Chicago: the assessor's flags: not a sale of several parcels, not a non-market deed type (quit claim etc.), not a
    repeat of a sale within a year.
A later transfer with a real price that fails those rules (a sheriff's deed, a deed of several properties, a quit
claim with a price) means the home changed hands since its last qualifying sale: it then gets nothing, not the older
sale. A later nominal transfer ($1 to a relative or a trust) does not count as a change of hands.
Unlike the stored sales, Philadelphia condo units are included: the harvest leaves them out of its trend figures
because condo deeds rarely carry a parcel number (a counting problem); a deed matched to the exact unit is a real sale.

Answers are cached for REFRESH_DAYS (found or not); a lookup that fails is logged once, not cached, and asked again
next run. Each run asks only for addresses not answered yet: a handful of queries per city. Only public sale records
are requested: never owner, buyer or seller names.
"""
import argparse
import json
import math
import os
import re
import sys
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import runlog
from .http import FetchError, sql_text
from .listing_analysis import normalize_address
from .schema import CONDO, COOP, MAX_PRICE, MIN_PRICE, MULTI, SINGLE, to_int

CITIES = ("philadelphia", "nyc", "chicago")
CACHE_VERSION = 4           # 2: later transfers block an older sale; 1 January from 2000 is a month. 3: the
                            # transfer itself and the sale before it are kept. 4: partial and non-home transfers named
REFRESH_DAYS = 60           # an answer (found or not) is asked again after this many days; new sales reach the cards
                            # sooner through the store, which the cards prefer
OLDEST = "1950-01-01"       # earlier dates in these files are placeholders or typing errors (years 182, 1004...)
NEAR_KM = 0.1               # with the publisher's coordinates, a matched parcel further away than this is not the home
RTT_FROM = "2000-01-01"     # Philadelphia's deed file is complete from here (see above)
CHUNK = 25                  # addresses per address query


# ---------------------------------------------------------------------------------------------------------- shared

def address_key(row, city):
    """(house number, street, unit, ZIP) for a listing row, or None without a numbered street address and a ZIP."""
    key = normalize_address(row.get("address"), city)
    if not key or not key[0][:1].isdigit() or not key[1]:
        return None
    zip_code = str(row.get("zip") or "")[:5] or key[3] or ""
    if not re.fullmatch(r"[0-9]{5}", zip_code):
        return None
    return key[0], key[1], key[2], zip_code


def key_text(key):
    return "|".join(key)


def unit_of(text):
    """A unit as normalize_address writes it: capitals and digits only, no leading zeros ("#0601-E" -> "601E")."""
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper()).lstrip("0")


def day(value):
    return str(value or "")[:10]


def real(date, price, today):
    """A real price on a real date: at least MIN_PRICE (below it a deed is a nominal transfer), at most MAX_PRICE, a
    date from OLDEST on and not in the future."""
    price = to_int(price)
    if price is None or not (MIN_PRICE <= price <= MAX_PRICE):
        return False
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        return False
    latest = (Date.fromisoformat(today) + timedelta(days=31)).isoformat()
    return OLDEST <= date <= latest


def qualifies(date, price, today):
    """A sale the card may show: real (above), and not dated 1 January before 2000, the day old records give a sale
    whose day is unknown (Cook County's 1999-01-01). From 2000 a first-of-the-month date is a real month: Cook County
    dates its older sales to the month only, so 2006-01-01 is January 2006. Such a placeholder still counts as a later
    transfer (_blocked), so an older sale is never shown in its place."""
    return real(date, price, today) and not (date < "2000-01-01" and date[5:] == "01-01")


def _km(lat1, lon1, lat2, lon2):
    return math.hypot(lat1 - lat2, (lon1 - lon2) * math.cos(math.radians(lat1))) * 111.2


def _float(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _latest(candidates):
    """The latest sale; on one day, a single price, else none (two prices for one day cannot both be the last)."""
    if not candidates:
        return None
    top = max(c["date"] for c in candidates)
    same = {c["price"] for c in candidates if c["date"] == top}
    if len(same) > 1:
        return None
    return next(c for c in candidates if c["date"] == top)


TRANSFER_KINDS = ("sheriff", "multi", "quitclaim", "executor", "partial", "nonhome", "other", "undated")


def transfer(date, price, kind, ref):
    """A recorded transfer that is not an ordinary sale: {"date", "price" (only for a sheriff's sale with a real price
    and a sale of several properties, whose price is the whole deed's), "kind", "ref"}."""
    keep = kind in ("sheriff", "multi") and to_int(price) is not None and MIN_PRICE <= to_int(price) <= MAX_PRICE
    return {"date": date, "price": to_int(price) if keep else None, "kind": kind, "ref": ref}


def _blocked(best, later):
    """The latest transfer in `later` when it is later than the best sale, or there is no best sale; else None.
    `later` holds the records that are not ordinary sales but are transfers: a sheriff's deed (any price), or a record
    with a real price that fails a source's other rules (a deed of several properties, a quit claim with a price...).
    A nominal transfer ($1 to a relative or a trust) is in neither list: it is not a change of hands."""
    if not later:
        return None
    top = max(later, key=lambda t: t["date"])
    return top if not best or top["date"] > best["date"] else None


def _transfer_answer(best, t, why, **extra):
    """The answer for a home whose latest recorded transfer is not an ordinary sale: the transfer and, when there is
    one, the ordinary sale before it."""
    if t["kind"] == "undated":
        return answer(why="a later sale's day is not recorded", **extra)
    return answer(why=why, transfer=t, before=best, **extra)


def answer(sale=None, why=None, **extra):
    out = {"sale": sale, "why": why if sale is None else None}
    out.update({k: v for k, v in extra.items() if v not in (None, "")})
    return out


# ---------------------------------------------------------------------------------------------------- Philadelphia

PHL_API = "https://phl.carto.com/api/v2/sql"
PHL_PARCELS_SQL = " ".join("""
select parcel_number p, location loc, unit, zip_code zip, category_code_description cat, sale_date, sale_price,
       book_and_page bp, ST_Y(the_geom) lat, ST_X(the_geom) lng
from opa_properties_public where location in ({locations})
""".split())
# deeds only (no mortgages), and never the grantor or grantee fields
PHL_DEED_FIELDS = ("document_id, document_type, display_date, total_consideration, property_count, opa_account_num, "
                   "street_address, unit_num, zip_code")
PHL_DEEDS_BY_PARCEL = "select " + PHL_DEED_FIELDS + " from rtt_summary where document_type like '%DEED%' and opa_account_num in ({parcels})"
PHL_DEEDS_BY_ADDRESS = "select " + PHL_DEED_FIELDS + " from rtt_summary where document_type like '%DEED%' and ({likes})"
PHL_SHARED_SQL = ("select bp, d, sale_price, count(*) n from (select book_and_page bp, to_char(sale_date, 'YYYY-MM-DD') d, "
                  "sale_price from opa_properties_public where {conds}) t group by bp, d, sale_price")
PHL_RESIDENTIAL = {"SINGLE FAMILY", "MULTI FAMILY"}
PHL_PARCEL_OK = re.compile(r"[0-9]{6,10}")
PHL_BP_OK = re.compile(r"[0-9A-Z]{1,12}")


def _phl_location(key):
    from .characteristics import phl_location
    return phl_location(key)


def phl_parcel_for(key, parcels):
    """The one residential parcel at the listing's location, ZIP and unit, or (None, reason). `parcels`: the property
    rows at the location (PHL_PARCELS_SQL)."""
    here = [p for p in parcels if str(p.get("zip") or "")[:5] == key[3]]
    if not here:
        return None, "no property record at this address"
    own = [p for p in here if unit_of(p.get("unit")) == key[2]]
    if not key[2] and any(unit_of(p.get("unit")) for p in here):
        return None, "building with units; the listing gives none"
    if len(own) != 1:
        return None, "no property record for this unit" if not own else "several property records"
    p = own[0]
    if " ".join(str(p.get("cat") or "").upper().split()) not in PHL_RESIDENTIAL:
        return None, "property record is not a home"
    return p, None


def _phl_home(text, unit=""):
    """(house number, street, unit) of a deed's or a property record's address, or None."""
    key = normalize_address(" ".join(str(text or "").upper().split()), "philadelphia")
    if not key:
        return None
    return key[0], key[1], unit_of(unit) or key[2]


def phl_deeds_of(parcel, deeds):
    """(the deeds of one parcel, the deeds whose records disagree about it). A deed is the parcel's when it is linked to
    it by parcel number and names its address and unit, or names its address and unit (in its ZIP, when the deed gives
    one) and no parcel number. It disagrees when it is linked to the parcel but names another address, or names the
    parcel's address and unit but is linked to another parcel: which home it sold is unclear."""
    home = _phl_home(parcel["loc"], parcel.get("unit"))
    own, odd = [], []
    for d in deeds:
        same = _phl_home(d.get("street_address"), d.get("unit_num")) == home
        linked = str(d.get("opa_account_num") or "")
        zip_ok = str(d.get("zip_code") or "")[:5] in ("", str(parcel.get("zip") or "")[:5])
        if linked == str(parcel["p"]):
            (own if same else odd).append(d)
        elif not linked and same and zip_ok:
            own.append(d)
        elif linked and same and zip_ok:
            odd.append(d)
    return own, odd


def phl_day(value):
    """The local (Philadelphia) day of one of the city's timestamps: "2025-02-05T04:33:02Z" is 4 February."""
    text = str(value or "")
    try:
        from zoneinfo import ZoneInfo
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            return moment.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except (ValueError, ImportError, KeyError, OSError):
        pass
    return text[:10]


def _phl_sale(d, today):
    """A deed as a sale when it passes the harvest's rules for the deed file (sources/philadelphia.py), else None."""
    date, price = phl_day(d.get("display_date")), to_int(d.get("total_consideration"))
    if (str(d.get("document_type") or "").strip() == "DEED" and (to_int(d.get("property_count")) or 1) <= 1
            and qualifies(date, price, today)):
        return {"date": date, "price": price, "ref": f"deed {d.get('document_id')}"}
    return None


PHL_SHERIFF = {"DEED SHERIFF", "SHERIFF'S DEED"}


def _phl_transfer(d, today):
    """A deed that is not an ordinary sale as a transfer (see _blocked), or None: a sheriff's deed (any price), a plain
    deed of several properties with a real price (its price is the whole deed's), any other deed with a real price."""
    date, price = phl_day(d.get("display_date")), to_int(d.get("total_consideration"))
    kind = " ".join(str(d.get("document_type") or "").upper().split())
    ref = f"deed {d.get('document_id')}"
    if not real(date, MIN_PRICE, today):
        return None
    if kind in PHL_SHERIFF:
        return transfer(date, price, "sheriff", ref)
    if not real(date, price, today):
        return None
    if kind == "DEED" and (to_int(d.get("property_count")) or 1) > 1:
        return transfer(date, price, "multi", ref)
    return transfer(date, price, "undated" if date < "2000-01-01" and date[5:] == "01-01" else "other", ref)


def phl_decide(parcel, deeds, shared, today, odd=()):
    """The parcel's latest qualifying sale (see the module's notes), as an answer. `odd`: deeds whose records
    disagree about the parcel (phl_deeds_of); one that would be a later sale leaves the home without an answer."""
    known = {str(d.get("document_id")) for d in deeds}
    found = [s for s in (_phl_sale(d, today) for d in deeds) if s]
    later = [t for t in (_phl_transfer(d, today) for d in deeds if not _phl_sale(d, today)) if t]
    rec_date, rec_price, bp = phl_day(parcel.get("sale_date")), to_int(parcel.get("sale_price")), str(parcel.get("bp") or "")
    newer_unconfirmed = False
    if bp not in known:
        if rec_date < RTT_FROM:
            if qualifies(rec_date, rec_price, today) and (bp, rec_date, rec_price) not in shared:
                found.append({"date": rec_date, "price": rec_price, "ref": f"property record {bp}"})
            elif real(rec_date, rec_price, today):
                later.append(transfer(rec_date, None, "undated" if rec_date[5:] == "01-01" else "other",
                                      f"property record {bp}"))
        elif rec_price is not None and rec_price >= MIN_PRICE:
            newer_unconfirmed = True
    best = _latest(found)
    pos = {"lat": _float(parcel.get("lat")), "lon": _float(parcel.get("lng"))}
    if best and newer_unconfirmed and rec_date > best["date"]:
        return answer(why="a newer sale on the property record is not in the deed file", parcel=parcel["p"], **pos)
    if best and any(s and s["date"] >= best["date"] for s in (_phl_sale(d, today) for d in odd)):
        return answer(why="a newer deed's records disagree about this home", parcel=parcel["p"], **pos)
    t = _blocked(best, later)
    if t:
        return _transfer_answer(best, t, "the latest recorded transfer is not an ordinary sale", parcel=parcel["p"], **pos)
    if not best:
        return answer(why="no qualifying recorded sale", parcel=parcel["p"], **pos)
    return answer(best, parcel=parcel["p"], **pos)


def phl_fetch(client, keys, today, log=print):
    """{key: answer} for Philadelphia listing keys. Raises FetchError when a query fails."""
    out, by_loc = {}, {}
    for key in keys:
        loc = _phl_location(key)
        if loc:
            by_loc.setdefault(loc, []).append(key)
        else:
            out[key] = answer(why="address not usable for the property records")
    locs = sorted(by_loc)
    rows = []
    for i in range(0, len(locs), 100):
        quoted = ", ".join(sql_text(loc) for loc in locs[i:i + 100])
        rows += _rows(client.get_json(PHL_API, {"q": PHL_PARCELS_SQL.format(locations=quoted)}))
    at = {}
    for r in rows:
        at.setdefault(" ".join(str(r.get("loc") or "").upper().split()), []).append(r)
    chosen = {}
    for loc, ks in by_loc.items():
        for key in ks:
            p, why = phl_parcel_for(key, at.get(loc, []))
            if p is None:
                out[key] = answer(why=why)
            else:
                chosen[key] = p
    parcels = sorted({str(p["p"]) for p in chosen.values() if PHL_PARCEL_OK.fullmatch(str(p["p"]))})
    deeds = []
    for i in range(0, len(parcels), 150):
        deeds += _rows(client.get_json(PHL_API, {"q": PHL_DEEDS_BY_PARCEL.format(
            parcels=", ".join(sql_text(p) for p in parcels[i:i + 150]))}))
    plocs = sorted({" ".join(str(p["loc"]).upper().split()) for p in chosen.values()})
    plocs = [loc for loc in plocs if re.fullmatch(r"[0-9]+[A-Z]? [0-9A-Z][0-9A-Z ]{0,58}", loc)]
    for i in range(0, len(plocs), 60):
        likes = " or ".join(f"street_address like {sql_text(loc + '%')}" for loc in plocs[i:i + 60])
        deeds += _rows(client.get_json(PHL_API, {"q": PHL_DEEDS_BY_ADDRESS.format(likes=likes)}))
    # a sale from the property record before the deed file: is its deed shared with another parcel?
    old = sorted({(str(p.get("bp") or ""), phl_day(p.get("sale_date")), to_int(p.get("sale_price"))) for p in chosen.values()
                  if phl_day(p.get("sale_date")) < RTT_FROM and qualifies(phl_day(p.get("sale_date")), p.get("sale_price"), today)
                  and PHL_BP_OK.fullmatch(str(p.get("bp") or ""))}, key=str)
    shared = set()
    for i in range(0, len(old), 40):
        conds = " or ".join(f"(book_and_page = {sql_text(bp)} and sale_price = {int(price)} and "
                            f"to_char(sale_date, 'YYYY-MM-DD') = {sql_text(d)})" for bp, d, price in old[i:i + 40])
        for r in _rows(client.get_json(PHL_API, {"q": PHL_SHARED_SQL.format(conds=conds)})):
            if (to_int(r.get("n")) or 0) > 1:
                shared.add((str(r.get("bp") or ""), str(r.get("d") or ""), to_int(r.get("sale_price"))))
    for key, p in chosen.items():
        if not PHL_BP_OK.fullmatch(str(p.get("bp") or "")) and phl_day(p.get("sale_date")) < RTT_FROM:
            shared.add((str(p.get("bp") or ""), phl_day(p.get("sale_date")), to_int(p.get("sale_price"))))   # no usable reference
        own, odd = phl_deeds_of(p, deeds)
        out[key] = phl_decide(p, own, shared, today, odd)
    return out


def _rows(data):
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise FetchError(f"unexpected response {str(data)[:120]}")
    return rows


# -------------------------------------------------------------------------------------------------------- New York

NYC_BASE = "https://data.cityofnewyork.us"
NYC_PLUTO, NYC_LEGALS, NYC_MASTER, NYC_ANNUAL = "64uk-42ks", "8h5j-fqxa", "bnx9-e6tj", "w2pb-icbu"
NYC_LEGAL_FIELDS = ("document_id, borough, block, lot, property_type, partial_lot, easement, air_rights, "
                    "subterranean_rights, street_number, street_name, unit")
NYC_BILLING_LOT = 7501      # a condo building's billing lot; its units are lots 1001-7499 on the same block


def _nyc_numbers(number):
    """The ways a house number can be printed: Queens' "86-15" is "8615" to normalize_address."""
    out = {number}
    digits = re.fullmatch(r"([0-9]+)([A-Z]?)", number)
    if digits and len(digits.group(1)) >= 3:
        d, letter = digits.groups()
        for cut in (len(d) - 2, len(d) - 3):
            if cut >= 1:
                out.add(f"{d[:cut]}-{d[cut:]}{letter}")
    return sorted(out)


def nyc_kind(lot):
    """SINGLE / MULTI / CONDO / COOP for a PLUTO lot, or None (a rental building, shop, office...)."""
    from .sources.nyc import class_type
    cls = str(lot.get("bldgclass") or "").upper()
    if class_type(cls) == COOP:
        return COOP
    if (to_int(lot.get("lot")) or 0) >= NYC_BILLING_LOT or cls[:1] == "R":
        return CONDO        # a condo building's lot: its units' own deeds say which are homes (HOME_PROPERTY_TYPES)
    return class_type(cls)


def nyc_lot_for(key, lots):
    """The one PLUTO lot at the listing's house number, street and ZIP, or (None, reason)."""
    own = []
    for lot in lots:
        k = normalize_address(lot.get("address"), "nyc")
        if k and k[0] == key[0] and k[1] == key[1] and str(lot.get("zipcode") or "")[:5] == key[3]:
            own.append(lot)
    if len({str(lot.get("bbl")) for lot in own}) != 1:
        return None, "no tax lot at this address" if not own else "several tax lots at this address"
    return own[0], None


def _bbl(row):
    try:
        return f"{str(row['borough']).strip()}-{int(row['block'])}-{int(row['lot'])}"
    except (KeyError, TypeError, ValueError):
        return ""


def nyc_deed_sales(lot_bbl, legals_by_doc, masters, today, later=None):
    """The qualifying deeds of one lot: a DEED of one whole lot, a house or residential condo unit (sources/nyc.py).
    `later`, a list, receives the dates of the lot's other deeds with a real price (see _blocked)."""
    from .sources.nyc import DEED_TYPES, HOME_PROPERTY_TYPES
    found = []
    for m in masters:
        date = day(m.get("document_date"))
        legals = legals_by_doc.get(m.get("document_id"), [])
        if later is not None and real(date, m.get("document_amt"), today):
            if len({_bbl(l) for l in legals}) > 1:
                kind = "multi"
            elif any(l.get("partial_lot") == "P" or "Y" in (l.get("air_rights"), l.get("subterranean_rights"),
                                                              l.get("easement")) for l in legals):
                kind = "partial"        # part of the lot, or its air, underground or easement rights
            elif any(l.get("property_type") not in HOME_PROPERTY_TYPES for l in legals):
                kind = "nonhome"        # recorded for a property type that is not a house or residential condo unit
            else:
                kind = "other"
            later.append(transfer(date, m.get("document_amt"), kind, f"ACRIS {m.get('document_id')}"))
        lots = {_bbl(l) for l in legals}
        if lots != {lot_bbl} or str(m.get("doc_type") or "").strip() not in DEED_TYPES:
            continue
        if any(l.get("property_type") not in HOME_PROPERTY_TYPES for l in legals):
            continue
        if any(l.get("partial_lot") == "P" or "Y" in (l.get("air_rights"), l.get("subterranean_rights"), l.get("easement"))
               for l in legals):
            continue
        date, price = day(m.get("document_date")), to_int(m.get("document_amt"))
        if qualifies(date, price, today):
            found.append({"date": date, "price": price, "ref": f"ACRIS {m['document_id']}"})
            if later is not None:
                later[:] = [t for t in later if t["ref"] != f"ACRIS {m['document_id']}"]
    return found


def nyc_coop_sales(key, rows, today):
    """Department of Finance co-op sales of the listing's own apartment (the unit on both sides)."""
    from .sources.nyc import CATEGORY
    found = []
    for r in rows:
        if CATEGORY.get(str(r.get("building_class_category") or "").strip()[:2]) not in (COOP, CONDO, SINGLE, MULTI):
            continue
        unit = unit_of(r.get("apartment_number")) or unit_of(str(r.get("address") or "").partition(",")[2])
        if not key[2] or unit != key[2]:
            continue
        date, price = day(r.get("sale_date")), to_int(r.get("sale_price"))
        if qualifies(date, price, today):
            found.append({"date": date, "price": price, "ref": f"DOF {_bbl(r)}"})
    return found


def _socrata(client, dataset, select, where, page=50000):
    from .http import socrata_pages
    return list(socrata_pages(client, NYC_BASE, dataset, select, where, page=page))


def _unit_variants(unit):
    """How a filer may have typed a unit in ACRIS: "3B", "3-B", "03B"."""
    out = {unit}
    m = re.fullmatch(r"([0-9]+)([A-Z]+)", unit) or re.fullmatch(r"([A-Z]+)([0-9]+)", unit)
    if m:
        out.add(f"{m.group(1)}-{m.group(2)}")
        out.add(f"{m.group(1)} {m.group(2)}")
    if unit[:1].isdigit():
        out.add("0" + unit)
    return sorted(out)


def nyc_fetch(client, keys, today, log=print):
    out = {}
    keys = list(keys)
    lots_at = {}
    for i in range(0, len(keys), CHUNK):
        conds = []
        for key in keys[i:i + CHUNK]:
            for n in _nyc_numbers(key[0]):
                if re.fullmatch(r"[0-9A-Z-]{1,12}", n):
                    conds.append(f"(zipcode={sql_text(key[3])} and starts_with(address, {sql_text(n + ' ')}))")
        for lot in _socrata(client, NYC_PLUTO, "bbl, borocode, block, lot, bldgclass, address, zipcode, latitude, longitude",
                            " or ".join(conds)):
            lots_at.setdefault(str(lot.get("zipcode") or "")[:5], []).append(lot)
    plan = {}       # key -> (kind, lot)
    for key in keys:
        lot, why = nyc_lot_for(key, lots_at.get(key[3], []))
        if lot is None:
            out[key] = answer(why=why)
            continue
        kind = nyc_kind(lot)
        pos = {"lat": _float(lot.get("latitude")), "lon": _float(lot.get("longitude"))}
        if kind in (SINGLE, MULTI) and key[2]:
            out[key] = answer(why="a house lot; the listing names a unit", **pos)
        elif kind in (CONDO, COOP) and not key[2]:
            out[key] = answer(why="building with units; the listing gives none", **pos)
        elif kind is None:
            out[key] = answer(why="tax lot is not a house, condo or co-op", **pos)
        else:
            plan[key] = (kind, lot, pos)
    # condo units: the unit's own lot on the building's block, by the unit and street address its deeds name
    unit_lot = {}
    condos = [(k, v) for k, v in plan.items() if v[0] == CONDO]
    for i in range(0, len(condos), 10):
        conds = []
        for key, (_, lot, _) in condos[i:i + 10]:
            units = " or ".join(f"unit={sql_text(u)}" for u in _unit_variants(key[2]) if re.fullmatch(r"[0-9A-Z -]{1,12}", u))
            conds.append(f"(borough={sql_text(str(lot['borocode']))} and block={sql_text(str(int(lot['block'])))} and ({units}))")
        rows = _socrata(client, NYC_LEGALS, "borough, block, lot, street_number, street_name, unit", " or ".join(conds))
        for key, (_, lot, _) in condos[i:i + 10]:
            hits = set()
            for r in rows:
                if str(r.get("borough")).strip() != str(lot["borocode"]) or to_int(r.get("block")) != int(lot["block"]):
                    continue
                k = normalize_address(f"{r.get('street_number') or ''} {r.get('street_name') or ''}", "nyc")
                lot_no = to_int(r.get("lot")) or 0
                if k and k[0] == key[0] and k[1] == key[1] and unit_of(r.get("unit")) == key[2] and 1000 < lot_no < NYC_BILLING_LOT:
                    hits.add(_bbl(r))
            if len(hits) == 1:
                unit_lot[key] = hits.pop()
            else:
                out[key] = answer(why="no deed names this unit" if not hits else "several lots for this unit", **plan[key][2])
    targets = {}
    for key, (kind, lot, _) in plan.items():
        if kind in (SINGLE, MULTI):
            targets[key] = f"{lot['borocode']}-{int(lot['block'])}-{int(lot['lot'])}"
        elif kind == CONDO and key in unit_lot:
            targets[key] = unit_lot[key]
    # every document on those lots, then the deeds among them, then every lot each deed covers
    bbls = sorted(set(targets.values()))
    docs = set()
    for i in range(0, len(bbls), 40):
        where = " or ".join(f"(borough={sql_text(b.split('-')[0])} and block={sql_text(b.split('-')[1])} and "
                            f"lot={sql_text(b.split('-')[2])})" for b in bbls[i:i + 40])
        docs |= {r["document_id"] for r in _socrata(client, NYC_LEGALS, "document_id", where) if r.get("document_id")}
    docs = sorted(d for d in docs if re.fullmatch(r"[0-9A-Z]{1,20}", d))
    masters = []
    for i in range(0, len(docs), 150):
        ids = ",".join(sql_text(d) for d in docs[i:i + 150])
        masters += _socrata(client, NYC_MASTER, "document_id, doc_type, document_date, document_amt",
                            f"doc_type='DEED' and document_id in ({ids})")
    legals_by_doc = {}
    deed_ids = sorted({m["document_id"] for m in masters})
    for i in range(0, len(deed_ids), 150):
        ids = ",".join(sql_text(d) for d in deed_ids[i:i + 150])
        for r in _socrata(client, NYC_LEGALS, NYC_LEGAL_FIELDS, f"document_id in ({ids})"):
            legals_by_doc.setdefault(r["document_id"], []).append(r)
    by_lot = {}
    for m in masters:
        for b in {_bbl(l) for l in legals_by_doc.get(m["document_id"], [])}:
            by_lot.setdefault(b, []).append(m)
    for key, b in targets.items():
        later = []
        best = _latest(nyc_deed_sales(b, legals_by_doc, by_lot.get(b, []), today, later))
        t = _blocked(best, later)
        if t:
            out[key] = _transfer_answer(best, t, "the latest recorded deed is not a sale of this home alone", parcel=b,
                                        **plan[key][2])
        else:
            out[key] = answer(best, why="no qualifying recorded deed", parcel=b, **plan[key][2])
    # co-op apartments: Finance's sale rows for the building's lot, matched on the apartment
    coops = [(k, v) for k, v in plan.items() if v[0] == COOP]
    for i in range(0, len(coops), 20):
        where = " or ".join(f"(borough={sql_text(str(lot['borocode']))} and block={sql_text(str(int(lot['block'])))} and "
                            f"lot={sql_text(str(int(lot['lot'])))})" for _, (_, lot, _) in coops[i:i + 20])
        rows = _socrata(client, NYC_ANNUAL, "borough, block, lot, address, apartment_number, building_class_category, "
                                            "sale_price, sale_date", where)
        for key, (_, lot, pos) in coops[i:i + 20]:
            b = f"{lot['borocode']}-{int(lot['block'])}-{int(lot['lot'])}"
            best = _latest(nyc_coop_sales(key, [r for r in rows if _bbl(r) == b], today))
            out[key] = answer(best, why="no recorded sale of this apartment (co-op sales go back to 2016)", parcel=b, **pos)
    return out


# --------------------------------------------------------------------------------------------------------- Chicago

COOK_BASE = "https://datacatalog.cookcountyil.gov"
COOK_SALES, COOK_ADDRESSES = "wvhk-k5uv", "3723-97qp"


def chicago_pin_for(key, rows):
    """The one parcel (PIN) at the listing's house number, street, unit and ZIP, or (None, reason). `rows`: the
    assessor's addresses with that house number in that ZIP."""
    here = []
    for r in rows:
        if str(r.get("prop_address_zipcode_1") or "")[:5] != key[3]:
            continue
        k = normalize_address(r.get("prop_address_full"), "chicago")
        if k and k[0] == key[0] and k[1] == key[1]:
            here.append((k[2], r))
    if not here:
        return None, "no assessor address at this street address"
    if not key[2] and any(u for u, _ in here):
        return None, "building with units; the listing gives none"
    pins = {r.get("pin") for u, r in here if u == key[2]}
    if len(pins) != 1:
        return None, "no parcel for this unit" if not pins else "several parcels at this address"
    return pins.pop(), None


COOK_DEED_KINDS = {"QUIT CLAIM": "quitclaim", "EXECUTOR": "executor"}   # the deed types the assessor flags


def _cook_ref(r):
    return f"Cook {r.get('row_id') or r.get('doc_no') or r.get('pin')}|{day(r.get('sale_date'))}"


def _cook_transfer(r):
    """A sale the harvest leaves out, as a transfer: several parcels (its price is the whole deed's), a flagged deed
    type named as the assessor names it (quit claim, executor's deed), anything else unnamed."""
    date = day(r.get("sale_date"))
    from .sources.chicago import classify
    if r.get("is_multisale") in (True, "true"):
        kind = "multi"
    elif r.get("sale_filter_deed_type") in (True, "true"):
        kind = COOK_DEED_KINDS.get(" ".join(str(r.get("deed_type") or "").upper().split()), "other")
    elif not classify(str(r.get("class") or "")):
        kind = "nonhome"            # a sale recorded under a property class that is not a home (vacant land...)
    else:
        kind = "other"
    if date < "2000-01-01" and date[5:] == "01-01":
        kind = "undated"
    return transfer(date, r.get("sale_price"), kind, _cook_ref(r))


def chicago_sales(rows, today, later=None):
    """The assessor's sales that pass the harvest's rules (sources/chicago.py normalize). `later`, a list, receives
    the dates of the parcel's other sales with a real price, repeats of one sale left out (see _blocked)."""
    from .sources.chicago import classify
    found = []
    for r in rows:
        if (later is not None and r.get("sale_filter_same_sale_within_365") not in (True, "true")
                and real(day(r.get("sale_date")), r.get("sale_price"), today)):
            later.append(_cook_transfer(r))
        if r.get("is_multisale") in (True, "true") or r.get("sale_filter_deed_type") in (True, "true"):
            continue
        if r.get("sale_filter_same_sale_within_365") in (True, "true"):
            continue
        if not classify(str(r.get("class") or "")):
            continue
        date, price = day(r.get("sale_date")), to_int(r.get("sale_price"))
        if qualifies(date, price, today):
            found.append({"date": date, "price": price, "ref": f"Cook {r.get('doc_no') or r.get('pin')}"})
            if later is not None:
                later[:] = [t for t in later if t["ref"] != _cook_ref(r)]
    return found


def chicago_fetch(client, keys, today, log=print):
    from .http import socrata_pages
    out = {}
    keys = list(keys)
    year = to_int(client.get_json(f"{COOK_BASE}/resource/{COOK_ADDRESSES}.json",
                                  {"$query": "select max(year)"})[0].get("max_year"))
    if not year:
        raise FetchError("Cook County addresses: no year")
    rows = []
    for i in range(0, len(keys), CHUNK):
        conds = " or ".join(f"(prop_address_zipcode_1={sql_text(k[3])} and starts_with(prop_address_full, {sql_text(k[0] + ' ')}))"
                            for k in keys[i:i + CHUNK] if re.fullmatch(r"[0-9]+[A-Z]?", k[0]))
        if conds:
            rows += list(socrata_pages(client, COOK_BASE, COOK_ADDRESSES, "pin, prop_address_full, prop_address_zipcode_1",
                                       f"year={year} and ({conds})", order="pin"))
    pins = {}
    for key in keys:
        pin, why = chicago_pin_for(key, rows)
        if pin is None:
            out[key] = answer(why=why)
        else:
            pins[key] = pin
    wanted = sorted({p for p in pins.values() if re.fullmatch(r"[0-9]{14}", str(p))})
    sales = {}
    for i in range(0, len(wanted), 200):
        where = "pin in (" + ",".join(sql_text(p) for p in wanted[i:i + 200]) + ")"
        for r in socrata_pages(client, COOK_BASE, COOK_SALES, "pin, class, sale_date, sale_price, doc_no, row_id, deed_type, "
                               "is_multisale, sale_filter_deed_type, sale_filter_same_sale_within_365", where, order="row_id"):
            sales.setdefault(r.get("pin"), []).append(r)
    for key, pin in pins.items():
        later = []
        best = _latest(chicago_sales(sales.get(pin, []), today, later))
        t = _blocked(best, later)
        if t:
            out[key] = _transfer_answer(best, t, "the latest recorded sale is not an ordinary sale", parcel=pin)
        else:
            out[key] = answer(best, why="no qualifying recorded sale", parcel=pin)
    return out


FETCH = {"philadelphia": phl_fetch, "nyc": nyc_fetch, "chicago": chicago_fetch}


# ------------------------------------------------------------------------------------------------------- the cache

def cache_path(store, city):
    root = getattr(store, "root", None)
    return Path(root, "_lookups", f"{city}_last_sales.json") if root else None


def history_client():
    """The engine's HTTP client for these lookups: paced a second apart per host, a few retries (the New York portal
    answers 503 now and then), and no logging of each retry."""
    from .http import Client
    return Client(min_interval=1.0, retries=4, timeout=120, log=lambda *_: None)


class LastSales:
    """Each listed address's latest qualifying recorded sale, from the cache and, with a client, the sources."""

    def __init__(self, store, city, client=None, today=None, log=print):
        self.city, self.client, self.log = city, client, log
        self.today = today or datetime.now(timezone.utc).date().isoformat()
        self.path = cache_path(store, city)
        self.entries = {}
        self.fetched = 0
        self.failed = None
        oldest = (Date.fromisoformat(self.today) - timedelta(days=REFRESH_DAYS)).isoformat()
        cached = _read(self.path) if self.path else None
        if isinstance(cached, dict) and cached.get("v") == CACHE_VERSION:
            for k, e in (cached.get("addresses") or {}).items():
                if isinstance(e, dict) and str(e.get("fetched") or "") >= oldest and _valid(e):
                    self.entries[k] = e

    def prepare(self, rows):
        """Ask the sources for every listed address not answered in the cache (with a client), then save the cache."""
        if self.city not in FETCH:
            return self
        keys = sorted({k for k in (address_key(r, self.city) for r in rows if isinstance(r, dict)) if k}
                      - {tuple(k.split("|")) for k in self.entries})
        if self.client is None or not keys:
            return self
        try:
            answers = FETCH[self.city](self.client, keys, self.today, self.log)
        except Exception as exc:   # noqa: BLE001  the cards never depend on this lookup
            # its class and the run log's code, never its message (it can quote the query's addresses)
            self.failed = f"{type(exc).__name__}, {runlog.code(*runlog.classify(exc))}"
            self.log(f"{self.city}: last sales not looked up for {len(keys)} addresses ({self.failed}); "
                     "the cards keep the stored sales")
            return self
        for key, a in answers.items():
            self.entries[key_text(key)] = {"fetched": self.today, **a}
        self.fetched = len(answers)
        if self.path:
            try:
                _write(self.path, {"about": "Latest recorded sale of each listed address, for the listing cards' "
                                            "'Last sold' line only (engine/last_sales.py); asked again after "
                                            f"{REFRESH_DAYS} days", "v": CACHE_VERSION,
                                   "addresses": dict(sorted(self.entries.items()))})
            except OSError as exc:
                self.log(f"{self.city}: last sales not cached ({type(exc).__name__})")
        return self

    def entry(self, row):
        key = address_key(row, self.city)
        return self.entries.get(key_text(key)) if key else None

    def near(self, row, point=None):
        """The address's cached answer, or None when there is none or its parcel lies more than NEAR_KM from the
        publisher's coordinates (`point`)."""
        e = self.entry(row)
        if e and point is not None and type(e.get("lat")) is float and type(e.get("lon")) is float \
                and _km(point[0], point[1], e["lat"], e["lon"]) > NEAR_KM:
            return None
        return e

    def match(self, row, point=None):
        """{"date", "price"} of the address's latest qualifying sale, or None. With the publisher's coordinates
        (`point`), a matched parcel more than NEAR_KM away is not this home."""
        e = self.entry(row)
        sale = (e or {}).get("sale")
        if not sale:
            return None
        if point is not None and type(e.get("lat")) is float and type(e.get("lon")) is float \
                and _km(point[0], point[1], e["lat"], e["lon"]) > NEAR_KM:
            return None
        return {"date": sale["date"], "price": sale["price"]}


# ------------------------------------------------------------------------------------------------------ the card

# Why a card has no last sale, one short code ("lastSaleNone"); the site words it (web/src/lib/lastSold.ts).
NONE_CODES = ("none", "address", "unit", "coop", "price", "records", "unchecked")
WHY_CODE = {
    "no qualifying recorded sale": "none", "no qualifying recorded deed": "none",
    "no recorded sale of this apartment (co-op sales go back to 2016)": "coop",
    "building with units; the listing gives none": "unit", "no property record for this unit": "unit",
    "no deed names this unit": "unit", "several lots for this unit": "unit", "no parcel for this unit": "unit",
    "a newer sale on the property record is not in the deed file": "records",
    "a newer deed's records disagree about this home": "records", "a later sale's day is not recorded": "records",
}   # anything else (no property record or tax lot, several, not a home...): "address"


def card_fields(row, city, last, history=None, store_reasons=None, point=None):
    """What a listing card says about the address's last sale, as card fields: {"lastSale": last} (the sale the
    cards already chose: the store's, or the records'); {"lastTransfer": {...}} when the latest recorded transfer is
    later than that sale (or there is none) and is not an ordinary sale (a sheriff's sale...), with the sale before it
    as "before"; else {"lastSaleNone": code} (NONE_CODES)."""
    e = history.near(row, point) if history is not None else None
    t = (e or {}).get("transfer")
    if t and t.get("kind") != "undated" and (not last or t["date"] > last["date"]):
        out = {k: v for k, v in (("date", t["date"]), ("price", t.get("price")), ("kind", t["kind"])) if v is not None}
        before = last or (e or {}).get("before")
        if before and before.get("date") and before.get("price") and before["date"] < t["date"]:
            out["before"] = {"date": before["date"], "price": before["price"]}
        return {"lastTransfer": out}
    if last:
        return {"lastSale": last}
    if city in ("san-francisco",):
        return {"lastSaleNone": "price"}
    if store_reasons is not None:
        return {"lastSaleNone": store_reasons.code(row)}
    if city not in CITIES or history is None:
        return {}
    key = address_key(row, city)
    raw = history.entry(row)
    if key is None:
        return {"lastSaleNone": "address"}
    if raw is None:
        return {"lastSaleNone": "unchecked"}
    if raw.get("sale") or e is None:          # matched, but far from the publisher's coordinates: another home
        return {"lastSaleNone": "address"}
    return {"lastSaleNone": WHY_CODE.get(raw.get("why"), "address")}


STREET_CHECKED = ("norfolk",)


class StoreReasons:
    """Why a listing in a place whose last sales come from the store alone (Alameda County) has none: its address
    has only tax-roll prices ("price": the county publishes no recorded price for those), only other units' or the
    building's sales ("unit"), no sale at all ("none": the public list covers about two years), or no house number
    ("address")."""

    def __init__(self, store, city, rows):
        self.city, self.by_street = city, {}
        streets = set()
        for r in rows:
            key = normalize_address(r.get("address"), city)
            if key and key[0][:1].isdigit():
                streets.add(key[1])
        for r in store.iter_rows(city) if streets else ():
            key = normalize_address(r.get("address"), city)
            if key and key[0][:1].isdigit() and key[1] in streets:
                zip_code = (r.get("zip") or "")[:5] or key[3] or ""
                self.by_street.setdefault((key[1], zip_code), []).append((key[0], key[2], bool(r.get("price_source"))))

    def code(self, row):
        key = normalize_address(row.get("address"), self.city)
        if not key or not key[0][:1].isdigit():
            return "address"
        zip_code = str(row.get("zip") or "")[:5] or key[3] or ""
        here = [(u, roll) for n, u, roll in self.by_street.get((key[1], zip_code), []) if n == key[0]]
        own = [roll for u, roll in here if u == key[2]]
        if own:              # a recorded price here that the card does not show: it names more than one home, or
            return "price" if all(own) else "address"   # lies far from the publisher's coordinates
        if here:
            return "unit"
        # Norfolk's stored sales start in 2019 and its cards also look the home up among them: a street with no
        # stored sale at all in the ZIP may be an address the records spell differently, so the card says the
        # address was not matched (as Philadelphia's do), never "none since 2019"
        if self.city in STREET_CHECKED and not self.by_street.get((key[1], zip_code)):
            return "address"
        return "none"


def _valid_sale(sale):
    return (isinstance(sale, dict) and isinstance(sale.get("date"), str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", sale["date"]))
            and type(sale.get("price")) is int and MIN_PRICE <= sale["price"] <= MAX_PRICE)


def _valid(e):
    if e.get("sale") is not None and not _valid_sale(e["sale"]):
        return False
    if e.get("before") is not None and not _valid_sale(e["before"]):
        return False
    t = e.get("transfer")
    if t is not None:
        if not (isinstance(t, dict) and t.get("kind") in TRANSFER_KINDS and isinstance(t.get("date"), str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", t["date"])):
            return False
        if t.get("price") is not None and not (type(t["price"]) is int and MIN_PRICE <= t["price"] <= MAX_PRICE):
            return False
    return True


def _read(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, separators=(",", ":"), sort_keys=False)
    os.chmod(tmp.name, 0o644)
    os.replace(tmp.name, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--city", action="append", choices=CITIES)
    parser.add_argument("--store", default="store")
    parser.add_argument("--listings", type=Path, default=Path("web/public/data"), help="where <city>/listings.json is")
    args = parser.parse_args(argv)
    from .store import Store
    store = Store(args.store)
    client = history_client()
    for city in args.city or CITIES:
        listings = _read(args.listings / city / "listings.json") or {}
        rows = [r for r in listings.get("rows") or [] if isinstance(r, dict)]
        found = LastSales(store, city, client, log=print).prepare(rows)
        have = sum(1 for e in found.entries.values() if e.get("sale"))
        print(f"{city}: {found.fetched} addresses looked up, {have} of {len(found.entries)} cached with a sale"
              + (f"; failed: {found.failed}" if found.failed else ""))
    print(f"requests: {client.stats['requests']}, retries: {client.stats['retries']}, bytes: {client.stats['bytes']:,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
