"""Bay Area brokerage sites on the Luxury Presence platform: one reader, one config per site.

Their home search loads results from /api/ (disallowed by robots.txt, as is /home-search/listings?...), so this reader
never touches it. It reads the site's own listing sitemap (/home-search/sitemap-listings-1.xml, linked from
/sitemap.xml), keeps the entries changed in the last LOOKBACK_DAYS whose id prefix belongs to the place's listing
feed, newest change first, and reads a few listing pages (allowed by robots.txt). Each page's __NEXT_DATA__ holds the
listing: price, status, list date, facts, coordinates and the feed it came from. The place is checked by ZIP code
and town (bay_area.in_place), never by the feed alone.

A listing page read before, whose sitemap entry has not changed since, is reused instead of read again (`unchanged`).
The page also carries the listing's photo links (lpPhotos) and remarks (publicRemarks). As with every reader, they go
only into the harvest's own snapshots (git-ignored locally, the sealed cache in CI): photo links feed the photo hold
(engine/photo_hold.py) and are never published; the remarks feed the description tags and, for 30 days, the site's
listing-detail file. Whether anything from a site is published at all is engine/listing_sources/publishing.py's switch.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from ..bay_area import in_place
from ..pages import InactiveListing, facts, valid_price

LOOKBACK_DAYS = 31
# Listing id prefixes (the slug hash's first digits) by feed: 8540 San Francisco's (bridge_sfar); 5102 and 3753 the
# East Bay feeds (ca_ebrd and bridge_bear). Only a hint for which pages to read; the page itself is checked.
FEEDS = {"san-francisco": {"bridge_sfar"}, "alameda": {"ca_ebrd", "bridge_bear"}}
PREFIXES = {"san-francisco": ("8540",), "alameda": ("5102", "3753")}
OPEN = {"active", "coming soon"}


class Site:
    """One brokerage site. The harvester reads it like a listing-source module (NAME, PATHS, search_url,
    detail_links, property_row)."""

    HTTP_ONLY = True          # plain HTTP with the honest agent, never the browser transport
    REQUEST_INTERVAL = 8      # seconds between requests to the host, plus up to JITTER more
    JITTER = 4
    PROPERTY_LIMIT = 10       # listing pages per scheduled run
    PROPERTY_CITY = True      # property_row is told which place the run is for
    MAX_PAGES = 1
    SAMPLE = True

    def __init__(self, name, host, cities):
        self.NAME, self.HOST = name, host
        self.PATHS = {city: "/home-search/sitemap-listings-1.xml" for city in cities}
        self.lastmod = {}

    def __repr__(self):
        return f"Site({self.NAME!r})"

    def search_url(self, city, number):
        return self.HOST + self.PATHS[city] if number == 1 else None

    def detail_links(self, page, city, now=None):
        """Listing pages in the place's feeds changed in the last LOOKBACK_DAYS, the most recently changed first."""
        now = now or datetime.now(timezone.utc)
        oldest = (now - timedelta(days=LOOKBACK_DAYS)).date().isoformat()
        entries = re.findall(r"<url>\s*<loc>\s*([^<\s]+)\s*</loc>\s*<lastmod>\s*([\d-]{10})[^<]*</lastmod>", page.html)
        if not entries and "<urlset" not in page.html:
            raise ValueError("Missing listing sitemap")
        prefix = re.escape(self.HOST) + r"/home-search/listings/(\d+)-[A-Za-z0-9-]+"
        picked = []
        for url, day in entries:
            match = re.fullmatch(prefix, url)
            if match and match[1].startswith(PREFIXES[city]) and day >= oldest:
                picked.append((day, url))
                self.lastmod[url] = day
        picked.sort(reverse=True)
        return [url for _, url in picked]

    def unchanged(self, url, row):
        """True when an earlier read of this page (row) is at least as new as its sitemap entry."""
        day = self.lastmod.get(url)
        return bool(day and isinstance(row, dict) and (row.get("detailAt") or "")[:10] >= day)

    def property_row(self, page, url, city=None):
        listing = listing_of(page)
        status = str(listing.get("mlsStatus") or listing.get("lpListingStatus") or "").strip().lower()
        if status not in OPEN or listing.get("lpSaleLease") not in (None, "SALE"):
            return None
        if city and listing.get("feedId") not in FEEDS.get(city, ()):
            return None
        zip_code, town = str(listing.get("postalCode") or "")[:5], listing.get("city")
        if city and not in_place(city, zip_code, town, listing.get("stateOrProvince")):
            return None
        day = str(listing.get("lpListingOnMarketTimestamp") or "")[:10]   # a calendar date written as UTC midnight
        price = listing.get("listPrice")
        street = str(listing.get("lpDisplayAddress") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not valid_price(price) or not street:
            return None
        kind = str(listing.get("lpPropertyType") or "").replace("_", " ").title() or None   # "HOUSE", "CONDO", ...
        if re.search(r"land|commercial|business|lot\b", str(kind or ""), re.I):
            return None
        unit = str(listing.get("unitNumber") or "").strip()
        if unit and unit not in street:
            street += f" #{unit}"
        legacy = listing.get("legacy") or {}
        remarks = re.sub(r"\s+", " ", str(listing.get("publicRemarks") or "")).strip()
        row = {"source": self.NAME, "url": url, "address": f"{street}, {town}, CA {zip_code}", "price": price,
               "date": day, "photos": photos(listing), "summary": None, "broker": listing.get("listOfficeName"),
               **facts(listing.get("bedroomsTotal"), listing.get("lpCalculatedBath"), legacy.get("livingArea"), kind,
                       listing.get("latitude"), listing.get("longitude"), zip_code)}
        if remarks:
            row["description"] = remarks
        return row


def photos(listing):
    """The listing's photo links in gallery order (https only)."""
    items = listing.get("lpPhotos") or []
    urls = [p.get("photoUrl") for p in items if isinstance(p, dict)] if isinstance(items, list) else []
    return list(dict.fromkeys(u for u in urls if isinstance(u, str) and u.startswith("https://")))


def listing_of(page):
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page.html, re.S)
    if not match:
        raise ValueError("Missing listing page data")
    props = (json.loads(match[1]).get("props") or {}).get("pageProps") or {}
    state = props.get("__APOLLO_STATE__") or {}
    listings = [v for k, v in state.items() if k.startswith("MlsListing:") and isinstance(v, dict)]
    if len(listings) != 1:
        raise InactiveListing("The page holds no single listing")
    return listings[0]


VANGUARD = Site("Vanguard Properties", "https://vanguardproperties.com", ("san-francisco",))
CORCORAN_ICON = Site("Corcoran Icon Properties", "https://corcoranicon.com", ("san-francisco", "alameda"))
RED_OAK = Site("Red Oak Realty", "https://redoakrealty.com", ("alameda",))
