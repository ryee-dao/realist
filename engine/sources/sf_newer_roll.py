"""San Francisco: the Assessor's newest roll, read from the city's own site before DataSF has it.

DataSF (san_francisco.py) gets each roll about 18 months after its lien date. The Assessor posts it on sf.gov as one
spreadsheet much sooner (the 2026-27 roll, lien date 1 January 2026, on 15 September 2026). It carries sale dates
into the year it was posted, but few new values: the Assessor takes about two years to reassess a sold home
(https://www.sf.gov/waiting-for-a-new-assessed-value), so most homes sold since the last DataSF roll still show their
old value, raised by the yearly factor.

Each home on it is set against the newest DataSF roll (lien year L-1; the file's roll is L):
  * PRICED: a sale dated in year L-1 whose value was reset (the same test as san_francisco.detect). Its price is
    inferred the same way. These are the few homes reviewed early: not a fair sample of the year, so they are shown
    as provisional single sales and never enter a median, trend or ranking.
  * PENDING ("sold, price pending"): a sale dated on or after the DataSF roll's lien date (1 January L-1) whose value
    follows the plain yearly factor (not yet reassessed). Counted by sale month and neighbourhood only, never priced.
    The file's sale dates were refreshed after its roll closed (dates in year L), as on DataSF; such a date is
    counted only when the value is the old one carried forward, so a refreshed date cannot bring a price.
Anything else (a value change with no sale in the year, a refreshed date with a changed value, a home not on the
DataSF roll) is left out. Home type, neighbourhood and location come from the DataSF roll, joined by parcel: the
spreadsheet uses a new property-type scheme (no class codes), whose fit with the DataSF class is counted (join).

Where the file is: the newest "Secured_Roll_Data_<year>-<year>" spreadsheet linked from LISTING, on FILE_HOST.
api.sf.gov (the CMS host the page also links) disallows every path in its robots.txt and is never read; FILE_HOST
answers robots.txt with 403 and is on robots.GOVERNMENT_DATA_HOSTS (public Assessor files), so the file is read;
www.sf.gov's readable robots.txt is obeyed, Crawl-delay included (robots.obey_robots). If the page stops linking the files the run says so
and keeps the stored result. Owner names are not in the spreadsheet's columns read here.
"""
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from urllib.parse import urlsplit

from ..http import FetchError
from ..robots import obey_robots
from ..schema import CONDO, MULTI, ROLL_PRICE, SINGLE, clean_text, to_int
from .san_francisco import (CLASSES, ROBOTS_AGENT, TOLERANCE, Held, detect, inferred_price, parse_location,
                            roll_factor)

LISTING = "https://www.sf.gov/resource--secured-property-tax-data"
LISTING_HOST = "www.sf.gov"
FILE_HOST = "media.api.sf.gov"
PACE = 1.0                            # at least a second between requests to either host
FILE_RE = re.compile(r"https://media\.api\.sf\.gov/documents/[^\"'<>\s]*?Secured_Roll_Data_(\d{4})-(\d{4})[^\"'<>\s]*?\.xlsx",
                     re.IGNORECASE)
LOOKUP = "san-francisco_newer_roll"    # store/_lookups: one row per home priced or pending
LOOKUP_COLUMNS = ["status", "date", "price", "type", "address", "area", "sqft", "year_built", "beds", "lat", "lon"]
PRICED, PENDING = "priced", "pending"
NEEDED = ("PROPLOC", "RP1PRCLID", "ROLLYEAR", "RECURRSALD", "RP1IMPVAL", "RP1LNDVAL", "PropertyType", "ComplexType",
          "YRBLT", "BEDS", "SQFT")
# the new property-type scheme against the DataSF class's home type: (PropertyType, ComplexType) pairs that agree
AGREES = {
    SINGLE: {("Single Family Residence", "")},
    CONDO: {("Single Family Residence", "Condo")},
    MULTI: {("Multi Family Residence", ""), ("Single Family Residence", "")},   # flats; two dwellings on one parcel
}
# DataSF classes TH (town house) are single family there and "Condo" complexes here: they agree too
CLASS_EXTRA = {"TH": {("Single Family Residence", "Condo")}, "PD": {("Single Family Residence", "Condo")}}
MIN_AREA_PENDING = 10   # a neighbourhood's pending count is published from this many homes (fewer: shown as "under 10")

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


# ---- finding and fetching the file ------------------------------------------------------------------------------
def newest_file(html):
    """(url, lien year) of the newest roll spreadsheet the listing page links on FILE_HOST, or None. The 2026-2027
    roll has lien date 1 January 2026."""
    found = {(m.group(0), int(m.group(1))) for m in FILE_RE.finditer(html)}
    return max(found, key=lambda f: (f[1], f[0])) if found else None


def check_robots(ctx):
    """Both hosts through the engine's one rule (robots.obey_robots). www.sf.gov serves a robots.txt: it must allow
    the listing page, and its Crawl-delay is honoured. FILE_HOST answers robots.txt with 403; it is on
    robots.GOVERNMENT_DATA_HOSTS (the Assessor's roll files, linked from the sf.gov page), so the file may be read;
    a readable robots.txt there would be obeyed (it must allow /documents/). Anything else stops the read."""
    obey_robots(ctx.client, LISTING_HOST, [LISTING.split(LISTING_HOST, 1)[1]], ROBOTS_AGENT, PACE, log=ctx.log)
    obey_robots(ctx.client, FILE_HOST, ["/documents/"], ROBOTS_AGENT, PACE, log=ctx.log)


def follow_link(url):
    """The roll file's url, only if it is an https link on FILE_HOST under /documents/ (the only links newest_file
    takes from the sf.gov page). api.sf.gov, whose robots.txt disallows every path, is never requested."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != FILE_HOST or not parts.path.startswith("/documents/"):
        raise FetchError(f"not a roll file link on {FILE_HOST}: {url[:120]}")
    return url


# ---- reading the spreadsheet ------------------------------------------------------------------------------------
def _cells(row_el, strings):
    out = {}
    for c in row_el.iter(_NS + "c"):
        col = re.match(r"[A-Z]+", c.get("r") or "")
        if not col:
            continue
        v = c.find(_NS + "v")
        if v is None:
            t = c.find(_NS + "is")
            val = "".join(x.text or "" for x in t.iter(_NS + "t")) if t is not None else None
        else:
            val = strings[int(v.text)] if c.get("t") == "s" else v.text
        out[col.group()] = val
    return out


def xlsx_rows(data):
    """Rows of the workbook's first sheet as dicts keyed by the header row's names, streamed (the sheet is about
    270 MB of XML for 212,000 parcels)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    strings = []
    if "xl/sharedStrings.xml" in z.namelist():
        for _, el in ET.iterparse(z.open("xl/sharedStrings.xml")):
            if el.tag == _NS + "si":
                strings.append("".join(t.text or "" for t in el.iter(_NS + "t")))
                el.clear()
    header = None
    for _, el in ET.iterparse(z.open("xl/worksheets/sheet1.xml")):
        if el.tag != _NS + "row":
            continue
        cells = _cells(el, strings)
        el.clear()
        if header is None:
            header = {col: (name or "").strip() for col, name in cells.items()}
            missing = [n for n in NEEDED if n not in header.values()]
            if missing:
                raise FetchError(f"roll spreadsheet layout changed: no {', '.join(missing)} column")
            continue
        yield {header[col]: val for col, val in cells.items() if col in header}


def sale_date(text, lien_year):
    """YYMMDD (leading zeros may be lost) as YYYY-MM-DD; '' for none. Two-digit years up to the roll's own year are
    20xx."""
    digits = str(text or "").strip().split(".")[0]
    if not digits.isdigit() or int(digits) == 0:
        return ""
    digits = digits.zfill(6)
    yy, mm, dd = int(digits[:2]), int(digits[2:4]), int(digits[4:6])
    if not (1 <= mm <= 12 and 1 <= dd <= 31):
        return ""
    year = 2000 + yy if yy <= lien_year % 100 else 1900 + yy
    return f"{year:04d}-{mm:02d}-{dd:02d}"


def read_roll(rows, prev, lien_year):
    """({parcel: Held} for the homes on the DataSF roll `prev`, join counts). Type, neighbourhood and location come
    from `prev`; the rest from the spreadsheet. join: the DataSF homes and how many are missing from the file; of
    those found, how many the new property-type scheme types differently; and the file's residential rows that are
    not DataSF homes (classes left out there, such as 5+ unit buildings and price-restricted homes, or new parcels)."""
    cur, join = {}, Counter()
    for row in rows:
        roll = to_int(row.get("ROLLYEAR"))
        if roll is not None and roll != lien_year % 100:
            join["other roll year"] += 1
            continue
        parcel = clean_text(row.get("RP1PRCLID")).replace(" ", "")
        kind = (clean_text(row.get("PropertyType")), clean_text(row.get("ComplexType")))
        residence = kind[0] in ("Single Family Residence", "Multi Family Residence")
        p = prev.get(parcel)
        if residence and kind[1] not in ("Co-Op", "TIC"):
            join["residential"] += 1
            if p is None:
                join["residential, not a DataSF home"] += 1
        if p is None or parcel in cur:
            continue
        home = CLASSES.get(p["class"])
        join["joined"] += 1
        if kind not in AGREES.get(home, set()) | CLASS_EXTRA.get(p["class"], set()):
            join["type differs"] += 1
        land, imps = to_int(row.get("RP1LNDVAL")), to_int(row.get("RP1IMPVAL"))
        cur[parcel] = Held(
            total=None if land is None and imps is None else (land or 0) + (imps or 0),
            date=sale_date(row.get("RECURRSALD"), lien_year), own=None, **{"class": p["class"]},
            location=row.get("PROPLOC") or p["location"], area=p["area"],
            sqft=to_int(row.get("SQFT")) or p["sqft"], yb=to_int(row.get("YRBLT")) or p["yb"],
            beds=to_int(row.get("BEDS")) or p["beds"], lon=p["lon"], lat=p["lat"])
    join["DataSF homes"] = len(prev)
    join["DataSF homes not on the file"] = len(prev) - len(cur)
    return cur, dict(join)


# ---- judging each home ------------------------------------------------------------------------------------------
def judge(prev, cur, lien_year, factor):
    """Yield (parcel, PRICED or PENDING) for each home on `cur` (roll `lien_year`) against `prev` (roll lien_year-1).
    PRICED is san_francisco.detect's sale; PENDING a sale dated on or after prev's lien date whose total is prev's
    times the factor."""
    priced = {p for p, reason in detect(prev, cur, lien_year, factor) if reason is None}
    since = f"{lien_year - 1:04d}-01-01"
    for parcel, c in cur.items():
        if parcel in priced:
            yield parcel, PRICED
            continue
        p = prev.get(parcel)
        if not c["date"] or c["date"] < since or not p or not p["total"] or not c["total"]:
            continue
        if p["date"] > c["date"]:       # the DataSF roll already shows a later sale: the dates disagree
            continue
        if abs(c["total"] / p["total"] / factor - 1) <= TOLERANCE:
            yield parcel, PENDING


def to_rows(prev, cur, judged, lien_year, factor):
    """{parcel: lookup row} for the judged homes."""
    out = {}
    for parcel, status in judged:
        c = cur[parcel]
        price = inferred_price(c["total"], c["date"], factor) if status == PRICED else None
        out[parcel] = {"status": status, "date": c["date"], "price": price or "", "type": CLASSES.get(c["class"]),
                       "address": parse_location(c["location"]), "area": c["area"] or prev[parcel]["area"],
                       "sqft": c["sqft"] or "", "year_built": c["yb"] or "", "beds": c["beds"] or "",
                       "lat": c["lat"] if c["lat"] is not None else "", "lon": c["lon"] if c["lon"] is not None else ""}
    return out


# ---- the harvest step --------------------------------------------------------------------------------------------
def harvest(ctx, prev_year, fetch_roll):
    """Read the newest spreadsheet when the listing page links a new one (or on a full run) and store the judged homes.
    `prev_year`: the newest DataSF roll year; `fetch_roll(year)` reads a DataSF roll ({parcel: Held}). Returns a short
    report dict (or None when nothing was read). Never raises: the DataSF figures stand without it."""
    state = ctx.state.setdefault("newer_roll", {})
    try:
        check_robots(ctx)
        html = ctx.client.get_bytes(LISTING).decode("utf-8", "replace")
        found = newest_file(html)
        if not found:
            state["error"] = "the listing page links no roll spreadsheet"
            ctx.log(f"  newer roll: {state['error']}; keeping the stored result")
            return None
        url, lien_year = found
        url = follow_link(url)
        if lien_year <= prev_year:
            ctx.log(f"  newer roll: the newest spreadsheet (lien year {lien_year}) is no newer than DataSF's roll")
            state.update(url=url, lienYear=lien_year, error=None)
            ctx.store.write_lookup(LOOKUP, {}, LOOKUP_COLUMNS)
            return None
        head = ctx.client.head(url)
        stamp = head.get("etag") or head.get("last-modified") or ""
        if not ctx.full and url == state.get("url") and stamp and stamp == state.get("stamp") and state.get("basedOn") == prev_year:
            ctx.log("  newer roll: unchanged since the last read")
            return None
        prev = fetch_roll(prev_year)
        data = ctx.client.get_bytes(url)
        cur, join = read_roll(xlsx_rows(data), prev, lien_year)
        del data
        factor = roll_factor(prev, cur)
        if factor is None:
            raise FetchError("no parcels to read the yearly factor from")
        rows = to_rows(prev, cur, judge(prev, cur, lien_year, factor), lien_year, factor)
        summary = summarise(rows, lien_year)
        ctx.store.write_lookup(LOOKUP, rows, LOOKUP_COLUMNS)
        state.update(url=url, stamp=stamp, lienYear=lien_year, basedOn=prev_year, factor=factor, join=join,
                     error=None, **summary)
        ctx.log(f"  newer roll {lien_year}: factor {factor}, {summary['priced']:,} sales of {lien_year - 1} with a new "
                f"value, {summary['pendingTotal']:,} sold with the old value; join {join}")
        return state
    except Exception as e:      # the newer roll is an extra: DataSF's figures stand without it
        state["error"] = f"{type(e).__name__}: {e}"[:300]
        ctx.log(f"  newer roll: FAILED {state['error']}; keeping the stored result")
        return None


def summarise(rows, lien_year):
    """Counts for the run report and state: priced and pending per sale year, and the share of the year's sales on the
    file whose value was reset."""
    by = Counter((r["status"], r["date"][:4]) for r in rows.values())
    year = str(lien_year - 1)
    seen = by[(PRICED, year)] + by[(PENDING, year)]
    return {"priced": by[(PRICED, year)],
            "pending": {y: n for (s, y), n in sorted(by.items()) if s == PENDING},
            "pendingTotal": sum(n for (s, _), n in by.items() if s == PENDING),
            "resetShare": round(by[(PRICED, year)] / seen * 100, 1) if seen else None}


# ---- the published file -----------------------------------------------------------------------------------------
def publish(store, state, area_keys, today):
    """The site's newer-roll figures: pending counts by month and year (citywide) and by neighbourhood (a count under
    MIN_AREA_PENDING shown as such), and the priced homes as single provisional sales. None without a stored read.
    `area_keys`: {neighbourhood name: area key} for the areas the site lists; `today` (ISO date): a later sale date
    is a typing error and is not counted."""
    st = state.get("newer_roll") or {}
    rows = store.read_lookup(LOOKUP)
    if not st.get("lienYear") or not rows:
        return None
    pending = [r for r in rows.values() if r["status"] == PENDING and r["date"] <= today]
    by_month = Counter(r["date"][:7] for r in pending)
    by_year = Counter(r["date"][:4] for r in pending)
    by_area = Counter(r["area"] for r in pending)
    by_area_year = Counter((r["area"], r["date"][:4]) for r in pending)
    years = sorted(by_year)
    areas = []
    for name, n in sorted(by_area.items(), key=lambda kv: -kv[1]):
        key = area_keys.get(name)
        if not key:
            continue
        few = n < MIN_AREA_PENDING
        areas.append({"key": key, "pending": None if few else n, "few": few,
                      "byYear": None if few else {y: by_area_year[(name, y)] for y in years}})
    priced = sorted(({"date": r["date"], "price": int(r["price"]), "type": r["type"], "address": r["address"],
                      "key": area_keys.get(r["area"], ""), "sqft": to_int(r["sqft"])}
                     for r in rows.values() if r["status"] == PRICED and r["price"]), key=lambda s: s["date"], reverse=True)
    return {
        "lienYear": st["lienYear"], "postedFile": st.get("url"), "listing": LISTING,
        "pendingSince": f"{st['lienYear'] - 1}-01-01", "datesThrough": max((r["date"] for r in pending), default=None),
        "pending": {"total": len(pending), "byYear": {y: by_year[y] for y in years},
                    "byMonth": [{"month": m, "count": by_month[m]} for m in sorted(by_month)],
                    "minArea": MIN_AREA_PENDING, "areas": areas},
        "priced": {"year": st["lienYear"] - 1, "count": len(priced), "resetShare": st.get("resetShare"), "sales": priced,
                   "priceSource": ROLL_PRICE},
    }
