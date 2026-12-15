"""One enriched file per city for the New listings page: <city>/listing-cards.json. Standard library only.
Also writes <city>/listings-intake.json for the pipeline page (engine/listings_intake.py).

    python3 -m engine.listing_cards                    every city under web/public/data
    python3 -m engine.listing_cards --city philadelphia --store store
    python3 -m engine.listing_cards --listings harvested-listings   listings.json read from another folder

Reads files already on disk, and fetches only two things (both skipped with --offline): the property record of a
listed home whose address matches no recorded sale (Philadelphia), by street address from the city's OPA table, a few
batched queries per run, cached in the store as _lookups/<city>_address_records.json for 30 days (AddressRecords); and
the latest recorded sale of each listed address in the city's older sale records (Philadelphia, New York, Chicago;
engine/last_sales.py), for the "Last sold" line only, cached as _lookups/<city>_last_sales.json:

- <city>/listings.json (engine/live_listings.py): one row per home, with asking price, list date, publishers and facts;
- <city>/listing-tags.json (engine/listing_analysis.py, optional): description signals, photo findings, defect crops;
- <city>/areas.json, overview.json, sales.json (engine/analytics.py): recorded sales by area, 12 complete months;
- <city>/model-predictor.json (engine/model.py, optional): the price model's coefficients and backtest error;
- the store (optional): the city's area boundaries, and the parcel records the model prices a home from;
- <store>/listing-analysis/summaries/<city>.json (engine/listing_summary.py, optional): the short fact lists an AI
  model wrote from each description. The detail panel shows those facts; the publisher's description itself, and any
  word-for-word phrase of it, is published nowhere.

Each home is placed in an area with the boundary file (point in polygon) when it has coordinates (the publisher's, else
in Philadelphia its recorded sale's or parcel's, marked on the card as pinFrom "sale" / "parcel") and the city has
one, otherwise with listing_analysis.AreaIndex (same address among recorded sales, nearest recorded sale, ZIP code).

The headline number is the hedonic model's estimate for the parcel ("kind": "model"), when the listing's address names
exactly one parcel with a property record (Philadelphia): a recorded sale's parcel, else a single or multi family parcel
found by address (not condos, which the model is fitted without). A condo listing in Philadelphia gets the tested condo
rule instead ("kind": "condo", engine/condos.py: the unit's certified value adjusted to recent condo sales) when its
street address and unit name exactly one condo unit record (AddressRecords.condo_match), with the rule's own range by
band of the estimate. A home with no recorded sale gets no lastSale. Every
card without an estimate says why in "noEstimate" (NO_ESTIMATE): no price, no record matched, the record lacks floor
area or year built, an asking price over twice the estimate, and so on. Its range is "8 in 10 similar homes sold
between" from the model's later-sales test by band of the estimate (model.py sale_ranges), with "position" (in, under,
over) and "vsPct" for the asking price against it. A "rough" estimate (under $100k, a pooled area, a record that
disagrees with the listing, or an interior rating the range held under RANGE_HELD_MIN% of) says why in "roughReason";
it keeps the range and position only where the model's confirmation sales show the range still held for at least
ROUGH_RANGE_MIN% of such homes, and never where that was not measured.
An asking price below the estimate is not a bargain signal: on sold homes the asking price predicted the sale price
far better than the estimate did. Asking prices are only ever compared with recorded sales; they never enter the sold
figures. The model's factors are listed with the estimate, not as plus or minus items.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from .analytics import area_label
from .cities import CITIES as CITY_CFG
from . import condos as condo_rule
from . import last_sales
from . import listing_summary
from . import listings_intake
from . import photo_condition
from . import runlog

# The photo-adjusted figure stays off the cards for now. It passed its blind test narrowly (and not without the homes
# under $100k), most of its shift is the fit's level and price slope rather than the photos, and its own range is
# untested. Turn on only after a pre-registered test on fresh homes.
SHOW_PHOTO_ESTIMATE = False
# The written headline (listing_summary's headline pass) goes on the cards: on since 2026-12-14 by the owner's
# decision after the v5 stress test. A listing with no written headline shows the site's plain one built from fields.
SHOW_HEADLINE = True
from .listing_analysis import AreaIndex, _publishable, infer_type, normalize_address, staging_label_text
from .schema import MULTI, ROLL_PRICE, SINGLE


def _why(exc):
    """An exception for the public log: its class and the run log's code (engine/runlog.py), never its message,
    which can quote a request URL, an address or a server's answer."""
    return f"{type(exc).__name__}, {runlog.code(*runlog.classify(exc))}"


CITY_IDS = ("philadelphia", "nyc", "chicago", "san-francisco", "alameda", "norfolk")
# Places with no per-home city records yet (no price model): their listings are placed and pinned from the recorded
# sales in the store (StorePlaces), and San Francisco's by its official neighbourhood outlines as well (Norfolk's
# listings with a pin are placed by its Planning District outlines, its cities.py "boundaries").
STORE_PLACED = ("san-francisco", "alameda", "norfolk")
OUTLINE_LOCATED = ("san-francisco",)
PARTS_SHOWN = 8               # model contributions kept per card; the rest are summed into "Other features"
CONDO_TYPES = {"Condo", "Co-op"}   # the house model is fitted without them; condos have their own rule (condos.py)
CONDO = "Condo"
# Publisher types that are not homes: such a listing gets no card. Matched whole on the type lowercased, "&" read as
# "and", punctuation as spaces (non_home). Some sources already skip these when they read a page; this catches the
# rest, from any source. Not here, on purpose (the owner has not decided): mobile homes ("Manufactured In Park"),
# "Other", and listings with no type; they keep their cards.
NON_HOME_TYPES = frozenset({
    "commercial",
    "land", "lots and land", "lot and land", "vacant land", "lot", "lots",
    "boat slip", "boat slips", "boatslip", "boatslips",
    "parking", "parking space", "parking spaces", "garage space", "garage spaces",
    "storage",
})
ATYPICAL_RATIO = 2.0          # asking over this multiple of the estimate: the home is not what the estimate describes
MIN_SHOWN = 100_000           # under this estimate the model misses more: the estimate is rough
NEEDED = ("Floor area", "Age at sale")   # without these the model's "not recorded" terms swing the estimate wildly
                              # (x7 for no floor area, x0.27 for no year built): no estimate at all
MISMATCH_SQFT = 1.25          # listing and city record floor areas further apart than this ratio disagree
MISMATCH_FIELDS = ("beds", "sqft", "type")   # a disagreement here makes the estimate rough (baths are shown only)
CONDO_MISMATCH = {"beds", "sqft"}   # a condo's: its type is the city's (the unit matched in full), whatever the listing
                                    # prints ("Townhouse" for every condo on one publisher); shown, never made rough
RANGE_HELD_MIN = 75.0         # a rating's homes get a plain estimate only if the range held this share (%) of them on
                              # the model's confirmation sales (when it has 50+ of them); otherwise it is rough
ROUGH_RANGE_MIN = 65.0        # a rough estimate keeps its range only if the range held this share (%) of such homes on
                              # the confirmation sales; a group the test cannot measure gets no range
ROUGH = {                     # why an estimate is rough, after "Rough estimate: "
    "cheap": "under $100k, where estimates miss more",
    "pooled": "too few sales in this area",
    "mismatch": "listing and city record differ",
    "rating": "{rating}",
    "untested": "untested at this price",
}
NO_ESTIMATE = {               # why a card has no estimate, one short plain line
    "price": "No price listed",
    "city": "No estimates in this city yet",
    "area": "Not placed in a neighborhood",
    "condo": "Condos are not estimated",
    "condo_no_unit": "Listing gives no unit number",
    "not_condo": "City record is not a condo unit",
    "condo_low": "Condo estimate would fall below our tested range",
    "condo_value": "No city value for this condo unit",
    "condo_stale": "Condo sales data too old to estimate",
    "condo_few": "Too few recent condo sales to estimate",
    "no_address": "Listing gives no street address",
    "no_parcel": "No city property record for this address",
    "no_unit": "No city property record for this unit",
    "span": "City record covers a larger lot",
    "no_record": "Could not match this address to city records",
    "several": "Several city records at this address",
    "record_condo": "City record lists it as a condo",
    "not_home": "City record lists another kind of property",
    "no_type": "City record has no home type",
    "no_size": "City record has no size or year built",
    "atypical": "Likely renovated or unusual for its city record",
}
PPSF_PLAUSIBLE = (1 / 3, 3.0)  # asking $/sq ft outside this multiple of the area's: the floor area is likely wrong
RESALE_YEARS = 3              # a recorded sale this recent, well under the asking price, suggests work since
RESALE_RATIO = 1.5

DESCRIPTION_DAYS = 30         # a listing's facts are published until its list date is this old (photo crops: same)
# Takedowns: one listing URL or publisher name per line ("#" comments). Listed homes get no facts from their text.
DESCRIPTION_REMOVALS = Path(__file__).with_name("description-removals.txt")
# Places whose recorded sale prices are inferred from the assessor's roll, not recorded (schema.ROLL_PRICE): never shown
# as a last sale, also not from the tagger's match when there is no store to tell.
INFERRED_SALE_PRICES = ("san-francisco",)
# Places whose last sales come from the store alone: a listing with none gets the reason (last_sales.StoreReasons)
STORE_REASONED = ("alameda", "norfolk")
SUMMARY_DIR = "listing-analysis"
FACTS_SHOWN = 8               # facts in the panel; more only when the extra ones are problems or sale terms   # under the store: <store>/listing-analysis/summaries/<city>.json (listing_summary)

SIGNAL_ITEMS = {   # description signal -> (+1 plus, -1 minus, 0 tag only), short text
    "renovated": (1, "Renovated"), "new_construction": (1, "New construction"), "new_roof": (1, "New roof"),
    "new_systems": (1, "New systems"), "updated_kitchen": (1, "Updated kitchen"), "updated_bath": (1, "Updated bath"),
    "tax_abatement": (1, "Tax abatement"), "vacant_delivery": (0, "Delivered vacant"),
    "as_is": (-1, "Sold as-is"), "needs_work": (-1, "Needs work"), "disclosed_damage": (-1, "Damage disclosed"),
    "investor_special": (-1, "Investor special"), "cash_only": (-1, "Cash only"),
    "financing_limited": (-1, "Financing limits"), "no_repairs_or_inspections": (-1, "No seller repairs"),
    "distressed_sale": (-1, "Short sale / REO / auction"),
    "estate_sale": (0, "Estate sale"), "motivated_seller": (0, "Motivated seller"), "price_reduced": (0, "Price reduced"),
    "tenant_occupied": (0, "Tenant-occupied"), "income_property": (0, "Income property"),
    "development_opportunity": (0, "Development"), "coming_soon_or_off_market": (0, "Coming soon"),
}
DEFECTS = {   # finding type -> what the photo shows, stated plainly, good or bad: no inferred cause, diagnosis or verdict
    "water_stain_ceiling": "Stain on ceiling", "water_stain_wall": "Stain on wall", "visible_mould": "Mould-like spots",
    "peeling_paint": "Peeling paint", "damaged_flooring": "Damaged floor", "damaged_ceiling_or_drywall": "Damaged ceiling or wall",
    "missing_kitchen_or_bath_fixtures": "Missing fixtures", "broken_windows_or_doors": "Broken window or door",
    "exposed_wiring": "Exposed wiring", "pest_signs": "Droppings, nests or insects", "fire_or_smoke_damage": "Charring or smoke marks",
    "roof_damage": "Roof damage", "structural_cracks": "Visible crack", "debris_or_cleanout_needed": "Debris",
    "other_damage": "Other damage",
}


def read_json(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, separators=(",", ":"), allow_nan=False)
    os.chmod(tmp.name, 0o644)   # a temporary file is private by default; the site serves this one
    os.replace(tmp.name, path)


def _num(v):
    return v if type(v) in (int, float) and math.isfinite(v) else None


def _km(lat1, lon1, lat2, lon2):
    return math.hypot(lat1 - lat2, (lon1 - lon2) * math.cos(math.radians(lat1))) * 111.2


def _float(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


PIN_REACH = 1.0   # degrees from the place's centre; every real pin sits within about 0.4 (Alameda County's corners)


def publisher_position(row, city=None):
    """(lat, lon) the publisher gave, or (None, None). With `city`, a point more than PIN_REACH degrees from the
    place's centre (a publisher once geocoded a San Francisco street to Australia) is treated as not given."""
    lat, lon = _num(row.get("lat")), _num(row.get("lon"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    center = (CITY_CFG.get(city) or {}).get("center") if city else None
    if center and (abs(lat - center[0]) > PIN_REACH or abs(lon - center[1]) > PIN_REACH):
        return None, None
    return lat, lon


def _listing_zip(row):
    return (row.get("zip") or (normalize_address(row.get("address"), "") or (None,) * 4)[3] or "")[:5]


def sale_position(sale, zip_code, bounds):
    """(lat, lon) of a matched recorded sale, when it has one inside `bounds` and the same ZIP as the listing."""
    if not sale or not bounds:
        return None
    lat, lon = _float(sale.get("lat")), _float(sale.get("lon"))
    if lat is None or lon is None or not (bounds[0] <= lat <= bounds[1] and bounds[2] <= lon <= bounds[3]):
        return None
    if zip_code and (sale.get("zip") or "")[:5] and sale["zip"][:5] != zip_code:
        return None
    return lat, lon


def fallback_position(row, sale, ctx):
    """A pin for a listing whose publisher gave no coordinates, best first: the matched recorded sale's position
    ("sale"), then the parcel at the address in the city's property file ("parcel"). (lat, lon, source) or Nones."""
    bounds = ctx.get("bounds")
    if not bounds:
        return None, None, None
    zip_code = _listing_zip(row)
    pos = sale_position(sale, zip_code, bounds)
    if pos:
        return pos[0], pos[1], "sale"
    pos = ctx["addresses"].position(row.get("address"), zip_code, bounds) if ctx.get("addresses") else None
    if pos:
        return pos[0], pos[1], "parcel"
    return None, None, None


def non_home(row):
    """True when the publisher's type names something other than a home (NON_HOME_TYPES)."""
    kind = re.sub(r"[^a-z0-9]+", " ", str(row.get("type") or "").lower().replace("&", " and ")).strip()
    return kind in NON_HOME_TYPES


def _round_to(v, step):
    return int(round(v / step) * step)


def nice(v):
    """Round an estimate to a sensible step, so it never reads as more precise than it is."""
    return _round_to(v, 1000 if v < 100_000 else 5000 if v < 1_000_000 else 25_000)


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------------------- the price model for one parcel

class ParcelIndex:
    """Recorded sales by normalised address, so a listing can be matched to its parcel and property record."""

    def __init__(self, store, city):
        from .characteristics import CITIES, lookup_name
        self.cfg = CITIES.get(city)
        self.city = city
        self.by_address = {}
        self.by_parcel = {}       # parcel -> its latest stored sale (for a parcel found by AddressRecords instead)
        self.lookup = store.read_lookup(lookup_name(city)) if self.cfg else {}
        if not self.lookup:
            return
        for row in store.iter_rows(city):
            if row.get("parcel") in self.lookup and (row["parcel"] not in self.by_parcel
                                                     or row["date"] > self.by_parcel[row["parcel"]]["date"]):
                self.by_parcel[row["parcel"]] = row
            key = normalize_address(row.get("address"), city)
            if not key or not row.get("parcel") or row["parcel"] not in self.lookup:
                continue
            seen = self.by_address.setdefault(key[:3], {})
            if row["parcel"] not in seen or row["date"] > seen[row["parcel"]]["date"]:
                seen[row["parcel"]] = row

    def match(self, address, zip_code=None, point=None):
        """(sale row, property record) when the address names exactly one parcel; else (None, None). With the
        publisher's coordinates (`point`), a parcel whose recorded sale has a position further than MATCH_NEAR_KM
        from them is not the listing's (a flipped direction names another real home); no position: no check."""
        key = normalize_address(address, self.city)
        if not key or not self.by_address:
            return None, None
        hits = self.by_address.get(key[:3]) or {}
        zip_code = (zip_code or key[3] or "")[:5]
        if len(hits) > 1 and zip_code:
            hits = {p: r for p, r in hits.items() if (r.get("zip") or "")[:5] == zip_code}
        if len(hits) != 1:
            return None, None
        row = next(iter(hits.values()))
        if _far({"lat": _float(row.get("lat")), "lon": _float(row.get("lon"))}, point):
            return None, None
        return row, self.lookup[row["parcel"]]


def _to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def model_features(cfg, sale, record, today):
    """The model's inputs for a home priced today: today's age, the current property record.

    From the sale row the features read only the home type and, where the record has none, floor area, year built and
    bedrooms. In Philadelphia those three are the same OPA fields the record holds (the sale harvest joins
    opa_properties_public), so a home with no recorded sale (sale=None) is priced from its record alone, with the type
    from its OPA category (record["type"], set by AddressRecords). None when the home type is unknown."""
    src = sale or {}
    home_type = src.get("type") or (record or {}).get("type")
    if not home_type:
        return None
    sale = {"date": today, "type": home_type, "sqft": _to_int(src.get("sqft")),
            "yb": _to_int(src.get("year_built")), "beds": _to_int(src.get("beds"))}
    return cfg["features"](sale, record)


ADDRESS_REFRESH_DAYS = 30      # a cached address lookup (found or not) is asked again after this many days
ADDRESS_CACHE_VERSION = 4      # 2: parcels carry their position and every category; 4: "near" holds the second try's
                               # answer by ZIP. An older entry is asked again
PIN_SPREAD_KM = 0.15           # parcels at one street address further apart than this give no pin (which one?)
MATCH_NEAR_KM = 0.1            # a parcel matched by the second try, or in another ZIP, must lie this close to the
                               # publisher's coordinates when it gives some (the 22 real second-try matches: <25 m)


def address_cache_path(store, city):
    root = getattr(store, "root", None)
    return Path(root, "_lookups", f"{city}_address_records.json") if root else None


def _near_entry(n):
    """A cached second-try answer, or None when it is not one."""
    return (n if isinstance(n, dict) and isinstance(n.get("parcels"), list) and isinstance(n.get("rival"), bool)
            and isinstance(n.get("street"), bool) else None)


def _far(p, point):
    """True when the publisher's coordinates and the parcel's position are both known and further apart than
    MATCH_NEAR_KM (an exact match is checked only then; with either missing it stands)."""
    return (point is not None and type(p.get("lat")) is float and type(p.get("lon")) is float
            and _km(point[0], point[1], p["lat"], p["lon"]) > MATCH_NEAR_KM)


def _close(p, point):
    """True when no coordinates are given, or the parcel has a position within MATCH_NEAR_KM of them."""
    if point is None:
        return True
    return (type(p.get("lat")) is float and type(p.get("lon")) is float
            and _km(point[0], point[1], p["lat"], p["lon"]) <= MATCH_NEAR_KM)


class AddressRecords:
    """Property records by street address, for listings whose address matches no recorded sale (a home that has not
    sold within the stored sales), and parcel positions, for listings whose publisher gave no coordinates. One batched
    query per ~100 new addresses; answers, including "no such parcel", are cached in the store for
    ADDRESS_REFRESH_DAYS. A failed lookup is logged once and the cards are built without it.

    An address the exact query does not find in the listing's ZIP gets a second try where the city has one
    (characteristics.phl_near_lookup): the same house number and street name in that ZIP, whatever direction or
    suffix the publisher printed, kept only when nothing else in the ZIP could be the home. Its answer is cached in the
    entry's "near", by ZIP: {"parcels", "rival" (something in the ZIP could be the home), "street" (the listing's
    street, as printed, exists in the ZIP)}. The second try's parcels are used only when the exact query found no
    parcel at all; "rival" and "street" also decide whether an exact parcel in another ZIP is the listing's."""

    def __init__(self, store, city, client, today, log=print):
        from .characteristics import CITIES
        self.city, self.client, self.today, self.log = city, client, today, log
        self.spec = (CITIES.get(city) or {}).get("by_address")
        self.path = address_cache_path(store, city)
        self.entries = {}          # normalised street address "1214 S 21 ST" -> {"v", "fetched": date, "parcels": [...],
                                   # "near": {zip: second-try answer} (when asked)}
        self.index = {}            # normalize_address key[:3] -> {parcel: entry}, single and multi family parcels
        self.points = {}           # street address -> [(unit, parcel)] for every parcel with a position
        self.near_index = {}       # (key[:3], zip) -> {parcel: entry}, from the second try
        self.near_points = {}      # (street address, zip) -> [(unit, parcel)], from the second try
        cached = read_json(self.path) if self.path else None
        oldest = (datetime.fromisoformat(today).date() - timedelta(days=ADDRESS_REFRESH_DAYS)).isoformat()
        for street, e in ((cached or {}).get("addresses") or {}).items():
            if (isinstance(e, dict) and e.get("v") == ADDRESS_CACHE_VERSION and isinstance(e.get("parcels"), list)
                    and str(e.get("fetched") or "") >= oldest):
                near = {z: n for z, n in (e.get("near") or {}).items() if _near_entry(n)} if isinstance(e.get("near"), dict) else {}
                e.pop("near", None)
                if near:
                    e["near"] = near
                self.entries[street] = e
        self.fetched = 0

    @staticmethod
    def street(key):
        return f"{key[0]} {key[1]}"

    def _parcel_key(self, p):
        """A parcel's normalize_address key, its unit printed as a listing's is ("#0601E" -> "601E"); None when its
        location does not normalise."""
        return normalize_address(str(p.get("location") or "") + (f" #{p['unit']}" if p.get("unit") else ""), self.city)

    def prepare(self, addresses):
        """Look up every address not answered in the cache (as few queries as practical), then index the answers.
        `addresses`: street addresses, or (address, ZIP) pairs (the ZIP the listing gives beside its address)."""
        if not self.spec:
            return self
        wanted, asks = {}, []
        for item in addresses:
            address, zip_code = item if isinstance(item, tuple) else (item, None)
            key = normalize_address(address, self.city)
            loc = self.spec["location"](key) if key else None
            if not loc:
                continue
            if self.street(key) not in self.entries:
                wanted.setdefault(loc, self.street(key))
            zip_code = str(zip_code or key[3] or "")[:5]
            ask = (self.spec["near_ask"](key, address)
                   if self.spec.get("near_ask") and re.fullmatch(r"[0-9]{5}", zip_code) else None)
            if ask:
                asks.append((self.street(key), zip_code, ask))
        locs = sorted(wanted) if self.client is not None else []
        chunk = self.spec.get("chunk") or 100
        asked = 0
        try:
            for i in range(0, len(locs), chunk):
                part = locs[i:i + chunk]
                found = {}
                for p in self.spec["fetch"](self.client, part):
                    found.setdefault(p["location"], []).append(p)
                for loc in part:          # an address with no parcel is cached as such
                    self.entries[wanted[loc]] = {"v": ADDRESS_CACHE_VERSION, "fetched": self.today,
                                                 "parcels": found.get(loc, [])}
                self.fetched += len(part)
            asked = self._near(asks)
        except Exception as exc:   # noqa: BLE001  the cards never depend on this lookup
            self.log(f"{self.city}: property records by address not looked up for "
                     f"{max(len(locs) - self.fetched, 0) or 'some'} listings "
                     f"({_why(exc)}); they keep the area comparison")
            asked = asked or self._asked
        if (self.fetched or asked) and self.path:
            try:
                write_json(self.path, {"about": "OPA property records and parcel positions by street address for "
                                                "current listings "
                                                "(engine/listing_cards.py AddressRecords); refreshed after "
                                                f"{ADDRESS_REFRESH_DAYS} days", "addresses": self.entries})
            except OSError as exc:
                self.log(f"{self.city}: address lookups not cached ({_why(exc)})")
        for street, e in self.entries.items():
            for p in e["parcels"]:
                if not isinstance(p, dict) or not p.get("p"):
                    continue
                key = self._parcel_key(p)
                if not key or self.street(key) != street:
                    continue
                if type(p.get("lat")) is float and type(p.get("lon")) is float:
                    self.points.setdefault(street, []).append((key[2], p))
                if isinstance(p.get("rec"), dict):        # single and multi family: a record the model can price
                    self.index.setdefault(key[:3], {})[p["p"]] = p
            number, _, name = street.partition(" ")
            for zip_code, n in (e.get("near") or {}).items():
                for p in n["parcels"]:
                    if not isinstance(p, dict) or not p.get("p") or (p.get("zip") or "")[:5] != zip_code:
                        continue
                    key = self._parcel_key(p)
                    if not key:
                        continue
                    if type(p.get("lat")) is float and type(p.get("lon")) is float:
                        self.near_points.setdefault((street, zip_code), []).append((key[2], p))
                    if isinstance(p.get("rec"), dict):
                        self.near_index.setdefault(((number, name, key[2]), zip_code), {})[p["p"]] = p
        return self

    _asked = 0

    def _near(self, asks):
        """The second try for every address whose exact answer has no parcel in the listing's ZIP and whose ZIP was not
        tried yet; returns how many were answered. Raises like the fetch functions (prepare logs it); a chunk is
        cached only when all its queries were answered."""
        if self.client is None or not self.spec.get("near"):
            return 0
        todo, seen = [], set()
        for street, zip_code, ask in asks:
            e = self.entries.get(street)
            if (not e or (street, zip_code) in seen or zip_code in (e.get("near") or {})
                    or any(isinstance(p, dict) and (p.get("zip") or "")[:5] == zip_code for p in e["parcels"])):
                continue
            seen.add((street, zip_code))
            todo.append((street, zip_code, ask))
        chunk = self.spec.get("near_chunk") or 40
        self._asked = 0
        for i in range(0, len(todo), chunk):
            part = todo[i:i + chunk]
            answers = self.spec["near"](self.client, [(a, z) for _, z, a in part])
            for (street, zip_code, _), n in zip(part, answers):
                self.entries[street].setdefault("near", {})[zip_code] = n
            self._asked += len(part)
        return self._asked

    def _near_info(self, street, zip_code):
        return _near_entry(((self.entries.get(street) or {}).get("near") or {}).get(zip_code))

    def _cross_ok(self, street, zip_code, parcels, point):
        """An exact parcel whose ZIP is not the listing's is the listing's home only when the listing's street, as
        printed, also runs through the listing's ZIP (the address sits near a ZIP line), nothing in the listing's ZIP
        could be the home, and it lies near the publisher's coordinates when there are some. 252 GATES ST (19128 to
        the city, 19127 to a publisher; Gates St runs through both) passes; "1317 N 22nd St, 19146" does not: N 22nd
        St is not in 19146, and 1317 S 22ND ST is."""
        n = self._near_info(street, zip_code)
        return bool(n) and not n["rival"] and n["street"] and all(_close(p, point) for p in parcels)

    def _pick(self, key, zip_code, point=None):
        """The single and multi family parcels a key names (a dict by parcel): the exact answer (the listing's ZIP
        chooses among several; one in another ZIP must pass _cross_ok), else, when the exact query found no parcel at
        all, the second try's (every one near the publisher's coordinates, when it gives some)."""
        street = self.street(key)
        hits = self.index.get(key[:3]) or {}
        if len(hits) > 1 and zip_code:
            hits = {p: e for p, e in hits.items() if (e.get("zip") or "")[:5] == zip_code}
        if len(hits) == 1 and zip_code:
            p = next(iter(hits.values()))
            if (p.get("zip") or "")[:5] not in ("", zip_code) and not self._cross_ok(street, zip_code, [p], point):
                return {}
        if any(_far(p, point) for p in hits.values()):
            return {}                  # an exact parcel far from the publisher's coordinates is another home
        if hits or not zip_code or (self.entries.get(street) or {}).get("parcels"):
            return hits
        hits = self.near_index.get((key[:3], zip_code)) or {}
        return hits if all(_close(p, point) for p in hits.values()) else {}

    def position(self, address, zip_code=None, bounds=None):
        """(lat, lon) of the parcel at a listing's address, or None. The listing's unit picks its own parcel when there
        is one; otherwise every parcel at the street address (a condo building's units, say) must lie within
        PIN_SPREAD_KM of each other, and their centre is used. A parcel in another ZIP than the listing's, or outside
        `bounds` (south, north, west, east), is never used. Any category: a position is only a pin, never an estimate.
        The second try's parcels are used when the exact query found no parcel."""
        key = normalize_address(address, self.city)
        if not key:
            return None
        zip_code = (zip_code or key[3] or "")[:5]

        def usable(points):
            return [(unit, p) for unit, p in points or []
                    if not (zip_code and p.get("zip") and p["zip"][:5] != zip_code)
                    and (not bounds or (bounds[0] <= p["lat"] <= bounds[1] and bounds[2] <= p["lon"] <= bounds[3]))]
        hits = usable(self.points.get(self.street(key)))
        if not hits and zip_code and not (self.entries.get(self.street(key)) or {}).get("parcels"):
            hits = usable(self.near_points.get((self.street(key), zip_code)))
        own = [h for h in hits if key[2] and h[0] == key[2]]
        pts = [(p["lat"], p["lon"]) for _, p in own or hits]
        if not pts:
            return None
        lat, lon = sum(a for a, _ in pts) / len(pts), sum(b for _, b in pts) / len(pts)
        if any(_km(lat, lon, a, b) > PIN_SPREAD_KM for a, b in pts):
            return None
        return lat, lon

    def match(self, address, zip_code=None, parcels=None, point=None):
        """(sale row or None, property record) when the address names exactly one parcel (see _pick; `point` is the
        publisher's (lat, lon), when it gives one) and that parcel is a single or multi family home, not a condo (the
        model is fitted without condos), and not a "span" (a range of house numbers the listing did not give, 2342-44
        for "2342": it may hold more than the listed home); else (None, None). A parcel with a stored sale and
        property record is returned as ParcelIndex would; any other carries its record and OPA home type."""
        key = normalize_address(address, self.city)
        if not key:
            return None, None
        hits = self._pick(key, (zip_code or key[3] or "")[:5], point)
        if len(hits) != 1:
            return None, None
        p = next(iter(hits.values()))
        if p.get("type") not in (SINGLE, MULTI) or p.get("span"):
            return None, None
        if parcels is not None and p["p"] in parcels.by_parcel:
            sale = parcels.by_parcel[p["p"]]
            if _far({"lat": _float(sale.get("lat")), "lon": _float(sale.get("lon"))}, point):
                return None, None
            return sale, parcels.lookup[sale["parcel"]]
        return None, {**p["rec"], "type": p["type"]}

    def why_not(self, address, zip_code=None, point=None):
        """Why match() found no record the model can price, as a NO_ESTIMATE key:
        "no_address"    no house number in the listing's address;
        "no_parcel"     the lookups answered, the listing's street runs through its ZIP, and nothing there is at
                        that number (nor a range holding it);
        "no_unit"       the listing names a unit the building's records do not have;
        "several"       several parcels and nothing to choose between them (no ZIP, or units and no unit given);
        "span"          the one parcel is a range of house numbers the listing did not give (2342-44 for "2342");
        "record_condo" / "not_home"  the parcels at the address are condos, or another kind of property;
        "no_record"     anything else: not looked up, the lookup failed, far from the publisher's coordinates, a
                        rival street or side of the street, a parcel in another ZIP..."""
        key = normalize_address(address, self.city)
        if not key:
            return "no_address"
        zip_code = (zip_code or key[3] or "")[:5]
        hits = self._pick(key, zip_code, point)
        if len(hits) > 1:
            return "several"
        if hits:     # one parcel: a condo, or a home under a range of numbers the listing did not give
            p = next(iter(hits.values()))
            return "record_condo" if p.get("type") == "Condo" else "span" if p.get("span") else "no_record"
        parcels, why = self._candidates(key, zip_code, point)
        if not parcels:
            return why
        units = {(self._parcel_key(p) or ("", "", ""))[2] for p in parcels}
        own = [p for p in parcels if key[2] and (self._parcel_key(p) or ("", "", ""))[2] == key[2]]
        types = {p.get("type") for p in own or parcels}
        if types == {"Condo"}:
            return "record_condo"
        if not types & {SINGLE, MULTI}:
            return "not_home"
        if key[2] and not own:
            return "no_unit"
        if not key[2] and len(units - {""}) > 1:
            return "several"
        if all(p.get("span") for p in own or parcels):
            return "span"
        return "no_record"

    def _candidates(self, key, zip_code, point):
        """Every parcel at the listing's street address that could be its home, whichever its category (the exact
        answer in the listing's ZIP, or in another ZIP when _cross_ok allows it, else the second try's), none far
        from the publisher's coordinates: (parcels, NO_ESTIMATE key when there are none)."""
        street = self.street(key)
        entry = self.entries.get(street) or {}
        exact = [p for p in entry.get("parcels") or [] if isinstance(p, dict) and not _far(p, point)]
        parcels = [p for p in exact if not zip_code or (p.get("zip") or "")[:5] in ("", zip_code)]
        near = None
        if not parcels and exact:
            parcels = exact if self._cross_ok(street, zip_code, exact, point) else []
        elif not exact and zip_code:
            near = self._near_info(street, zip_code)
            parcels = (near or {}).get("parcels") or []
            parcels = parcels if all(_close(p, point) for p in parcels) else []
        if parcels:
            return parcels, None
        return [], ("no_parcel" if near and not near["parcels"] and not near["rival"] and near["street"]
                    and not near.get("similar", True) and not entry.get("parcels") else "no_record")

    def condo_match(self, address, zip_code=None, point=None, units=None):
        """(parcel, None) when a condo listing's street address AND unit name exactly one parcel and that parcel is a
        condo unit record (in `units`, the harvested condo units); else (None, NO_ESTIMATE key). The unit must match
        in full (normalize_address: "#0601-E" and "601E" are the same unit; "36-2103" is not "2103"); a listing with
        no unit is never given one and never priced ("condo_no_unit"). The same rules as match() choose the parcel (_pick: the listing's ZIP, an exact
        parcel in another ZIP only when _cross_ok allows it, the second try only when the exact query found nothing,
        MATCH_NEAR_KM from the publisher's coordinates), except that a building's range of house numbers ("101-11
        ARCH ST" for "101 Arch St #2I") is accepted: the unit, not the number, names the home."""
        key = normalize_address(address, self.city)
        if not key:
            return None, "no_address"
        zip_code = (zip_code or key[3] or "")[:5]
        hits = self._pick(key, zip_code, point)
        if len(hits) > 1:
            return None, "several"
        if not key[2]:            # never priced without a unit (the test held only 3 sales of unit-less records)
            return None, "condo_no_unit"
        if hits:                  # the unit matched in full
            p = next(iter(hits.values()))
            return (p, None) if units is not None and p.get("p") in units else (None, "not_condo")
        parcels, why = self._candidates(key, zip_code, point)
        if not parcels:
            return None, why
        own = [p for p in parcels if (self._parcel_key(p) or ("", "", ""))[2] == key[2]]
        if not own:
            return None, "no_unit"
        if len(own) > 1:
            return None, "several"
        return None, "not_condo" if own[0].get("type") not in (None, CONDO) else "no_record"


def _driver_text(name, level, pct, features, predictor):
    """A few words for one model driver: "Bigger than typical", "Small lot", "Finished basement"."""
    up = pct > 0
    if name in ("Floor area", "Lot size"):
        if features.get(name) is None:
            return f"{name} not recorded"
        if name == "Floor area":
            return "Bigger than typical" if up else "Smaller than typical"
        return "Big lot" if up else "Small lot"
    if level is None:
        return f"{name} not recorded"
    special = {
        ("Basement", "Full, finished"): "Finished basement", ("Basement", "Partial"): "Partial basement",
        ("Central air", "Yes"): "Central air", ("Central air", "No"): "No central air",
        ("Fireplace", "Yes"): "Fireplace", ("Home type", "Multi-family"): "Multi-family",
        ("Building form", "Apartments"): "Apartment building",
    }
    if (name, level) in special:
        return special[(name, level)]
    if name == "Garage":
        return "No garage" if level == "None" else "Garage"
    if name in ("Interior condition", "Exterior condition"):
        return f"{name.split()[0]}: {level.lower()}"
    if name == "Quality grade":
        return f"Quality grade {level}"
    if name == "Age at sale":
        return "Built " + level.replace(" yrs", "").replace("Under ", "<").replace("+", "+") + " yrs ago"
    if name == "Building form":
        return f"{level} home"
    if name in ("Bedrooms", "Bathrooms", "Stories"):
        return f"{level} {name.lower()}" if level != "1" else f"1 {name.lower()[:-1]}"
    if name == "View":
        return f"{level} view"
    return f"{name}: {level}"


def band_error(predictor, method, value):
    """The method's typical (median absolute) backtest error in % for the price band of `value`, else overall."""
    for lo, hi, label in predictor.get("bands") or []:
        if lo <= value < hi:
            for b in predictor.get("errorByBand") or []:
                if b.get("label") == label and (b.get(method) or {}).get("mdape") is not None:
                    return b[method]["mdape"], label
    overall = ((predictor.get("error") or {}).get(method) or {}).get("mdape")
    return overall, None


def sale_range(predictor, value):
    """(low ratio, high ratio, held % on the confirmation sales) of the "8 in 10 similar homes sold between" range for
    an estimate of `value` (engine/model.py sale_ranges, by band of the estimate), or None."""
    for b in ((predictor.get("saleRanges") or {}).get("bands") or []):
        if b["min"] <= value < b["max"]:
            return b["low"], b["high"], b.get("confirmHeld")
    return None


def rating_held(predictor, rating):
    """Share (%) of the confirmation sales with this interior rating that fell inside their range, or None."""
    x = ((predictor.get("saleRanges") or {}).get("confirmByInterior") or {}).get(rating) or {}
    return x.get("held") if (x.get("n") or 0) >= 50 else None


def record_vs_listing(facts, features, home_type):
    """The listing's own beds, baths, size and type against the city record the estimate is built from. Returns
    {"listing": {...}, "record": {...}, "differ": [fields]}; "differ" is empty when they agree (or cannot be compared).
    Baths: they agree within half a bath (a listing's 1.5 against a record of 1 or 2: the record leaves out half
    baths); a full bath apart (2 listed against 1 recorded) differs. The record's "3+" agrees with any 3 or more."""
    rec_sqft = round(math.exp(features["Floor area"])) if features.get("Floor area") is not None else None
    rec = {"beds": features.get("Bedrooms"), "baths": features.get("Bathrooms"), "sqft": rec_sqft,
           "type": features.get("Home type")}
    lst = {"beds": facts.get("beds"), "baths": facts.get("baths"), "sqft": facts.get("sqft"), "type": home_type}
    differ = []
    if lst["beds"] and rec["beds"]:
        n = int(lst["beds"])
        if n >= 1 and ("5+" if n >= 5 else str(n)) != rec["beds"]:
            differ.append("beds")
    if lst["baths"] and rec["baths"] and lst["baths"] >= 1:
        b = lst["baths"]
        top = rec["baths"] == "3+"                       # the record's top level: any listed count of 3 or more agrees
        r = 3 if top else float(rec["baths"])
        if not (top and b >= 3) and abs(b - r) > 0.5:
            differ.append("baths")
    if lst["sqft"] and rec_sqft and abs(math.log(lst["sqft"] / rec_sqft)) > math.log(MISMATCH_SQFT):
        differ.append("sqft")
    # a condo listing against a house record (Norfolk's model prices condos; Philadelphia's never reaches here with one)
    if lst["type"] in (SINGLE, MULTI, CONDO) and rec["type"] and lst["type"] != rec["type"]:
        differ.append("type")
    return {"listing": {k: v for k, v in lst.items() if v is not None},
            "record": {k: v for k, v in rec.items() if v is not None}, "differ": differ}


def model_estimate(predictor, features, area_key, area_name):
    """The model's estimate for one home, with each driver's contribution in %. None if the inputs are unusable.

    log price = intercept + market level + neighbourhood + sum of driver terms. The parts are given against a
    reference home (every driver at its reference level, floor and lot area at the city's typical size) in the
    sales-weighted average neighbourhood, so they multiply out to the estimate.

    None when floor area or year built is missing (NEEDED): the model's "not recorded" terms for them are not a fair
    stand-in for the home's real size and age."""
    if any(features.get(name) is None for name in NEEDED
           if name in (predictor.get("log") or {}) or name in (predictor.get("cat") or {})):
        return None
    terms = []
    for name, p in (predictor.get("log") or {}).items():
        v = features.get(name)
        b = p["beta"] * (v - p["centre"]) if v is not None else (p["missing"] or 0.0)
        terms.append((name, None, b))
    for name, p in (predictor.get("cat") or {}).items():
        level = features.get(name)
        b = p["levels"].get("Not recorded" if level is None else level, 0.0)
        terms.append((name, level, b))
    area = predictor["areas"].get(area_key, predictor.get("pooled") or 0.0) if area_key else None
    if area is None:
        return None
    base = predictor["intercept"] + predictor["level"]["effect"] + predictor["areaMean"]
    total = base + (area - predictor["areaMean"]) + sum(b for _, _, b in terms)
    value = math.exp(total)
    pct = lambda b: round((math.exp(b) - 1) * 100, 1)
    parts = [{"label": _driver_text(name, level, pct(b), features, predictor), "pct": pct(b), "driver": name,
              **({"notRecorded": True} if (level is None and name in (predictor.get("cat") or {})) or
                 (name in (predictor.get("log") or {}) and features.get(name) is None) else {})}
             for name, level, b in terms if abs(pct(b)) >= 0.5]
    parts.sort(key=lambda p: -abs(p["pct"]))
    rest = parts[PARTS_SHOWN:]
    parts = parts[:PARTS_SHOWN]
    if rest:
        parts.append({"label": f"{_plural(len(rest), 'other feature')}", "pct": pct(sum(math.log1p(p['pct'] / 100) for p in rest)),
                      "driver": "other"})
    hood = pct(area - predictor["areaMean"])
    return {"value": value, "base": math.exp(base), "area": {"label": "Neighborhood", "name": area_name, "pct": hood},
            "parts": parts}


# ---------------------------------------------------------------------------- one card

def signal_items(signals):
    """The description tags as card items. Only our own label (and a stated roof year) is published: never the
    listing's words that matched."""
    plus, minus, tags = [], [], []
    for name, quote in (signals or {}).items():
        quote = quote if isinstance(quote, str) else ""      # {tag: True} or a bare roof year: no phrase is kept
        sign, text = SIGNAL_ITEMS.get(name, (0, name.replace("_", " ")))
        year = re.search(r"\((\d{4})\)", quote or "") or re.search(r"\b(19[89]\d|20[0-4]\d)\b", quote or "")
        if name == "new_roof" and year:
            text += f" {year[1]}"
        item = {"text": text, "kind": "description"}
        (plus if sign > 0 else minus if sign < 0 else tags).append(item)
    return plus, minus, [t["text"] for t in tags]


CAPTIONS = {   # finding type -> (caption without an item, caption with one); 2-4 plain words, drawn on the crop
    "water_stain_ceiling": ("Ceiling stain", "{item} stain"), "water_stain_wall": ("Wall stain", "{item} stain"),
    "visible_mould": ("Mould-like spots", "Spots on {item}"), "peeling_paint": ("Peeling paint", "{item} peeling"),
    "damaged_flooring": ("Damaged floor", "{item} damaged"),
    "damaged_ceiling_or_drywall": ("Damaged ceiling", "{item} damaged"),
    "missing_kitchen_or_bath_fixtures": ("Missing fixture", "{item} missing"),
    "broken_windows_or_doors": ("Broken window", "{item} broken"), "exposed_wiring": ("Exposed wiring", "Exposed {item}"),
    "pest_signs": ("Droppings, nests or insects", "Droppings, nests or insects"), "fire_or_smoke_damage": ("Charring or soot", "{item} blackened"),
    "roof_damage": ("Roof damage", "{item} damaged"), "structural_cracks": ("Crack", "{item} crack"),
    "debris_or_cleanout_needed": ("Debris", "Debris"), "other_damage": ("Damage", "{item} damaged"),
}
# A finding whose tagging confidence (the model's own, the best of its detections) is under this is "low confidence"
# (listing_analysis.LOW_CONFIDENCE). It passed the same crop check as any other; the site hides it unless asked for.
LOW_CONFIDENCE = 0.6


def finding_caption(f):
    """Short caption for a crop, e.g. "Faucet missing", "Ceiling stain": 2-4 words, never the evidence sentence."""
    plain, with_item = CAPTIONS.get(f.get("type"), ("Finding", "Finding: {item}"))
    text = with_item.format(item=f["item"]) if f.get("item") else plain
    if len(text.split()) > 4:
        text = plain
    return text[:1].upper() + text[1:]


def _low(f):
    if "lowConfidence" in f:
        return bool(f["lowConfidence"])
    return type(f.get("confidence")) in (int, float) and f["confidence"] < LOW_CONFIDENCE


def clear_finding_count(photo):
    """Findings the photo reading is sure of (not ``_low``), counted as findingCount counts: one per room."""
    return sum(f.get("rooms") or 1 for f in (photo or {}).get("findings") or [] if not _low(f))


# ---- photo inconsistencies: what the photo reading saw that does not fit, never what it makes of it ----
# listing_analysis records, per photo it suspects, a short evidence phrase ("sofa casts no shadow on floor"). The site
# shows only the plain physical observation, as a finding (clear or low confidence like any other), with nothing that
# names, implies or judges editing. A clause is dropped when it uses one of these words (or quotes a printed label, or
# points at a photo by its code); a clause with no observed detail left (an impression such as "looks unnatural") is
# dropped; an item with nothing left is not shown. The seller's own label is a separate line (photo_summary).
INCONSISTENCY_BANNED = (
    r"virtual\w*", r"stag(?:ed|ing|e)", r"ai", r"a\.i\.", r"generat\w*", r"render\w*", r"cgi", r"computer\w*",
    r"digital\w*", r"alter\w*", r"edit\w*", r"photoshop\w*", r"manipulat\w*", r"composit\w*", r"synthetic\w*",
    r"artificial\w*", r"fake\w*", r"mock-?ups?", r"3d", r"replac\w*", r"insert\w*", r"add(?:ed|s|ing)?", r"plac(?:ed|ing)",
    r"past(?:ed|e|ing)", r"clon\w*", r"retouch\w*", r"enhanc\w*", r"doctor\w*", r"tamper\w*", r"styled", r"look\w*",
    r"appear\w*", r"seem\w*", r"likely", r"probabl\w*", r"possibl\w*", r"suspect\w*", r"suggest\w*", r"too perfect",
    r"unnatural\w*", r"unreal\w*", r"not a photo\w*", r"not real", r"illustrat\w*", r"paint(?:ed|ing)",
    r"watercolou?r\w*", r"watermark\w*", r"label\w*", r"logo\w*", r"printed", r"reads?", r"says?", r"sparkle\w*",
    r"\w*-like", r"like", r"fabricat\w*", r"simulat\w*", r"montage")
_INCONSISTENCY_BANNED = re.compile(r"(?<![\w-])(?:" + "|".join(INCONSISTENCY_BANNED) + r")(?![\w])", re.I)
# an observed detail: light, shadow, sky, colour, a match or mismatch, a repeat, a distortion
_OBSERVED = re.compile(r"\b(?:shadow\w*|light\w*|glow\w*|sky|skies|dusk|sunset|saturat\w*|desaturat\w*|grayscale|greyscale|"
                       r"colou?r\w*|grading|tone\w*|uniform\w*|even\w*|match\w*|mismatch\w*|differ\w*|inconsistent|"
                       r"repeat\w*|identical|duplicat\w*|warp\w*|edges?|blur\w*|float\w*|reflect\w*|perspective|scale|"
                       r"textures?|empty|bare|vacant|clutter|wear|seams?|halos?|distort\w*|bent|curved|cut off|overlap\w*)\b", re.I)
_QUOTE = re.compile(r"['\"‘’“”]")
_PHOTO_CODE = re.compile(r"\b(?:photo|image)\s+\d+\b|\b[A-Z]{4}\b")
_PHOTO_REF = re.compile(r"\s+(in|from)\s+(?:photo\s+\d+|[A-Z]{4})\b")
_SAME_ROOM_CLAUSE = re.compile(r"\b(?:match\w*|same room)\b.*\b(?:empty|bare|vacant)\b", re.I)
SAME_ROOM = "Same room shown empty and furnished"
INCONSISTENCY_CAP = 100            # characters of one published line


def inconsistency_lines(evidence):
    """The plain observations in one evidence phrase, each a short line ("Sofa casts no shadow on floor"); [] when
    none is left. A clause saying a furnished photo matches an empty room becomes SAME_ROOM."""
    out = []
    for clause in re.split(r"\s*[;:]\s*|\s+[—–]\s+|\s+-\s+", evidence or ""):
        clause = _PHOTO_REF.sub(r" \1 another photo", re.sub(r"\s+", " ", clause).strip(" .,"))
        if not clause or _INCONSISTENCY_BANNED.search(clause) or _QUOTE.search(clause):
            continue
        if _SAME_ROOM_CLAUSE.search(clause):
            clause = SAME_ROOM
        elif _PHOTO_CODE.search(clause) or not _OBSERVED.search(clause) or len(clause) > INCONSISTENCY_CAP:
            continue
        if not _publishable(clause):
            continue
        clause = clause[:1].upper() + clause[1:]
        if clause not in out:
            out.append(clause)
    return out


# Only lines comparing two photos are kept from the older reading: a single-photo impression (sky, lighting, saturation,
# styling, grading) is not a photo inconsistency.
_CROSS_PHOTO = re.compile(r"\b(?:another photo|other photo|differs? from|same room)\b", re.I)
# The two crops of a difference pair, as captioned on the site.
PAIR_CAPTIONS = ("Photo A", "Photo B")
# Counting switch (owner's choice, 2026-12-07: "mix them in findings"): True (now) counts each clear photo
# inconsistency as a finding in "N findings in photos", the Findings tab's (N) and the "Findings in photos" filter; a
# low-confidence one is behind the low-confidence toggle and never counted, as for any finding. Either way it keeps
# the purple mark, its own group in the Findings tab, and never enters the condition score, the condition chip or the
# minus list (those read the damage findings only). False would count damage findings only.
INCONSISTENCIES_COUNT_AS_FINDINGS = True


def _pair_crops(d):
    """The crop pair of a difference, [{"src", "mark", "caption", "share"}], or [] (none, not exactly two, or a crop
    over listing_analysis.DIFF_CROP_MAX_SHARE of its photo: never published; photo_hold's guard checks "share")."""
    from .listing_analysis import DIFF_CROP_MAX_SHARE, DIFF_SHARE_SLACK
    crops, marks, shares = d.get("crops") or [], (d.get("marks") or []) + [None, None], d.get("shares") or []
    if len(crops) != 2 or not all(isinstance(c, str) and c for c in crops) or len(shares) != 2 or not all(
            type(x) in (int, float) and 0 < x <= DIFF_CROP_MAX_SHARE + DIFF_SHARE_SLACK for x in shares):
        return []
    return [{"src": c, "mark": m, "caption": cap, "share": x} for c, m, cap, x in zip(crops, marks, PAIR_CAPTIONS, shares)]


def photo_inconsistencies(photo):
    """The photo inconsistencies, [{"text", "confidence", "lowConfidence", "room"?, "crops"?}]: clear ones first, low
    confidence under LOW_CONFIDENCE (or none given), as for any finding.

    Only a difference with its checked crop pair (``crops``: two {"src", "mark", "caption", "share"}) is published
    (owner's rule, 2026-12-07: never a line the reader has to go and find in the photos). A difference that could not
    be cropped within the limits, and the older readings' unpaired lines (records compared before photo differences
    existed: "Same room shown empty and furnished", "... differs from another photo"), are not published or counted."""
    from .listing_analysis import DIFF_DROPPED_KINDS, diff_is_treatment
    photo = photo or {}
    if photo.get("differencesChecked"):
        out = []
        for d in photo.get("differences") or []:
            text = d.get("text") if isinstance(d.get("text"), str) else ""
            if not text or _INCONSISTENCY_BANNED.search(text) or _PHOTO_CODE.search(text) or not _publishable(text):
                continue
            if diff_is_treatment(text) or d.get("kind") in DIFF_DROPPED_KINDS:
                continue   # photo treatment or another building, not the home (listing_analysis.diff_is_treatment)
            conf = d.get("confidence") if type(d.get("confidence")) in (int, float) else None
            item = {"text": text, "confidence": conf, "lowConfidence": conf is None or conf < LOW_CONFIDENCE,
                    "room": str(d.get("room") or "").replace("_", " ") or None}
            pair = _pair_crops(d)
            if not pair:
                continue   # no checked crop pair: not published
            item["crops"] = pair
            out.append(item)
    else:
        out = []           # read before photo differences existed: unpaired lines only, never published
    out.sort(key=lambda x: (x["lowConfidence"], -(x["confidence"] or 0)))
    return out


def finding_places(f):
    """Where each crop was seen: [{"room", "n", "unsure"?, "crops": [indexes]}] (listing_analysis.room_places).
    Tags published before rooms were told apart get one place, the finding's room, holding every crop."""
    room = str(f.get("room") or "").replace("_", " ")
    crops = f.get("crops") or []
    places = []
    for p in f.get("places") or []:
        keep = [i for i in p.get("crops") or [] if isinstance(i, int) and 0 <= i < len(crops)]
        if keep:
            places.append({"room": room, "n": p.get("n"), **({"unsure": True} if p.get("unsure") else {}), "crops": keep})
    if places:
        return places
    unsure = {"unsure": True} if room in ("bedroom", "bathroom") else {}   # which one is not known
    return [{"room": room, "n": None, **unsure, "crops": list(range(len(crops)))}]


def finding_label(f):
    """"Missing fixtures (faucet)" when the finding names its specific thing, else the plain label (DEFECTS)."""
    label = DEFECTS.get(f.get("type"), str(f.get("type", "")).replace("_", " ").capitalize())
    return f"{label} ({f['item']})" if f.get("item") else label


def photo_summary(photo):
    """Findings, crops and the minus items from photo analysis (Philadelphia). Never a clean bill: absence of
    findings is reported only as what the photos showed."""
    if not photo:
        return None, []
    minus, by_type = [], {}
    for f in photo.get("findings") or []:
        by_type.setdefault(f.get("type"), []).append(f)
    crops = []
    for kind, found in by_type.items():
        clear = [f for f in found if not _low(f)]     # the headline items: findings the reading is sure of
        if clear:
            rooms = sum(f.get("rooms") or 1 for f in clear)
            label = DEFECTS.get(kind, str(kind).replace("_", " ").capitalize())
            items = list(dict.fromkeys(f["item"] for f in clear if f.get("item")))
            named = f"{label} ({', '.join(items[:3])})" if items else label
            minus.append({"text": f"{named} · {_plural(rooms, 'room')}", "kind": "photo",
                          "why": "; ".join(f"{str(f.get('room', '')).replace('_', ' ')}: {f.get('evidence', '')}" for f in clear)})
        crops += [{"src": c, "label": finding_label(f), "caption": finding_caption(f), "low": _low(f), "mark": m, "point": p}
                  for f in found for c, m, p in zip(f.get("crops") or [], (f.get("marks") or []) + [None] * 99,
                                                    (f.get("points") or []) + [None] * 99)]
    editing = photo.get("editing") or {}
    if editing.get("labelled"):
        # the listing's own label, worded as the listing's statement: the site never itself says a photo is staged
        # or edited (web/src/lib/findings.ts reads this and the older "Photos virtually staged (labelled)")
        label = str(editing["labelled"][0].get("text") or "").strip()
        minus.append({"text": f"Listing says: {staging_label_text(label) or 'photos labelled'}", "kind": "photo",
                      "why": f"Listing label: “{label}”"})
    missing = (photo.get("coverage") or {}).get("missing") or []
    if missing:
        minus.append({"text": f"Not shown in photos: {', '.join(missing)}", "kind": "photo",
                      "why": "Expected for this home type but not in the photos analysed"})
    found_all = photo.get("findings") or []
    odd = photo_inconsistencies(photo)
    clear_odd = sum(1 for x in odd if not x["lowConfidence"])
    # "findings" counts every published finding; "clearFindings" only those not lowConfidence, the count the site
    # shows (a low-confidence finding is hidden unless asked for, and never counted in a headline). The photo
    # inconsistencies are in both while INCONSISTENCIES_COUNT_AS_FINDINGS is on (now); "inconsistencies" is how many
    # clear ones there are either way (the card's purple mark).
    counted, counted_clear = (odd, clear_odd) if INCONSISTENCIES_COUNT_AS_FINDINGS else ([], 0)
    out = {"findings": (photo.get("findingCount") or 0) + len(counted),
           "clearFindings": clear_finding_count(photo) + counted_clear,
           "crops": crops, "credit": photo.get("credit"),
           "allLow": bool(found_all or counted) and all(_low(f) for f in found_all) and not counted_clear,
           "creditUrl": photo.get("creditUrl"), "condition": photo.get("condition"),
           "coverage": (photo.get("coverage") or {}).get("rating"), "seen": (photo.get("seenClean") or {}).get("text"),
           "inconsistencies": clear_odd}
    return out, minus


def place_against(estimate, price, predictor):
    """Set the range and where the asking price sits on a model estimate, and whether the estimate is rough.

    The range is "8 in 10 similar homes sold between low and high" for the estimate's band (engine/model.py
    sale_ranges). "position" is "in" (inside it), "under" or "over" (outside it), with vsPct, the asking price against
    the estimate. The estimate is "rough" (with "roughReason", ROUGH) when it is under MIN_SHOWN, in a pooled area,
    built from a record that disagrees with the listing, or for an interior rating the range held under
    RANGE_HELD_MIN% of on the model's confirmation sales. A rough estimate keeps the range and position only when every
    reason it is rough has a measured hold of at least ROUGH_RANGE_MIN% on those sales: the band's own for "cheap",
    the rating's for "rating"; "pooled" and "mismatch" were never measured there, so they get none."""
    value = estimate["value"]
    rng = sale_range(predictor or {}, value)
    rating = estimate.get("rating")
    held = rating_held(predictor or {}, rating) if rating else None
    differ = set((estimate.get("compare") or {}).get("differ") or []) & set(MISMATCH_FIELDS)
    why = [k for k, on in (("mismatch", differ), ("pooled", estimate.get("pooled")), ("cheap", value < MIN_SHOWN),
                           ("rating", held is not None and held < RANGE_HELD_MIN), ("untested", not rng)) if on]
    if why:                   # the first reason named: the unmeasured ones first, as they are why a range is missing
        estimate["rough"] = True
        estimate["roughReason"] = ROUGH[why[0]].format(rating=(rating or "").lower())
    measured = {"cheap": rng[2] if rng else None, "rating": held}
    if not rng or any((measured.get(k) or 0) < ROUGH_RANGE_MIN for k in why):
        return estimate
    estimate.update(low=nice(value * rng[0]), high=nice(value * rng[1]))
    estimate["vsPct"] = round(100 * (price / value - 1), 1)
    estimate["position"] = "in" if estimate["low"] <= price <= estimate["high"] else "under" if price < estimate["low"] else "over"
    return estimate


def _level(v, top):
    """A record count as the house model's levels print it ("2", "5+"); None for none or 0 (not recorded)."""
    n = _to_int(v)
    return None if not n or n < 1 or n > 20 else str(n) if n < top else f"{top}+"


def condo_estimate(row, card, ctx, point):
    """(estimate, None) for a condo listing matched to exactly one condo unit (AddressRecords.condo_match) and priced
    with the tested condo rule (engine/condos.py) as of today; else (None, NO_ESTIMATE key). The listing's beds, baths
    and floor area are set against the unit's record as for a house (record_vs_listing): a disagreement on beds or
    size makes the estimate rough, and a rough condo estimate gets no range (that case was never tested). A listing
    printed as another type is shown against the record's "Condo", but that alone does not make it rough."""
    condos = ctx["condo"]
    p, why = ctx["addresses"].condo_match(row.get("address"), row.get("zip"), point, condos.units)
    if not p:
        return None, why
    got, why = condos.price(p["p"], datetime.fromisoformat(ctx["today"]).date())
    if not got:
        return None, why
    unit = condos.units[p["p"]]
    sqft = _to_int(unit.get("sqft"))
    record = {"Floor area": math.log(sqft) if sqft and 200 <= sqft <= 20000 else None,
              "Bedrooms": _level(unit.get("beds"), 5), "Bathrooms": _level(unit.get("baths"), 3), "Home type": CONDO}
    compare = record_vs_listing(card["facts"], record, card["facts"].get("homeType"))
    return {"kind": "condo", "value": nice(got["value"]), "cityValue": int(round(got["cityValue"])),
            "ratio": round(got["ratio"], 6),           # the ratio this card used (the condo block's, same build)
            "taxYear": got["taxYear"], "adjustPct": round(100 * (got["ratio"] - 1), 1), "highRise": got["group"] == "high",
            "compare": compare, "_raw": got}, None


def place_condo(estimate, price):
    """The condo estimate's range ("8 in 10 similar condos sold between", the rule's band of the estimate) and where
    the asking price sits on it, as place_against does for a house. Rough (listing and record differ on beds or
    size, CONDO_MISMATCH): no range or position, as for a house, since the condo test never measured such homes."""
    got = estimate.pop("_raw")
    differ = set((estimate.get("compare") or {}).get("differ") or []) & CONDO_MISMATCH
    if differ:
        estimate["rough"] = True
        estimate["roughReason"] = ROUGH["mismatch"]
        return estimate
    estimate.update(low=nice(got["value"] * got["low"]), high=nice(got["value"] * got["high"]))
    estimate["vsPct"] = round(100 * (price / estimate["value"] - 1), 1)
    estimate["position"] = "in" if estimate["low"] <= price <= estimate["high"] else "under" if price < estimate["low"] else "over"
    return estimate


def card_for(row, ctx):
    """One home: facts, area, sold comparison, estimate and the weight-free plus and minus items."""
    city, price = ctx["city"], _num(row.get("price"))
    tag = ctx["tags"].get(row.get("url")) or next((ctx["tags"][u] for u in [s.get("url") for s in row.get("sources") or []]
                                                    if u in ctx["tags"]), None)
    sqft = _num(row.get("sqft")) or _num(((tag or {}).get("compare") or {}).get("sqft"))
    home_type = infer_type(row, city) or ((tag or {}).get("compare") or {}).get("type")
    lat, lon = publisher_position(row, city)
    point = (lat, lon) if lat is not None else None     # the publisher's own coordinates: a matched parcel must be near
    links = []
    for s in row.get("sources") or [{"source": row.get("source"), "url": row.get("url")}]:
        if s.get("url") and s["url"] not in [x["url"] for x in links]:
            links.append({"source": s.get("source") or row.get("source"), "url": s["url"]})
    card = {"id": row.get("key") or row["url"], "url": row["url"], "address": row.get("address"), "date": row.get("date"),
            "price": price, "source": row.get("source"), "links": links,
            "facts": {k: v for k, v in (("beds", _num(row.get("beds"))), ("baths", _num(row.get("baths"))),
                                        ("sqft", sqft), ("type", row.get("type")), ("homeType", home_type)) if v is not None}}
    sale, record = ctx["parcels"].match(row.get("address"), row.get("zip"), point) if ctx["parcels"] else (None, None)
    if record is None and ctx.get("addresses") and home_type not in CONDO_TYPES:   # not sold within our sales
        sale, record = ctx["addresses"].match(row.get("address"), row.get("zip"), ctx["parcels"], point)
    pin_from = None      # absent: the publisher's own coordinates; "sale" / "parcel": from the city's records
    if lat is None:
        lat, lon, pin_from = fallback_position(row, sale, ctx)
    if lat is None and ctx.get("places") is not None:
        pos = ctx["places"].position(row)
        if pos:
            lat, lon, pin_from = pos[0], pos[1], "parcel"
    if lat is not None and lon is not None:
        card.update(lat=round(lat, 6), lon=round(lon, 6))
        if pin_from:
            card["pinFrom"] = pin_from
    for k in ("firstSeen", "lastSeen"):   # when a publisher's read first and last listed the home (live_listings)
        if isinstance(row.get(k), str):
            card[k] = row[k][:10]
    if row.get("inSnapshot") is False:
        card["inSnapshot"] = False

    # area: point in polygon first, then the recorded-sales placement
    area, mapping = None, "none"
    if ctx["locator"] and lat is not None:
        name = ctx["locator"].find(lat, lon)
        area = ctx["areas_by_key"].get(f"{name}|") if name else None
        mapping = "boundary" if area else mapping
    if area is None and ctx.get("places") is not None and not ctx["index"].by_zip:
        # a place whose areas are not ZIP codes and whose recorded sales carry no ZIP (San Francisco): the address's
        # recorded area, or the nearest recorded house number's on the same street
        key, how = ctx["places"].area(row)
        if key in ctx["areas_by_key"]:
            area, mapping = ctx["areas_by_key"][key], how
    if area is None:
        found, how, _, _ = ctx["index"].locate(row)
        area, mapping = (found, how) if found else (None, "none")
    if area is None and tag and (tag.get("compare") or {}).get("area"):
        area, mapping = ctx["areas_by_name"].get(tag["compare"]["area"]), tag["compare"].get("mapping", "tags")
    plus, minus, notes = [], [], []
    # the home's latest recorded sale, however old (never mixed with the asking price, only shown beside it): the
    # matched parcel's, else the same address among the store's recorded sales (StoreSales), else, with no store,
    # the tagger's same-address match among the published recent sales; then the address's latest qualifying sale in
    # the city's own records (below). Never a price inferred from a tax roll.
    last = None
    store_sale = ctx["storeSales"].match(row, point) if not sale and ctx.get("storeSales") is not None else None
    if sale and sale.get("price_source") != ROLL_PRICE:
        last = {"date": sale["date"], "price": _to_int(sale.get("price"))}
    elif store_sale:
        last = {"date": store_sale["date"], "price": _to_int(store_sale.get("price"))}
    elif (ctx.get("storeSales") is None and city not in INFERRED_SALE_PRICES
          and ((tag or {}).get("compare") or {}).get("priorSale", {}).get("price")):
        last = {k: tag["compare"]["priorSale"].get(k) for k in ("date", "price")}
    # the city's records, read for this address alone (engine/last_sales.py): the sale when the store has none (the
    # store starts in 2019), or when the source has recorded a later one since the store's last pull
    older = ctx["history"].match(row, point) if ctx.get("history") is not None else None
    if older and (not last or not last.get("date") or older["date"] > last["date"]):
        last = older
    # a later recorded transfer that is not an ordinary sale (a sheriff's sale...) is shown as what it is, with the sale
    # before it; with neither, the card says why in "lastSaleNone" (engine/last_sales.py card_fields)
    card.update(last_sales.card_fields(row, city, last if last and last.get("price") and last.get("date") else None,
                                       ctx.get("history"), ctx.get("saleReasons"), point))
    if card.get("lastSale"):
        last = card["lastSale"]
        if price and price >= RESALE_RATIO * last["price"] and last["date"] >= f"{int(ctx['today'][:4]) - RESALE_YEARS}{ctx['today'][4:]}":
            card["lastSale"]["recentResale"] = True
    if area:
        label = ctx["label"](area["key"])
        card["area"] = {"key": area["key"], "name": label, "mapping": mapping}
        sold = {"ppsf12": _num(area.get("ppsf12")), "median12": _num(area.get("median12")), "sales12": area.get("sales12"),
                "topType": area.get("topType"), "topTypeShare": area.get("topTypeShare")}
        if price and sqft and sold["ppsf12"] and home_type not in CONDO_TYPES:
            ratio = price / sqft / sold["ppsf12"]
            if PPSF_PLAUSIBLE[0] <= ratio <= PPSF_PLAUSIBLE[1]:
                sold["vsPpsfPct"] = round(100 * (ratio - 1), 1)
        if price and sold["median12"]:
            sold["vsMedianPct"] = round(100 * (price / sold["median12"] - 1), 1)
        card["sold"] = {k: v for k, v in sold.items() if v is not None}
        # no area-level pluses or minuses: incidents and the price trend live only in the panel's Area tab, with their
        # counts and the city's figures beside them

    # the headline estimate: the price model's, with its tested range; otherwise the reason there is none
    predictor = ctx["predictor"]
    estimate, est, why = None, None, None
    # a condo, as the listing says or as the city's record says (a publisher may print "Townhouse" for every condo):
    # its own rule, with no neighbourhood or house model
    if (record is None and ctx.get("condo") is not None and ctx.get("addresses") is not None
            and (home_type == CONDO or (home_type not in CONDO_TYPES and
                                        ctx["addresses"].why_not(row.get("address"), row.get("zip"), point) == "record_condo"))):
        estimate, why = condo_estimate(row, card, ctx, point)
    elif not predictor:
        why = "city"
    elif not area:
        why = "area"
    elif record is None:
        why = ("condo" if home_type in CONDO_TYPES
               else "no_address" if not normalize_address(row.get("address"), city)
               else ctx["addresses"].why_not(row.get("address"), row.get("zip"), point) if ctx.get("addresses")
               else "no_record")
    else:
        features = model_features(ctx["parcels"].cfg, sale, record, ctx["today"])
        est = model_estimate(predictor, features, card["area"]["key"], card["area"]["name"]) if features else None
        why = None if est else "no_type" if not features else "no_size"
        if est:
            # the parts are what the estimate already counts: the panel lists them ("What the estimate allows for"),
            # never as plus or minus items on the card
            for part in est["parts"]:
                if part["driver"] == "Home type" and part["label"] == "Multi-family" and home_type not in (None, "Multi-family"):
                    part["label"] = "Multi-family in city records"     # the listing says otherwise: name whose word this is
            estimate = {"kind": "model", "value": nice(est["value"]), "base": nice(est["base"]), "area": est["area"],
                        "parts": est["parts"],
                        "compare": record_vs_listing(card["facts"], features, home_type),
                        "rating": features.get("Interior condition"),
                        "pooled": card["area"]["key"] not in (predictor.get("areas") or {})}
    # An asking price over twice the estimate says the estimate is describing a different home (typically a full
    # renovation in a low-priced area, which the property record does not capture), so no number is shown.
    if estimate and price and price > ATYPICAL_RATIO * estimate["value"]:
        estimate, why = None, "atypical"
    if not price:
        estimate, why = None, "price"
    if estimate and estimate["kind"] == "condo":
        card["estimate"] = place_condo(estimate, price)
    elif estimate:
        card["estimate"] = place_against(estimate, price, predictor)
        # a second, quieter figure: the estimate with the photos' overall condition priced in (photo_condition.py).
        # The value, range and position above stay the current estimate's: the range was tested for it alone.
        if SHOW_PHOTO_ESTIMATE and tag and ctx["photoCity"] and tag.get("photo"):
            adj, _ = photo_condition.adjustment(tag["photo"], ctx.get("photoCoef"), est["value"])
            if adj:
                estimate["photo"] = {"value": nice(est["value"] * math.exp(adj["log"])), "pct": adj["pct"],
                                     "condition": adj["condition"]}
    else:
        card["noEstimate"] = NO_ESTIMATE[why]

    # description and photos
    if tag:
        card["signals"] = sorted(tag.get("signals") or {})
        p, m, t = signal_items(tag.get("signals"))
        plus += p
        minus += m
        notes += t
        photo, m = photo_summary(tag.get("photo")) if ctx["photoCity"] else (None, [])
        minus += m
        if photo:
            card["photo"] = photo
        elif ctx["photoCity"] and tag.get("photoNone"):
            card["photoNone"] = tag["photoNone"]   # why there are no photo findings (listing_analysis.PHOTO_NONE)
    card["plus"], card["minus"] = plus, minus
    if notes:
        card["tags"] = notes
    card["_detail"] = detail_for(card, row, tag, sale, ctx)
    if SHOW_HEADLINE:
        headline = card_headline(card, row, ctx)
        if headline:
            card["headline"] = headline  # what kind of deal, from the listing's checked facts (listing_summary)
    summary = card_summary(card, row, ctx, card["_detail"].get("facts"))
    if summary:
        card["summary"] = summary        # one to three sentences from the listing's checked facts (listing_summary)
    else:
        why = summary_none(card, row, ctx)
        if why:
            card["summaryNone"] = why    # why there is none (SUMMARY_NONE)
    return card


# ---------------------------------------------------------------------------- the detail panel (one small file per home)

COMPS = 4            # recent recorded sales shown beside a listing
COMP_KM = 1.0        # nearest first, within this distance; otherwise the area's latest sales


def detail_name(card_id):
    """A file name for a home's detail file: stable, URL-safe, and free of the address characters in the id."""
    return hashlib.sha1(card_id.encode("utf-8")).hexdigest()[:16]


class SoldIndex:
    """The recorded sales the site already publishes (<city>/sales.json, the latest months), for nearby comparisons."""

    def __init__(self, sales_doc, areas):
        cols = (sales_doc or {}).get("columns") or {}
        types = (sales_doc or {}).get("typeNames") or []
        col = lambda k, i: cols[k][i] if k in cols and i < len(cols[k]) else None
        self.rows = []
        for i, date in enumerate(cols.get("date") or []):
            a, t = col("area", i), col("type", i)
            if not col("price", i):
                continue
            self.rows.append({"date": date, "price": col("price", i), "address": col("address", i), "sqft": col("sqft", i),
                              "type": types[t] if isinstance(t, int) and t < len(types) else None,
                              "area": areas[a]["key"] if isinstance(a, int) and 0 <= a < len(areas) else None,
                              "lat": col("lat", i), "lon": col("lon", i), "key": (normalize_address(col("address", i), "") or ())[:3]})

    def near(self, lat, lon, area_key, home_type, address):
        """Up to COMPS sales: the nearest within COMP_KM (same home type first), then the area's latest."""
        own = (normalize_address(address, "") or ())[:3] if address else None
        pool = [r for r in self.rows if not own or r["key"] != own]
        picked = []
        if lat is not None and lon is not None:
            close = []
            for r in pool:
                if type(r["lat"]) is float and type(r["lon"]) is float and abs(r["lat"] - lat) < 0.02:
                    km = math.hypot(r["lat"] - lat, (r["lon"] - lon) * math.cos(math.radians(lat))) * 111.2
                    if km <= COMP_KM:
                        close.append((r["type"] != home_type, km, r))
            close.sort(key=lambda x: (x[0], x[1]))
            picked = [dict(r, km=round(km, 2)) for _, km, r in close[:COMPS]]
        if len(picked) < COMPS and area_key:
            have = {(r["address"], r["date"]) for r in picked}
            more = [r for r in pool if r["area"] == area_key and (r["address"], r["date"]) not in have
                    and (r["type"] == home_type or not home_type)]
            more.sort(key=lambda r: r["date"], reverse=True)
            picked += more[:COMPS - len(picked)]
        return [{k: r.get(k) for k in ("address", "price", "date", "sqft", "type", "km") if r.get(k) is not None} for r in picked]


def detail_for(card, row, tag, sale, ctx):
    """What only the detail panel needs: the facts taken from the listing text, every finding with its crops, coverage
    and editing notes, this address's record, and nearby recorded sales. Asking and sold figures stay in separate
    fields. Never the publisher's description or any phrase copied from it."""
    out = {"id": card["id"]}
    year_built = None
    if sale:
        yb = _to_int(sale.get("year_built"))
        if yb and 1700 <= yb <= int(ctx["today"][:4]) + 1:
            year_built = yb
    facts, _ = published_facts(card, row, ctx, year_built)
    if facts:
        out["facts"] = facts
    photo = (tag or {}).get("photo") if ctx["photoCity"] else None
    if photo:
        out["photo"] = {
            "findings": [{"type": f.get("type"), "label": finding_label(f), "item": f.get("item"),
                          "room": str(f.get("room") or "").replace("_", " "), "rooms": f.get("rooms") or 1,
                          "confidence": f.get("confidence"), "lowConfidence": _low(f), "caption": finding_caption(f),
                          "evidence": f.get("evidence"), "crops": f.get("crops") or [],
                          "marks": [m for _, m in zip(f.get("crops") or [], (f.get("marks") or []) + [None] * 99)],
                          "points": [p for _, p in zip(f.get("crops") or [], (f.get("points") or []) + [None] * 99)],
                          "places": finding_places(f)}
                         for f in photo.get("findings") or []],
            "missing": (photo.get("coverage") or {}).get("missing") or [],
            "coverage": (photo.get("coverage") or {}).get("rating"),
            "analysed": photo.get("photosAnalysed") or (photo.get("coverage") or {}).get("photosAnalysed"),
            "labelled": [x.get("text") for x in (photo.get("editing") or {}).get("labelled") or [] if x.get("text")],
            # what does not fit in a photo, as plain observations, each a finding (photo_inconsistencies)
            "inconsistencies": photo_inconsistencies(photo),
            "condition": photo.get("condition"), "credit": photo.get("credit"), "creditUrl": photo.get("creditUrl"),
        }
    record = {}
    if sale:
        if year_built:
            record["yearBuilt"] = year_built
        assessed = _to_int(sale.get("assessed"))
        if assessed and assessed >= 10_000:
            record["assessed"] = assessed       # the city's assessed value on the stored record
    if record:
        out["record"] = record
    comps = ctx["sold"].near(card.get("lat"), card.get("lon"), (card.get("area") or {}).get("key"),
                             card["facts"].get("homeType"), card.get("address"))
    if comps:
        out["comps"] = comps
    return out


def read_removals(path=None):
    """Lower-cased listing URLs and publisher names whose descriptions must not be published (takedowns)."""
    try:
        lines = Path(path or DESCRIPTION_REMOVALS).read_text().splitlines()
    except OSError:
        return set()
    return {ln.split("#", 1)[0].strip().lower() for ln in lines} - {""}


def text_published(card, ctx):
    """Whether anything taken from this listing's text may be published: only within DESCRIPTION_DAYS of its list
    date, and never for a URL or publisher on the takedown list."""
    return text_recent(card, ctx) and not taken_down(card, ctx)


def text_recent(card, ctx):
    """True within DESCRIPTION_DAYS of the list date (never without one)."""
    if not card.get("date"):
        return False
    try:
        age = (datetime.fromisoformat(ctx["today"]) - datetime.fromisoformat(str(card["date"])[:10])).days
    except ValueError:
        return False
    return age <= DESCRIPTION_DAYS


def taken_down(card, ctx):
    """True when the listing's URL or publisher is on the takedown list."""
    removed = ctx.get("removals") or set()
    names = {str(x).lower() for x in [card.get("url"), card.get("source")]
             + [v for link in card.get("links") or [] for v in (link.get("url"), link.get("source"))] if x}
    return bool(names & removed)


# Why a card has no summary, as a short code the site words (web/src/lib/reasons.ts). Only "pending" is something a
# later summary run will fill; the others are permanent for the listing as it is now.
SUMMARY_NONE = ("removed",   # the listing or its publisher is on the takedown list
                "none",      # the listing as harvested has no description text
                "short",     # its description is under listing_summary.MIN_TEXT_CHARS ("Coming Soon"): never asked
                "old",       # listed more than DESCRIPTION_DAYS ago: nothing from its text is shown
                "empty",     # read: no fact passed the checks (after the re-ask), so no summary either
                "checks",    # facts kept, but no summary passed the checks (the model's, its re-ask's and the
                             # second pass's from the facts), or the stored one names a place the card shows
                "pending")   # a summary run would still ask it (listing_summary.read_due: not read yet, its one
                             # upgrade to page text, or a prompt version to settle) or the second pass has not tried yet


def summary_none(card, row, ctx):
    """The SUMMARY_NONE code for a card with no summary, or None when the summary store was not read (a build without
    it: the site then shows its plain "No summary")."""
    if not ctx.get("summaryStore"):
        return None
    if taken_down(card, ctx):
        return "removed"
    text = listing_summary.description_of(row)
    summaries = ctx.get("summaries") or {}
    r = listing_summary._shown(summaries, row)   # a stored record stays the listing's, whatever its text does now
    if not text and r is None:
        return "none"
    if len(text) < listing_summary.MIN_TEXT_CHARS and r is None:
        return "short"
    if not text_recent(card, ctx):
        return "old"
    # "pending" only when the summary run's own check would ask it, so no card waits for a read that never comes
    if r is None or listing_summary.read_due(summaries, row):
        return "pending"
    if r.get("summary"):
        return "checks"                  # stored, but card_summary left it out
    if not r.get("facts"):
        return "empty"
    current = listing_summary._current(summaries, row)
    return "pending" if current and listing_summary.rewrite_due(current, row) else "checks"


# Facts that only repeat what the card already shows from its own fields. A fact is dropped only when every part of
# it ("3 beds, 2 baths") is one of these with the card's own value; anything more ("1,700 sq ft above grade", "3 beds
# plus den", another number) keeps it.
_ABOUT = r"(?:about |approx\.? |approximately |around |nearly |~)?"
_DUP_PARTS = {
    "beds": re.compile(r"(?P<n>\d+|[a-z]+)[- ]?(?:bed(?:room)?s?|br|bd)"),
    "baths": re.compile(r"(?P<n>\d+(?:\.\d+)?|[a-z]+)(?: full)?[- ]?(?:bath(?:room)?s?|ba)"),
    "sqft": re.compile(_ABOUT + r"(?P<n>\d[\d,]*)[- ]?(?:sq\.? ?ft\.?|square[- ]f(?:ee|oo)t|sf)"
                       r"(?: (?:of )?(?:living|interior)(?: space| area)?)?(?: total)?"),
    "year": re.compile(r"(?:built|constructed|year built:?)(?: in)? (?P<n>\d{4})|(?P<m>\d{4}) (?:build|construction)"),
    "zip": re.compile(r"(?:zip(?: code)?:? )?(?P<n>\d{5})"),
    "price": re.compile(r"(?:asking(?: price)?:? |list(?:ed)?(?: price)?(?: at)?:? |priced at |price:? )?"
                        r"\$(?P<n>\d[\d,]*(?:\.\d+)?)(?: ?(?P<u>k|m|million))?"),
}
_TYPE_WORDS = re.compile(r"\b(?:home|house|residence|property|dwelling|unit)\b")
_TYPE_SAME = {"condominium": "condo", "townhome": "townhouse", "row home": "rowhouse", "row house": "rowhouse",
              "single family detached": "single family", "sfr": "single family"}


def _type_key(text):
    t = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower())
    t = re.sub(r"\s+", " ", _TYPE_WORDS.sub(" ", t)).strip()
    return _TYPE_SAME.get(t, t)


def _fact_number(text):
    text = (text or "").replace(",", "")
    try:
        return float(text)
    except ValueError:
        return listing_summary._NUMBER_WORDS.get(text)


def shown_values(card, row, year_built=None, city=None):
    """What the card and panel already show from structured fields, for the duplicate check."""
    f = card.get("facts") or {}
    city = (CITY_CFG.get(city or "") or {}).get("name") or ""
    area = str((card.get("area") or {}).get("name") or "")
    places = {_place_key(x) for x in (area, *re.split(r"[·/]", area), city, *_address_places(card.get("address"))) if x}
    return {"beds": _num(f.get("beds")), "baths": _num(f.get("baths")), "sqft": _num(f.get("sqft")),
            "year": year_built, "zip": _listing_zip(row) or None, "price": _num(card.get("price")),
            "types": {_type_key(t) for t in (f.get("type"), f.get("homeType")) if t}, "places": places - {""}}


_PLACE_WORDS = re.compile(r"\b(?:in|located|located in|the|of|neighbou?rhood|area|section|city|town|part|heart)\b")


def _place_key(text):
    """A place name for the repeat check: "In Graduate Hospital neighborhood" -> "graduate hospital"; names joined
    with "·" or "/" ("Rockridge · Oakland") are split by the caller's split, not here."""
    t = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower())
    return re.sub(r"\s+", " ", _PLACE_WORDS.sub(" ", t)).strip()


def _address_places(address):
    """The town in an address ("..., Oakland, CA 94611" -> "Oakland")."""
    parts = [p.strip() for p in str(address or "").split(",")]
    return [p for p in parts[1:] if p and not re.match(r"^[A-Z]{2}\b|\d", p)]


def _part_repeats(part, shown):
    part = part.strip(" .:-").lower()
    if not part:
        return True
    if shown["types"] and _type_key(part) in shown["types"]:
        return True
    if shown.get("places") and _place_key(part) in shown["places"]:
        return True
    for name, rx in _DUP_PARTS.items():
        m = rx.fullmatch(part)
        value = shown.get(name)
        if not m or value in (None, ""):
            continue
        n = _fact_number(m.group("n") or (m.groupdict().get("m") or ""))
        if n is None:
            continue
        if name == "price":
            n *= {"k": 1e3, "m": 1e6, "million": 1e6}.get(m.group("u") or "", 1)
            return abs(n - value) < 1
        if name == "sqft":
            return abs(n - value) <= max(1, 0.005 * value)
        if name == "zip":
            return m.group("n") == str(value)
        return n == float(value)
    return False


def repeats_card(text, shown):
    """True when the fact only repeats the card's own fields: every part of it (split at commas, "and", "&", "/",
    "·", ";") is a bed or bath count, floor area, year built, ZIP code, asking price or home type equal to the card's."""
    parts = re.split(r",(?!\d{3})|;|/|·|&|\band\b|\bwith\b", text or "")   # not the comma in "1,712"
    if shown.get("places"):   # a place name holding a split word ("Fishtown / Kensington", "Rockridge · Oakland")
        if _place_key(text) in shown["places"]:
            return True
    return bool(text and text.strip()) and all(_part_repeats(p, shown) for p in parts)


def published_facts(card, row, ctx, year_built=None):
    """([{text, kind}], how many the duplicate check dropped) for the detail panel: the listing's fact list
    (listing_summary: the stored record, whatever its text does now), within the publishing window and not taken
    down, minus facts that only repeat the card's own fields (or the place names the header shows) and facts under the
    importance bar (listing_summary.is_trivia, for records made before the summariser dropped them), in KINDS order
    (issue, update, terms, location, feature), at most FACTS_SHOWN unless the extra ones are sale terms or problems."""
    summaries = ctx.get("summaries") or {}
    if not summaries or not text_published(card, ctx):
        return [], 0
    facts = listing_summary.summary_for(summaries, row) or []
    shown = shown_values(card, row, year_built, ctx.get("city"))
    out, dropped = [], 0
    for f in facts:
        text = re.sub(r"\s+", " ", str((f or {}).get("text") or "")).strip() if isinstance(f, dict) else ""
        if (not text or len(text) > listing_summary.FACT_CHARS or len(text.split()) > listing_summary.FACT_WORDS
                or f.get("kind") not in listing_summary.KINDS):
            continue
        if repeats_card(text, shown) or listing_summary.is_trivia(text, f.get("kind")):
            dropped += 1
            continue
        out.append({"text": text, "kind": f["kind"]})
    out.sort(key=lambda x: listing_summary.KINDS.index(x["kind"]))
    # the ceiling: problems and sale terms are always kept; updates, location and features fill up to FACTS_SHOWN
    room = FACTS_SHOWN - sum(1 for x in out if x["kind"] in ("issue", "terms"))
    kept = []
    for x in out:
        if x["kind"] in ("issue", "terms"):
            kept.append(x)
        elif room > 0:
            kept.append(x)
            room -= 1
        else:
            dropped += 1
    return kept, dropped


def card_summary(card, row, ctx, facts=None):
    """The card's one-to-three-sentence summary, under the same window and takedowns as the facts, or None: the stored
    one (the model's own, or the second pass's sentences from the facts; listing_summary checked both) unless it names
    the street, the neighbourhood or the city the card already shows. A listing with no stored summary gets none: never
    a list of facts."""
    summaries = ctx.get("summaries") or {}
    if not summaries or not text_published(card, ctx):
        return None
    s = listing_summary.card_summary_for(summaries, row)
    if (s and len(s) <= listing_summary.SUMMARY_CHARS and len(s.split()) <= listing_summary.SUMMARY_WORDS
            and not names_place(s, card, ctx)):
        return s
    return None


def card_headline(card, row, ctx):
    """The card's written headline under the same rule as ``card_summary`` (window, takedowns, no street,
    neighbourhood or city name), or None (the site then shows its plain headline)."""
    summaries = ctx.get("summaries") or {}
    if not summaries or not text_published(card, ctx):
        return None
    h = listing_summary.headline_for(summaries, row)
    words, chars = listing_summary.headline_limits(summaries, row)   # a headline composed from facts may be longer
    if h and len(h) <= chars and len(h.split()) <= words and not names_place(h, card, ctx):
        return h
    return None


def names_place(text, card, ctx):
    """True when ``text`` names the card's street, its neighbourhood or its city."""
    key = normalize_address(card.get("address"), ctx.get("city") or "")
    street = re.sub(r"\b(?:st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|ct|pl|ter|way|n|s|e|w)\b", " ",
                    str(key[1] if key else "").lower()).strip()
    area = str((card.get("area") or {}).get("name") or "")
    names = [n.strip().lower() for n in re.split(r"[·/]", area) if len(n.strip()) > 3] + ([street] if len(street) > 3 else [])
    names += [n.lower() for n in listing_summary.CITY_NAMES.get(ctx.get("city") or "", ())]
    return any(re.search(r"\b" + re.escape(n) + r"\b", text.lower()) for n in names)


# What a detail file may carry from a listing's text: only "facts". The others are what earlier builds wrote (the
# description, its highlight offsets, the matched phrases) and are stripped on a takedown too.
TEXT_FIELDS = ("facts", "description", "matches", "quotes")


def remove_description(root, entry, path=None, log=print):
    """Takedown: add a listing URL or publisher to the removal list and strip what was taken from its text (the card
    summary and headline and the detail file's facts) from the files already written under ``root`` (the next build
    leaves them out as well). Returns files changed."""
    path = Path(path or DESCRIPTION_REMOVALS)
    entry = entry.strip()
    if entry.lower() not in read_removals(path):
        with open(path, "a") as f:
            f.write(f"{entry}\n")
    key, changed = entry.lower(), 0
    for city in CITY_IDS:
        doc = read_json(Path(root) / city / "listing-cards.json") or {}
        cards_changed = False
        for c in doc.get("cards") or []:
            names = {str(x).lower() for x in [c.get("url"), c.get("source")]
                     + [v for link in c.get("links") or [] for v in (link.get("url"), link.get("source"))] if x}
            if key in names and ("summary" in c or "headline" in c or c.get("summaryNone") not in (None, "removed")):
                c.pop("summary", None)
                c.pop("headline", None)
                c["summaryNone"] = "removed"
                cards_changed = True
            detail = Path(root) / city / "listing-detail" / f"{c.get('detail')}.json"
            d = read_json(detail) if key in names and c.get("detail") else None
            if d and any(k in d for k in TEXT_FIELDS):
                for k in TEXT_FIELDS:
                    d.pop(k, None)
                write_json(detail, d)
                changed += 1
        if cards_changed:
            write_json(Path(root) / city / "listing-cards.json", doc)
            changed += 1
    log(f"takedown: {entry} recorded in {path.name}; {changed} files changed")
    return changed


# ---------------------------------------------------------------------------- the city file

def _locator(store, city):
    cfg = CITY_CFG.get(city) or {}
    spec = cfg.get("boundaries") or (cfg.get("outlines") if city in OUTLINE_LOCATED else None)
    path = store.boundary_path(city) if store and spec else None
    if not path or not os.path.exists(path):
        return None
    from .geo import Locator
    return Locator(path, spec["name"])


class StoreSales:
    """The latest recorded sale of a listing's own address among the store's sales (every year the store holds), for
    the card's "Last sold" line. The rule is the tagger's same-address match (listing_analysis.AreaIndex.locate), made
    strict on units: the same house number on the same street and ZIP code and the same unit, or no unit on either
    side (a co-op or building sale recorded without a unit is not any one apartment's). All the matched sales must be
    one home (one parcel where the records name it), and with the publisher's coordinates a sale recorded further
    than MATCH_NEAR_KM away is not this home. Sales are the store's: at least schema.MIN_PRICE,
    residential, each source's own deed-type rules; a price inferred from a tax roll (ROLL_PRICE) is left out."""

    def __init__(self, store, city, rows):
        self.city, self.by_street = city, {}
        wanted = set()
        for r in rows:
            key = normalize_address(r.get("address"), city)
            if key and key[0].isdigit():
                wanted.add((key[1], str(r.get("zip") or "")[:5] or key[3] or ""))
        streets = {w[0] for w in wanted}
        for r in store.iter_rows(city) if wanted else ():
            if r.get("price_source") == ROLL_PRICE or not r.get("date") or not _to_int(r.get("price")):
                continue
            key = normalize_address(r.get("address"), city)
            if not key or not key[0].isdigit() or key[1] not in streets:
                continue
            zip_code = (r.get("zip") or "")[:5] or key[3] or ""
            self.by_street.setdefault((key[1], zip_code), []).append((key[0], key[2], r))

    def match(self, row, point=None):
        key = normalize_address(row.get("address"), self.city)
        if not key or not key[0].isdigit():
            return None
        zip_code = str(row.get("zip") or "")[:5] or key[3] or ""
        exact = [(u, r) for n, u, r in self.by_street.get((key[1], zip_code), []) if n == key[0] and u == key[2]]
        if not exact or len({u for u, _ in exact}) > 1 or len({r.get("parcel") for _, r in exact if r.get("parcel")}) > 1:
            return None
        latest = max((r for _, r in exact), key=lambda r: r["date"])
        if _far({"lat": _float(latest.get("lat")), "lon": _float(latest.get("lon"))}, point):
            return None
        return latest


class StorePlaces:
    """Where a listing is, from the recorded sales in the store, for a place with no per-home city records (STORE_PLACED).

    position(row): the recorded position of the same street address (house number and street; the ZIP code too when
    both have one), when its recorded sales agree within PIN_SPREAD_KM. area(row): that address's recorded area, else
    the nearest recorded house number on the same street (and ZIP) within STREET_SPAN numbers."""

    STREET_SPAN = 200

    def __init__(self, store, city):
        self.city, self.homes, self.streets = city, {}, {}
        for r in store.iter_rows(city):
            key = normalize_address(r.get("address"), city)
            lat, lon = _float(r.get("lat")), _float(r.get("lon"))
            if not key or not key[0].isdigit():
                continue
            zip_code = (r.get("zip") or "")[:5]
            area = f"{r.get('area') or ''}|{r.get('group') or ''}" if r.get("area") else None
            self.homes.setdefault((key[0], key[1], zip_code), []).append((lat, lon, area))
            if area:
                self.streets.setdefault((key[1], zip_code), {})[int(re.match(r"\d+", key[0])[0])] = area

    def _key(self, row):
        key = normalize_address(row.get("address"), self.city)
        if not key or not key[0].isdigit():
            return None, None
        return key, (str(row.get("zip") or "")[:5] or key[3] or "")

    def _homes(self, key, zip_code):
        return self.homes.get((key[0], key[1], zip_code)) or self.homes.get((key[0], key[1], ""))

    def position(self, row):
        key, zip_code = self._key(row)
        points = [(a, b) for a, b, _ in (self._homes(key, zip_code) or []) if a is not None and b is not None] if key else []
        if not points:
            return None
        lat, lon = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
        if any(_km(lat, lon, a, b) > PIN_SPREAD_KM for a, b in points):
            return None
        return lat, lon

    def area(self, row):
        """(area key, how) or (None, None)."""
        key, zip_code = self._key(row)
        if not key:
            return None, None
        named = {a for _, _, a in self._homes(key, zip_code) or [] if a}
        if len(named) == 1:
            return named.pop(), "address-match"
        numbers = self.streets.get((key[1], zip_code)) or self.streets.get((key[1], "")) or {}
        n = int(re.match(r"\d+", key[0])[0])
        near = sorted((abs(m - n), a) for m, a in numbers.items() if abs(m - n) <= self.STREET_SPAN)
        return (near[0][1], "street-match") if near else (None, None)


def sales_doc_overview(root, city):
    return read_json(root / city / "overview.json")


def city_figures(root, city):
    overview = read_json(root / city / "overview.json") or {}
    index = read_json(root / "index.json") or {}
    meta = next((c for c in index.get("cities") or [] if c.get("id") == city), {})
    growth = (overview.get("repeatIndex") or {}).get("growth1")
    if growth is None:
        growth = (meta.get("kpi") or {}).get("medianYoY")
    cx = meta.get("context") or {}
    return {"growth1": _num(growth), "violentRate": _num(cx.get("violentRate")), "propertyRate": _num(cx.get("propertyRate")),
            "ppsf": _num((meta.get("kpi") or {}).get("ppsf"))}


def _condos(store, city, log):
    """The condo data (engine/condos.py), or None without it; unreadable data is logged and left out, never fatal."""
    try:
        return condo_rule.Condos.from_store(store, city)
    except Exception as exc:   # noqa: BLE001  condos then simply get no estimate
        log(f"{city}: condo data not read ({_why(exc)}); condos get no estimate")
        return None


def lookup_client():
    """The engine's HTTP client for the property-record lookup: two tries and a short timeout, so an unreachable API
    costs the card build seconds, not minutes (AddressRecords logs the one failure line itself)."""
    from .http import Client
    return Client(min_interval=0.5, retries=2, timeout=60, log=lambda *_: None)


def summary_dir_for(store, summary_dir=None):
    """Where listing_summary's store is: ``summary_dir`` if given, else <store>/listing-analysis; None without either."""
    if summary_dir:
        return Path(summary_dir)
    root = getattr(store, "root", None)
    return Path(root) / SUMMARY_DIR if root else None


def build(root, city, store=None, now=None, listings_root=None, client=None, log=print, summary_dir=None,
          sales_client=None):
    """The listing-cards document for one city, or None when the city has no merged listings.

    With a `client` (engine/http.py), listings whose address matches no recorded sale have their property record
    looked up by address (AddressRecords); without one nothing is fetched and only cached answers are used. With a
    `sales_client` (last_sales.history_client), addresses not yet in the last-sale cache are looked up the same way."""
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    listings = read_json(Path(listings_root or root) / city / "listings.json")
    if not listings or not isinstance(listings.get("rows"), list):
        return None
    from .live_listings import public_view
    listings = public_view(listings, city)    # a public build leaves out sources the publish switch withholds here
    areas_doc = read_json(root / city / "areas.json") or {}
    areas = [a for a in areas_doc.get("areas") or [] if isinstance(a, dict) and a.get("key")]
    tags_doc = read_json(root / city / "listing-tags.json") or {}
    tags = {}
    from .listing_sources import publishing
    if publishing.withheld_sources(city):
        # tags read from a withheld source's listing or photos are not used (listing_analysis drops them too)
        tags_doc = dict(tags_doc, listings=[t for t in tags_doc.get("listings") or []
                                            if not publishing.row_withheld(t, city)
                                            and not publishing.row_withheld(
                                                {"url": (t.get("photo") or {}).get("creditUrl"),
                                                 "source": (t.get("photo") or {}).get("credit")}, city)])
    for t in tags_doc.get("listings") or []:
        for u in [t.get("url")] + list(t.get("urls") or []):
            if u:
                tags.setdefault(u, t)
    predictor = read_json(root / city / "model-predictor.json")
    sales_doc = read_json(root / city / "sales.json")
    parcels = None
    if store is not None and predictor:
        parcels = ParcelIndex(store, city)
    from .characteristics import CITIES as RECORD_CITIES
    ctx = {"city": city, "today": now.date().isoformat(), "tags": tags, "predictor": predictor, "parcels": parcels,
           "bounds": (RECORD_CITIES.get(city) or {}).get("bounds"),
           "locator": _locator(store, city), "areas_by_key": {a["key"]: a for a in areas},
           "areas_by_name": {**{a["key"].partition("|")[0]: a for a in areas}, **{a["name"]: a for a in areas}},
           "label": lambda key: area_label(CITY_CFG.get(city) or {"area_by": "area"}, key)[0],
           "index": AreaIndex(areas_doc, sales_doc_overview(root, city), sales_doc, city),
           "sold": SoldIndex(sales_doc, areas_doc.get("areas") or []),
           "cityFigures": city_figures(root, city), "photoCity": bool(tags_doc.get("photoTagging")),
           "removals": read_removals(),
           # the fact lists listing_summary wrote from each description (the detail panel's "From the listing")
           "summaries": (listing_summary.load_store(summary_dir_for(store, summary_dir), city)
                         if summary_dir_for(store, summary_dir) else {}),
           # whether that store was there to read: only then does a card say why it has no summary
           "summaryStore": bool(summary_dir_for(store, summary_dir)
                                and listing_summary.store_path(summary_dir_for(store, summary_dir), city).is_file()),
           "photoCoef": photo_condition.load() if bool(tags_doc.get("photoTagging")) else None,
           # condo units, values and sales (engine/condos.py); None without them: condos then get no estimate
           "condo": _condos(store, city, log) if parcels is not None else None,
           # store placement wherever no address lookup can place a listing (Norfolk has the price model's records but
           # no by-address lookup, so it keeps placing from its stored sales)
           "places": (StorePlaces(store, city) if store is not None and city in STORE_PLACED
                      and (parcels is None or not (RECORD_CITIES.get(city) or {}).get("by_address")) else None),
           "storeSales": None, "history": None, "saleReasons": None}
    rows = [r for r in listings["rows"] if isinstance(r, dict) and r.get("url")]
    seen = {u for r in rows for u in [r["url"]] + [s.get("url") for s in r.get("sources") or []]}
    # homes kept by the tag store past the 7-day snapshot (photo findings live 30 days) still get a card
    for t in tags_doc.get("listings") or []:
        if t.get("inSnapshot") is False and not set([t.get("url")] + list(t.get("urls") or [])) & seen:
            rows.append({"url": t["url"], "address": t.get("address"), "date": t.get("date"), "price": t.get("price"),
                         "source": t.get("source"), "inSnapshot": False, **({"type": t["type"]} if t.get("type") else {})})
    # not homes (NON_HOME_TYPES): left out here, after `seen` is taken and the stored-tag rows (which carry the type
    # listing_analysis keeps on its records) have joined, so their stored tags cannot bring them back
    rows = [r for r in rows if not non_home(r)]
    if parcels is not None and (parcels.cfg or {}).get("by_address"):
        asked = []    # no recorded sale to price from (condos only with the condo data), or no pin from the
        for r in rows:  # publisher or a recorded sale
            lat, lon = publisher_position(r, city)
            sale, record = parcels.match(r.get("address"), r.get("zip"), (lat, lon) if lat is not None else None)
            kind = infer_type(r, city)
            if ((record is None and (kind not in CONDO_TYPES or (kind == CONDO and ctx["condo"] is not None)))
                    or (lat is None and not sale_position(sale, _listing_zip(r), ctx["bounds"]))):
                asked.append((r.get("address"), r.get("zip")))
        ctx["addresses"] = AddressRecords(store, city, client, ctx["today"], log).prepare(asked)
    if store is not None and hasattr(store, "iter_rows"):
        ctx["storeSales"] = StoreSales(store, city, rows)
    if store is not None and city in last_sales.CITIES:
        ctx["history"] = last_sales.LastSales(store, city, sales_client, ctx["today"], log).prepare(rows)
    if store is not None and hasattr(store, "iter_rows") and city in STORE_REASONED:
        ctx["saleReasons"] = last_sales.StoreReasons(store, city, rows)
    cards = [card_for(r, ctx) for r in rows]
    details = {}
    for c in cards:
        name = detail_name(c["id"])
        details[name] = c.pop("_detail")
        c["detail"] = name
    cards.sort(key=lambda c: (c.get("date") or "", c.get("price") or 0), reverse=True)
    models = [c for c in cards if (c.get("estimate") or {}).get("kind") == "model"]
    condo_cards = [c for c in cards if (c.get("estimate") or {}).get("kind") == "condo"]
    today = datetime.fromisoformat(ctx["today"]).date()
    return {
        "city": city, "generatedAt": now.isoformat(timespec="seconds"), "asOf": listings.get("asOf"),
        "from": listings.get("from"), "through": listings.get("through"),
        "publishers": {k: {"source": v.get("source"), "asOf": v.get("asOf"), "rows": v.get("rows")}
                       for k, v in (listings.get("publishers") or {}).items()},
        "sold": {"through": areas_doc.get("through"), "basis": "recorded sales, 12 complete months"},
        "model": {"basis": predictor.get("basis"), "level": predictor.get("level", {}).get("quarters"),
                  "error": (predictor.get("error") or {}).get("model", {}).get("mdape"),
                  "ranges": [{k: b.get(k) for k in ("label", "low", "high", "confirmHeld")}
                             for b in (predictor.get("saleRanges") or {}).get("bands") or []]} if predictor else None,
        "cityFigures": ctx["cityFigures"], "photoTagging": ctx["photoCity"], "retentionDays": tags_doc.get("retentionDays"),
        "summary": {"cards": len(cards), "withPin": sum(1 for c in cards if "lat" in c),
                    "withSqft": sum(1 for c in cards if c["facts"].get("sqft")), "withArea": sum(1 for c in cards if c.get("area")),
                    "estimates": {"model": len(models), "rough": sum(1 for c in models if c["estimate"].get("rough")),
                                  "withRange": sum(1 for c in models if c["estimate"].get("low"))},
                    "modelled": len(models), "withPhotoEstimate": sum(1 for c in models if c["estimate"].get("photo")),
                    "withFacts": sum(1 for d in details.values() if d.get("facts")),
                    "withSummary": sum(1 for c in cards if c.get("summary")),
                    "withHeadline": sum(1 for c in cards if c.get("headline")),
                    # why the others have none, and why cards in a photo place have no photo findings
                    "summaryNone": dict(Counter(c["summaryNone"] for c in cards if c.get("summaryNone"))),
                    "photoNone": dict(Counter(c["photoNone"] for c in cards if c.get("photoNone"))),
                    # listings with a finding the site shows (clear); those whose findings are all low confidence
                    "withFindings": sum(1 for c in cards if (c.get("photo") or {}).get("clearFindings")),
                    "withLessClearOnly": sum(1 for c in cards if (c.get("photo") or {}).get("findings")
                                             and not c["photo"].get("clearFindings")),
                    "position": {k: sum(1 for c in models if c["estimate"].get("position") == k)
                                 for k in ("in", "under", "over")},
                    "rough": dict(Counter(c["estimate"]["roughReason"] for c in models if c["estimate"].get("rough"))),
                    "noEstimate": dict(Counter(c["noEstimate"] for c in cards if c.get("noEstimate"))),
                    **({"condo": {"estimates": len(condo_cards),
                                  "rough": sum(1 for c in condo_cards if c["estimate"].get("rough")),
                                  "withRange": sum(1 for c in condo_cards if c["estimate"].get("low")),
                                  "position": {k: sum(1 for c in condo_cards if c["estimate"].get("position") == k)
                                               for k in ("in", "under", "over")}}} if ctx["condo"] is not None else {})},
        # the condo rule as applied today: ratios, window, newest sale and sale count (engine/condos.py)
        **({"condo": {k: v for k, v in ctx["condo"].section(today).items() if k != "walkForward"}}
           if ctx["condo"] is not None else {}),
        "cards": cards,
        "_details": details,
    }


def publish(root, city, store=None, now=None, log=print, listings_root=None, client=None, summary_dir=None,
            sales_client=None):
    doc = build(root, city, store, now, listings_root, client, log, summary_dir, sales_client)
    if doc is None:
        return None
    details = doc.pop("_details")
    folder = Path(root) / city / "listing-detail"
    for name, detail in details.items():
        path = folder / f"{name}.json"
        if read_json(path) != detail:          # unchanged files are left alone
            write_json(path, detail)
    for old in folder.glob("*.json") if folder.is_dir() else []:
        if old.stem not in details:
            old.unlink()
    write_json(Path(root) / city / "listing-cards.json", doc)
    intake = listings_intake.build_for(root, city, now or datetime.now(timezone.utc), listings_root)
    if intake is not None:
        write_json(Path(root) / city / "listings-intake.json", intake)
    s = doc["summary"]
    log(f"{city}: listing-cards.json, {s['cards']} homes ({s['withPin']} with a pin, {s['withArea']} in an area); "
        f"estimates {s['estimates']}; no summary {s['summaryNone'] or 'none'}; no photo findings {s['photoNone'] or 'none'}")
    return doc


def refresh(root, cities=CITY_IDS, store_dir="store", log=print):
    """Rebuild the cards after listings or tags change. Never raises: a failure here must not lose the harvest."""
    from .store import Store
    store = Store(store_dir) if store_dir and os.path.isdir(store_dir) else None
    client = lookup_client() if store is not None else None
    sales_client = last_sales.history_client() if store is not None else None
    for city in cities:
        try:
            publish(root, city, store, log=log, client=client, sales_client=sales_client)
        except Exception as exc:   # noqa: BLE001  the cards are a derived view; the next run rebuilds them
            log(f"{city}: listing cards not rebuilt ({_why(exc)})")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--city", choices=CITY_IDS)
    parser.add_argument("--output", type=Path, default=Path("web/public/data"))
    parser.add_argument("--store", default="store", help="harvest store (boundaries, parcel records); optional")
    parser.add_argument("--listings", type=Path, help="where <city>/listings.json is, if not under --output (the merged "
                                                       "file itself need not be published with the site)")
    parser.add_argument("--offline", action="store_true", help="do not look up property records by address; "
                                                               "use only the store and the cached lookups")
    parser.add_argument("--summaries", type=Path, help="the folder holding summaries/<city>.json (engine/listing_summary.py; "
                                                       "default <store>/listing-analysis)")
    parser.add_argument("--remove-description", metavar="URL_OR_PUBLISHER",
                        help="takedown: stop publishing the facts taken from this listing's (or publisher's) text, now "
                             "and on rebuilds")
    args = parser.parse_args(argv)
    if args.remove_description:
        remove_description(args.output, args.remove_description)
        return 0
    from .store import Store
    store = Store(args.store) if os.path.isdir(args.store) else None
    client = lookup_client() if store is not None and not args.offline else None
    sales_client = last_sales.history_client() if client is not None else None
    for city in [args.city] if args.city else CITY_IDS:
        if publish(args.output, city, store, listings_root=args.listings, client=client,
                   summary_dir=args.summaries, sales_client=sales_client) is None:
            print(f"{city}: no listings.json, skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
