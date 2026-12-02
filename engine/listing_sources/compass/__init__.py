"""Compass publishes its Philadelphia for-sale and rental searches as a JSON API inside the headful browser session.

The search response has price, address, photos, beds/baths/sqft and coordinates but no list date. Rows are marked
`dateUnknown`; the merge keeps them only when another source at the same address and price supplies the date, and
drops them otherwise. The API request uses Compass's own `sortOrder` code (115, the site's default sort).

The rental watch (`WATCH["rent"]`) uses the same page-then-API pattern for `/for-rent/philadelphia-pa/`. Its public
result list exposes only nine pages, so it is a sampled source: it records price history and cross-checks, never
absence.
"""
import json
import math
import re
import uuid

from ..pages import facts, photo_urls

NAME = "Compass"
HOST = "https://www.compass.com"
PATHS = {"philadelphia": "/homes-for-sale/philadelphia-pa/"}
API = True
API_METHOD = "POST"
API_WAIT_MS = 4000
MAX_PAGES = 1
SAMPLE = True
MODES = ("for_sale",)
# The rental watch reads the site's own JSON search, called from inside the browser session (the page's AWS WAF
# cookie is the "UI token"). The public result list only exposes nine pages, so this is a sampled source: it adds
# price history and cross-checks but never proves absence. absentReads=0 keeps it from blocking another source's
# removal.
WATCH = {"rent": {"paths": {"philadelphia": "/for-rent/philadelphia-pa/"}, "api": True, "sample": True,
                  "interval": 3, "jitter": 0.4, "maxPages": 9, "pageSize": 41, "absentReads": 0}}
RENT_PAGE_SIZE = 41
LOCATION_IDS = {"philadelphia": 14527}
VIEWPORTS = {"philadelphia": {"northeast": {"lat": 40.2255384, "lng": -74.9458685},
                              "southwest": {"lat": 39.7605091, "lng": -75.3022375}}}
PHOTO_PREFIX = "https://www.compass.com/m/"


def search_url(city, number):
    return HOST + PATHS[city]


def api_url(city, number):
    return HOST + "/homes-for-sale/search/philadelphia-pa/" if number == 1 else None


def api_body(city, number):
    return json.dumps({
        "searchResultId": str(uuid.uuid4()),
        "rawLolSearchQuery": {"listingTypes": [2], "saleStatuses": [12, 9], "num": 41, "sortOrder": 115,
                              "locationIds": [LOCATION_IDS[city]],
                              "facetFieldNames": ["contributingDatasetList", "compassListingTypes", "comingSoon"]},
        "viewport": VIEWPORTS[city], "viewportFrom": "map", "height": 884, "width": 519})


def api_headers(page, city, number):
    return {"Content-Type": "application/json", "Accept": "*/*"}


def watch_url(city, mode, number):
    """The public page for page N: it mints the browser session (cookies and the site's WAF token)."""
    base = HOST + WATCH[mode]["paths"][city]
    return base if number == 1 else f"{base.rstrip('/')}/p-{number}/"


def watch_api_url(city, mode, number):
    base = HOST + WATCH[mode]["paths"][city].replace("/for-rent/", "/for-rent/search/")
    return base if number == 1 else f"{base.rstrip('/')}/p-{number}/"


def watch_api_body(city, mode, number):
    return json.dumps({
        "searchResultId": str(uuid.uuid4()),
        "rawLolSearchQuery": {"listingTypes": [0], "rentalStatuses": [7, 5], "num": RENT_PAGE_SIZE,
                              "sortOrder": 115, "start": (number - 1) * RENT_PAGE_SIZE,
                              "locationIds": [LOCATION_IDS[city]],
                              "facetFieldNames": ["contributingDatasetList", "compassListingTypes", "comingSoon"]},
        "viewport": VIEWPORTS[city], "viewportFrom": "map", "height": 828, "width": 624})


def watch_api_headers(page, city, mode, number):
    return {"Content-Type": "application/json", "Accept": "*/*"}


def _watch_row(item):
    listing = item.get("listing") if isinstance(item, dict) else None
    if not isinstance(listing, dict):
        return None
    structured = listing.get("structuredData") or {}
    residence = _json(structured.get("singleFamilyResidence"))
    product = _json(structured.get("product"))
    address = residence.get("address") or {}
    offer = product.get("offers") or {}
    page = listing.get("pageLink") or ""
    price = _number(offer.get("price") or listing.get("title"))
    if not page.startswith("/homedetails/") or not price:
        return None
    badges = ((listing.get("badges") or {}).get("cornerBadges") or [])
    coming = any("coming soon" in (badge.get("displayText") or "").lower()
                 for badge in badges if isinstance(badge, dict))
    stats = listing.get("subStats") or []
    geo = residence.get("geo") or listing.get("location") or {}
    row = {"id": listing.get("listingIdSHA") or page, "url": HOST + page,
           "address": " ".join(part for part in (address.get("streetAddress"), address.get("addressLocality"),
                                                 address.get("addressRegion"), address.get("postalCode")) if part),
           "price": int(price), "status": "Coming Soon" if coming else "Active", "pinned": coming,
           "kind": "building" if listing.get("isBuilding") else "unit",
           **facts(_sub(stats, "beds") or _sub(stats, "bed"), _sub(stats, "baths") or _sub(stats, "bath"),
                   _sub(stats, "sqft"), None, geo.get("latitude"), geo.get("longitude"),
                   address.get("postalCode"))}
    return {k: v for k, v in row.items() if v not in (None, "")}


def watch_json(payload, city, mode, number):
    """Rows, reported total and whether the public result list has another page. The list stops at page 9."""
    results = (payload.get("lolResults") or {})
    rows = [row for item in results.get("data") or [] if (row := _watch_row(item)) is not None]
    total = results.get("totalItems")
    if not isinstance(total, int):
        total = payload.get("allHomesCount")
    pages = (math.ceil(total / RENT_PAGE_SIZE) if isinstance(total, int) and total > 0 else WATCH[mode]["maxPages"])
    return {"rows": rows, "total": total,
            "hasNext": number < min(int(pages), int(WATCH[mode]["maxPages"])),
            "pageSize": RENT_PAGE_SIZE}


def _json(value):
    try:
        return json.loads(value) if isinstance(value, str) else (value or {})
    except ValueError:
        return {}


def _number(text):
    match = re.search(r"\d[\d,]*(?:\.\d+)?", str(text or ""))
    return float(match[0].replace(",", "")) if match else None


def _sub(stats, title):
    for stat in stats or []:
        if isinstance(stat, dict) and stat.get("title") == title:
            return _number(stat.get("subtitle"))
    return None


def search_json(payload, city, zone):
    rows = []
    for item in (payload.get("lolResults") or {}).get("data") or []:
        listing = item.get("listing") if isinstance(item, dict) else None
        if not isinstance(listing, dict):
            continue
        structured = listing.get("structuredData") or {}
        residence = _json(structured.get("singleFamilyResidence"))
        product = _json(structured.get("product"))
        address = residence.get("address") or {}
        offer = product.get("offers") or {}
        page = listing.get("pageLink") or ""
        price = _number(offer.get("price") or listing.get("title"))
        if not (page.startswith("/homedetails/") and price and offer.get("availability", "").endswith("InStock")):
            continue
        geo = residence.get("geo") or {}
        stats = listing.get("subStats") or []
        beds, baths = _sub(stats, "beds"), _sub(stats, "baths")
        sqft = _sub(stats, "sqft")
        photos = photo_urls((photo.get("originalUrl") or photo.get("thumbnailUrl") for photo in listing.get("media") or []
                             if isinstance(photo, dict)), PHOTO_PREFIX)
        rows.append({"url": HOST + page, "address": " ".join(
            part for part in (address.get("streetAddress"), address.get("addressLocality"),
                              address.get("addressRegion"), address.get("postalCode")) if part),
                     "price": int(price), "source": NAME, "dateUnknown": True, "photos": photos,
                     "summary": product.get("description"), "broker": "Compass",
                     **facts(beds, baths, sqft, None, geo.get("latitude"), geo.get("longitude"),
                             address.get("postalCode"))})
    return rows
