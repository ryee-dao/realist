"""Norfolk brokerage sites on the Sierra Interactive platform: one reader module, one config per site.

Both sites serve plain server-rendered HTML from the same platform, and their robots.txt (read live on 2026-12-10, the
same file on both) asks every agent for a 5-second Crawl-delay and disallows only /sist/, /property-search/sist_ajax/,
/res/includes/ and the market-update pages. The engine checks robots.txt for every URL and waits the larger of the
Crawl-delay and the reader's own gap (live_listings.gap); REQUEST_INTERVAL is above it anyway, so the 5 seconds are a
floor even without a robots answer. The two sites share one platform, so they are paced and rested as one
(live_listings.PLATFORMS): a refusal at one rests both.

A search page lists homes as "si-listing" cards: street, town, ZIP, price, beds, baths, floor area, neighbourhood
and MLS number, with a link to the home's own page. Each site is read the way its pages allow:
  - CardSite (Crush): its Norfolk page, sorted newest first, prints "Days on Site" on every card, so the list date
    comes from the card (today less that); own pages (detail) add coordinates, the type, remarks and photo links.
  - PropertySite (TREG): its Norfolk page is newest first by default, but its cards carry no date. Like the Luxury
    Presence brokerages, it opens a few of the newest homes' own pages (PROPERTY_LIMIT) for the list date
    (schema.org RealEstateListing "datePosted"), and reuses an earlier read while the card's price is unchanged.
A home's own page carries schema.org JSON-LD (datePosted, address, coordinates, price, beds, baths, floor area), an
inline listing object (listingStatus, listTypeDescrip), the remarks and the gallery's photo links. As with every
reader, remarks and photo links go only into the harvest's own snapshots (git-ignored locally, the sealed cache in
CI): photo links feed the photo hold and are never published; the remarks feed the description tags and, for 30 days,
the site's listing-detail file. The place is checked by ZIP code and town (hampton_roads.in_place), never by the
search alone: these searches are regional.
"""
import json
import re
from datetime import datetime, timedelta
from html import unescape

from ..hampton_roads import address_parts, in_place
from ..pages import InactiveListing, facts, number, valid_price

CRAWL_DELAY = 5           # seconds; both sites' robots.txt ask it of every agent
OPEN = {"active", "new", "back on market", "price change"}
NOT_HOMES = re.compile(r"land|lot\b|commercial|business|farm|rent|lease|parking|boat|timeshare", re.I)
PHOTO = re.compile(r"https://cdn\.listingphotos\.sierrastatic\.com/large/v\d+/\d+/\d+_(\d+)_(\d+)\.jpg")
NEWEST = "datelisted desc"   # the search's own sort value for "Days on Site (Newest)"


def today_in(zone):
    return datetime.now(zone).date()


def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def baths(text):
    """ "3" is three baths; "2/1" two full and one half; "2.5" as written."""
    full, _, half = str(text or "").partition("/")
    if half:
        full, half = number(full), number(half)
        return None if full is None or half is None else full + 0.5 * half
    return number(full, 0.5)


# ---- search pages ------------------------------------------------------------------------------------------------

def cards(html, host):
    """Every result card on a search page: {url, mls, price, street, town, state, zip, info: {label: value}}."""
    pieces = re.split(r'<div id="lw\d+" class="si-listing"', html)
    if len(pieces) == 1 and "js-lw-panel" not in html:
        raise ValueError("Missing Sierra search results")
    out = []
    for card in pieces[1:]:
        link = re.match(r'[^>]*\bdata-url="(/[^"]+)"', card)
        street = re.search(r'<div class="si-listing__title-main">\s*([^<]+?)\s*</div>', card)
        where = re.search(r'<div class="si-listing__title-description">\s*([^<]+?)\s*</div>', card)
        if not (link and street and where):
            continue
        town, state, zip_code = address_parts(unescape(where[1]))
        price = re.search(r'\bdata-price="(\d+)"', card)
        if not price:
            price = re.search(r"\$([\d,]+)\s*<", card)
        mls = re.search(r'\bdata-mls="(\d+)"', card) or re.search(r"MLS #:\s*(\d+)", card)
        info = {_text(label).lower(): _text(value) for value, label in re.findall(
            r'<div class="si-listing__info-value">(.*?)</div>\s*<div class="si-listing__info-label">(.*?)</div>',
            card, re.S)}
        out.append({"url": host + unescape(link[1]), "mls": mls[1] if mls else None,
                    "price": int(price[1].replace(",", "")) if price else None,
                    "street": re.sub(r"\s+", " ", unescape(street[1])).strip(), "town": town, "state": state,
                    "zip": zip_code, "info": info})
    return out


def sorted_newest(html):
    """True when the page says its results are sorted newest first (the hidden "sortby" field of its result panel)."""
    match = re.search(r'<input type="hidden" name="sortby" value="([^"]*)"', html)
    return bool(match) and match[1].strip().lower() == NEWEST


def address(street, town, state, zip_code):
    return f"{street}, {town}, {state} {zip_code}"


# ---- a home's own page -------------------------------------------------------------------------------------------

def _schema(html):
    """Every JSON-LD object on the page (lists and @graph flattened); a script that does not parse is skipped."""
    out = []
    for raw in re.findall(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', html, re.S):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict):
                out.extend(x for x in item.get("@graph", [item]) if isinstance(x, dict))
    return out


def _types(item):
    kind = item.get("@type")
    return set(kind) if isinstance(kind, list) else {kind}


def _script(html, key):
    match = re.search(r"\b" + re.escape(key) + r':\s*"([^"]*)"', html)
    return unescape(match[1]).strip() if match else None


def listing(html):
    """What a home's own page says: status, type, list date, address parts, facts, price, MLS number, remarks and
    photo links. Raises ValueError when the page is not a listing page this reader knows."""
    items = _schema(html)
    posted = next((i for i in items if "RealEstateListing" in _types(i)), None)
    home = next((i for i in items if isinstance(i.get("address"), dict) and isinstance(i.get("offers"), dict)), None)
    status = _script(html, "listingStatus")
    if posted is None or home is None or status is None:
        raise ValueError("Missing Sierra listing data")
    place, geo = home["address"], home.get("geo") or {}
    floor = home.get("floorSize") or {}
    image = str(home.get("image") or "")
    mls = (re.search(r"\bmls:\s*\"(\d+)\"", html) or re.search(r"<title>[^<]*\bMLS#?\s*(\d+)", html)
           or re.search(r"_(\d+)_\d+\.jpg$", image))
    mls = mls[1] if mls else None
    remarks = (re.search(r'<div class="si-ld-description[^"]*">(.*?)</div>', html, re.S)
               or re.search(r'<div id="description"[^>]*>(.*?)</div>', html, re.S))
    return {"status": status, "kind": _script(html, "listTypeDescrip"), "date": str(posted.get("datePosted") or "")[:10],
            "street": re.sub(r"\s+", " ", str(place.get("streetAddress") or "")).strip(),
            "town": str(place.get("addressLocality") or "").strip(), "state": str(place.get("addressRegion") or ""),
            "zip": str(place.get("postalCode") or "")[:5], "lat": geo.get("latitude"), "lon": geo.get("longitude"),
            "beds": home.get("numberOfBedrooms"),
            "sqft": floor.get("value") if isinstance(floor, dict) else None,
            "price": number((home.get("offers") or {}).get("price"), 1), "mls": mls,
            "description": _text(remarks[1]) if remarks else None, "photos": photos(html, mls),
            "baths": bath_count(home.get("numberOfBathroomsTotal"), _text(remarks[1]) if remarks else None)}


def photos(html, mls):
    """The gallery's photo links (the "large" size), one per photo, in gallery order; only this listing's photos
    (the page also shows nearby homes)."""
    if not mls:
        return []
    found = {}
    for match in PHOTO.finditer(html):
        if match[1] == mls:
            found.setdefault(int(match[2]), match[0])
    return [found[n] for n in sorted(found)]


HALF_BATH = re.compile(r"\b(\d{1,2})\.5[- ]?(?:bath|ba\b)|\b(\d{1,2}) full (?:bath\w*,? )?(?:and|&|plus|,)\s*(?:1|one) half",
                       re.I)


def bath_count(total, remarks):
    """The page's bathroom count is whole bathrooms, a half bath counted as one (a "3.5 bath" home says 4). When the
    remarks say "N.5 baths" (or "N full and 1 half") and N + 1 is the page's count, the home has N.5; otherwise the
    page's count stands."""
    total = number(total, 0.5)
    match = HALF_BATH.search(remarks or "")
    if total is None or not match:
        return total
    full = int(match[1] or match[2])
    return full + 0.5 if full + 1 == total else total


def is_open(got):
    return got["status"].lower() in OPEN and not (got.get("kind") and NOT_HOMES.search(got["kind"]))


# ---- the two kinds of site ---------------------------------------------------------------------------------------

class Site:
    """One brokerage site. The harvester reads it like a listing-source module (NAME, PATHS, search_url, ...)."""

    HTTP_ONLY = True          # plain HTTP with the honest agent, never the browser transport
    REQUEST_INTERVAL = 8      # seconds between requests to the platform, plus up to JITTER more (robots asks 5)
    JITTER = 4
    PROPERTY_CITY = True      # property_row is told which place the run is for

    def __init__(self, name, host, paths):
        self.NAME, self.HOST, self.PATHS = name, host, dict(paths)

    def __repr__(self):
        return f"{type(self).__name__}({self.NAME!r})"

    def search_url(self, city, number):
        path = self.PATHS[city]
        if number == 1:
            return self.HOST + path
        return self.HOST + path + ("&" if "?" in path else "?") + f"pg={number}"

    def row(self, got, url, city):
        """A harvest row from a home's own page (listing()), or None when it is not an open home in the place."""
        if not is_open(got):
            return None
        if city and not in_place(city, got["zip"], got["town"], got["state"]):
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", got["date"]) or not valid_price(got["price"]) or not got["street"]:
            return None
        row = {"source": self.NAME, "url": url, "address": address(got["street"], got["town"], got["state"], got["zip"]),
               "price": got["price"], "date": got["date"], "photos": got["photos"], "summary": None,
               **facts(got["beds"], got["baths"], got["sqft"], got["kind"], got["lat"], got["lon"], got["zip"])}
        if got["description"]:
            row["description"] = got["description"]
        return row


class CardSite(Site):
    """A site whose newest-first search cards print "Days on Site": dated from the cards, own pages for details."""

    DATE_ORDERED = True       # newest first: the harvest stops at the first page past the window
    MAX_PAGES = 2             # per in-depth read; 12 homes a page
    DETAIL_LIMIT = 4          # own pages per run (coordinates, type, remarks, photo links)

    def search(self, page, city, zone):
        if not sorted_newest(page.html):
            raise ValueError("Search page is not sorted newest first")
        today = today_in(zone)
        rows = []
        for card in cards(page.html, self.HOST):
            days = number(card["info"].get("days on site"))
            if (days is None or not valid_price(card["price"]) or "beds" not in card["info"]
                    or not in_place(city, card["zip"], card["town"], card["state"])):
                continue   # no date, a lot or land (no bedrooms), or a neighbouring city
            rows.append({"url": card["url"], "address": address(card["street"], card["town"], card["state"], card["zip"]),
                         "price": card["price"], "date": (today - timedelta(days=int(days))).isoformat(),
                         "source": self.NAME, "photos": [], "summary": None,
                         **facts(card["info"].get("beds"), baths(card["info"].get("baths")),
                                 number(card["info"].get("sq.ft."), 1), zip_code=card["zip"])})
        return rows

    def detail(self, page, url):
        got = listing(page.html)
        if not is_open(got):
            raise InactiveListing("Listing is no longer an open home for sale")
        if not any(in_place(city, got["zip"], got["town"], got["state"]) for city in self.PATHS):
            raise InactiveListing("Listing is outside the place")
        out = facts(got["beds"], got["baths"], got["sqft"], got["kind"], got["lat"], got["lon"], got["zip"])
        out["photos"] = got["photos"]
        out["description"] = got["description"]
        return {k: v for k, v in out.items() if v not in (None, "", [])}


class PropertySite(Site):
    """A site whose search cards carry no date: a few of the newest homes' own pages give it (datePosted)."""

    MAX_PAGES = 1
    SAMPLE = True
    PROPERTY_LIMIT = 8        # own pages per in-depth read (homes read before are reused while their price holds)

    def __init__(self, name, host, paths):
        super().__init__(name, host, paths)
        self.card_price = {}

    def detail_links(self, page, city):
        """The cards' links in page order (newest first), leaving out homes outside the place."""
        links = []
        for card in cards(page.html, self.HOST):
            if in_place(city, card["zip"], card["town"], card["state"]):
                self.card_price[card["url"]] = card["price"]
                links.append(card["url"])
        return links

    def unchanged(self, url, row):
        """True when an earlier read of this home's page still holds: same price on the card, or a page read before
        that gave no row (not an open home in the place)."""
        if not isinstance(row, dict):
            return False
        if "price" not in row:
            return bool(row.get("detailAt"))
        return row.get("price") == self.card_price.get(url) is not None

    def property_row(self, page, url, city=None):
        return self.row(listing(page.html), url, city)


TREG = PropertySite("TREG", "https://www.treg.com", {"norfolk": "/norfolk-real-estate/"})
CRUSH = CardSite("Crush Real Estate Group", "https://www.wesellhamptonroadsva.com",
                 {"norfolk": "/norfolk/?sortby=datelisted%20desc"})
