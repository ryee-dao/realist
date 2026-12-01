"""@properties Christie's International Real Estate publishes its Chicagoland just-listed search as page state.

The same search is available as JSON at POST /api/v0/listings/search. The request needs the page's CSRF token and
site-context id, so the browser session reads the search page once and then calls the endpoint in that session.
"""
import json
import re
from datetime import datetime, timezone

from ..pages import InactiveListing, facts, photo_urls, script_value, valid_price

NAME = "@properties"
HOST = "https://www.atproperties.com"
PATHS = {"chicago": "/chicagoland/search/just-listed"}
SAMPLE = True  # one search covers up to 200 Chicagoland listings, ordered by price rather than date
MAX_PAGES = 1
API = True
API_METHOD = "POST"
API_PATH = "/api/v0/listings/search"
SEARCH_IMAGES = "https://d229qcohg01jma.cloudfront.net/MRED/"
GALLERY_IMAGES = "https://resources.atproperties.com/images/MRED/"
OPEN = {"active", "new", "open house", "price change", "back on market"}
SEARCH_FILTERS = {"inZips": "search.zips", "justListed": True, "listingType": "non-rental",
                  "minPrice": "search.nonRentalMinPrice", "propertyStatus": "active",
                  "searchType": "residential", "source": "W"}


def search_url(city, number):
    return HOST + PATHS[city]


def api_url(city, number):
    return HOST + API_PATH if number == 1 else None


def api_body(city, number):
    return json.dumps({"requestID": number, "searchString": "", "searchFilters": SEARCH_FILTERS,
                       "mbr": None, "commercial": False, "customHeading": True})


def api_headers(page, city, number):
    """The request headers the page's own search uses: CSRF token and site-context id come from its meta tags."""
    csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.html)
    context = re.search(r'<meta name="x-site-context-id" content="([^"]+)"', page.html)
    return {"Content-Type": "application/json;charset=UTF-8", "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest", "X-CSRF-Token": csrf[1] if csrf else "",
            "X-Site-Context-Id": context[1] if context else "9", "X-Client-Timezone-Offset": "0"}


def listed_on(value, zone):
    # listDate is UTC ("2026-11-21 06:00:00" is midnight in Chicago).
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).astimezone(zone).date()
    except (TypeError, ValueError):
        return None


def home_facts(home):
    # "bathrooms" is written as full.half: "3.2" is three full and two half baths.
    full, _, half = str(home.get("bathrooms") or "").partition(".")
    baths = int(full) + 0.5 * int(half or 0) if full.isdigit() and (half or "0").isdigit() else None
    return facts(home.get("bedrooms"), baths, home.get("sqft"), home.get("type"),
                 home.get("lat"), home.get("lng"), home.get("zip"))


def rows(homes, city, zone):
    rows = []
    for home in homes:
        url = home.get("listingUrl") or ""
        day = listed_on(home.get("listDate"), zone)
        if (not home.get("isActive") or str(home.get("status", "")).lower() not in OPEN or home.get("isCommercial")
                or home.get("city") != "Chicago" or home.get("state") != "Illinois" or not day
                or not valid_price(home.get("rawPrice")) or not home.get("fullAddress") or not url.startswith(HOST + "/")):
            continue
        rows.append({"url": url, "address": home["fullAddress"], "date": day.isoformat(), "price": home["rawPrice"],
                     "source": NAME, "photos": photo_urls([home.get("imageUrl")], SEARCH_IMAGES), "summary": None,
                     "broker": (home.get("brokerReciprocity") or {}).get("officeName") or None, **home_facts(home)})
    return rows


def search(page, city, zone):
    start = page.html.find("$app.load('listingSearch'")
    if start < 0:
        raise ValueError("Missing @properties listing search")
    homes = script_value(page.html, "searchResults", start)
    if not isinstance(homes, list):
        raise ValueError("Expected a list of homes")
    return rows(homes, city, zone)


def search_json(payload, city, zone):
    homes = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(homes, list):
        raise ValueError("Expected a list of homes")
    return rows(homes, city, zone)


def detail(page, url):
    start = page.html.find("$app.load('listingDetails'")
    if start < 0:
        raise ValueError("Missing @properties listing details")
    home = script_value(page.html, "listing", start)
    if home.get("listingUrl") != url:
        raise ValueError("Property no longer matches this listing")
    if not home.get("isActive") or str(home.get("status", "")).lower() not in OPEN:
        raise InactiveListing("Listing is no longer active for sale")
    images = (image.get("url") for image in home.get("images") or [] if isinstance(image, dict))
    return {"description": home.get("description"), "photos": photo_urls(images, GALLERY_IMAGES), **home_facts(home)}
