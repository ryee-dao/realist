"""Compass publishes its Philadelphia for-sale search as a JSON API inside the headful browser session.

The search response has price, address, photos, beds/baths/sqft and coordinates but no list date. Rows are marked
`dateUnknown`; the merge keeps them only when another source at the same address and price supplies the date, and
drops them otherwise. The API request uses Compass's own `sortOrder` code (115, the site's default sort).
"""
import json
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


def _json(value):
    try:
        return json.loads(value) if isinstance(value, str) else (value or {})
    except ValueError:
        return {}


def _number(text):
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match[0]) if match else None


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
