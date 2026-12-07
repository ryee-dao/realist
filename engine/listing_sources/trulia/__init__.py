"""Trulia's public, server-rendered city results and property pages.

Harvest modes: for_sale (and sold, though sold homes are handled by engine.sold_photos_trulia, sitemap + detail
pages, because the sold search cards do not carry a sold date).

Rentals are not harvested. The rental watch (engine.listing_watch, `WATCH["rent"]`) reads the city rental search as
a **sample**, like Zillow: 12 pages a day, one page every 90 s (±25%), through the shared browser session (plain HTTP
answered 403 to every search page). It adds price history and cross-checks, never absence (`absentReads=0`). The watch
keeps first/last seen itself, so a rental row needs no list date; a rent shown as a range ("$1,500 - $2,300") becomes
priceLow/priceHigh. Each page reports why it left cards out (`dropped`), so a read that keeps nothing says why.
"""
import re

from ..pages import CITIES, InactiveListing, day_at, facts, photo_urls, valid_price

NAME = "Trulia"
HOST = "https://www.trulia.com"
DATE_ORDERED = True  # /new-listings/ pages run newest first
MODES = ("for_sale", "sold")
MODE_AWARE = True
# The cities it is read for; never every city in pages.CITIES (the search URL is built from the city name).
PATHS = {"philadelphia": "Philadelphia,PA", "nyc": "New_York,NY", "chicago": "Chicago,IL"}
# The rental watch: the cities the watch covers (Philadelphia), sampled, browser only (see the module note).
WATCH = {"rent": {"paths": {"philadelphia": "/for_rent/Philadelphia,PA/"},
                  "interval": 90, "jitter": 0.25, "maxPages": 12, "sample": True, "absentReads": 0}}
# Why a rental card was left out (counts per read, in the log line and the private watch record). "noDate" and
# "noPrice" are counted but never drop a card: the watch dates sightings itself and a card without a rent is still a
# sighting.
DROP_REASONS = ("zeroHomes", "notHome", "badPath", "noAddress", "wrongState", "notActive", "noDate", "noPrice")
MIN_RENT = 100   # a monthly rent below this is a misread ("$1.8K" read as 1 and 8), not a rent


def search_url(city, number, mode="for_sale"):
    name, state, _ = CITIES[city]
    if mode == "sold":
        base = f"{HOST}/sold/{name},{state}/"
    else:
        base = f"{HOST}/for_sale/{name},{state}/new-listings/"
    return base if number == 1 else f"{base}{number}_p/"


def photos(home):
    images = (home.get("media") or {}).get("photos") or []
    return photo_urls(((p.get("url") or {}).get("large") for p in images), HOST + "/pictures/")


def _row(home, city, zone, mode):
    location, price = home.get("location") or {}, home.get("price") or {}
    path = home.get("url") or ""
    if mode == "sold":
        listing = home.get("activeListing") or {}
        active = (home.get("currentStatus") or {}).get("isRecentlySold")
        day = None
    else:
        listing = home.get("activeListing") or {}
        active = (home.get("currentStatus") or {}).get("isActiveForSale")
        day = day_at(listing.get("dateListed"), zone)
    statuses = [tag.get("formattedName", "").upper() for tag in home.get("fullTags") or []]
    if any(s.startswith(("COMING SOON", "PENDING", "CONTINGENT")) for s in statuses):
        return None
    if (not active or (mode != "sold" and not day) or location.get("stateCode") != CITIES[city][1]
            or not location.get("streetAddress") or price.get("currencyCode") != "USD"
            or not valid_price(price.get("price")) or not path.startswith("/home/")):
        return None
    row = {"url": HOST + path, "address": location["fullLocation"],
           "price": price["price"], "source": NAME, "photos": photos(home),
           "summary": (home.get("description") or {}).get("value"),
           "broker": ((listing.get("provider") or {}).get("broker") or {}).get("name")}
    if mode == "sold":
        row["dateUnknown"] = True
    else:
        row["date"] = day.isoformat()
    return row


def search(page, city, zone, mode="for_sale"):
    homes = page.payload("__NEXT_DATA__")["props"]["searchData"]["homes"]
    if not isinstance(homes, list):
        raise ValueError("Expected a list of homes")
    return [row for home in homes if (row := _row(home, city, zone, mode))]


def detail(page, url, mode="for_sale"):
    home = page.payload("__NEXT_DATA__")["props"]["homeDetails"]
    if HOST + home["url"] != url:
        raise ValueError("Property no longer matches this listing")
    status = home.get("currentStatus") or {}
    if mode == "sold":
        active = status.get("isRecentlySold")
    else:
        active = status.get("isActiveForSale")
    if not active or status.get("label") == "Coming Soon":
        raise InactiveListing("Listing is no longer active")
    return {"description": (home.get("description") or {}).get("value"), "photos": photos(home)}


# ---- the rental watch (engine.listing_watch) ---------------------------------------------------------------------

def watch_url(city, mode, number):
    base = HOST + WATCH[mode]["paths"][city]
    return base if number == 1 else f"{base}{number}_p/"


def _rent(price):
    """(price, low, high) from the card's price block: its single USD `price`, else the numbers in its
    `formattedPrice` ("$2,450/mo" one rent, "$1,500 - $2,300/mo" a range). (None, None, None) when there is none."""
    if not isinstance(price, dict) or price.get("currencyCode") not in (None, "USD"):
        return None, None, None
    if valid_price(price.get("price")) and price["price"] >= MIN_RENT:
        return int(price["price"]), None, None
    values = [int(v.replace(",", "")) for v in re.findall(r"\d[\d,]*", str(price.get("formattedPrice") or ""))]
    if not values or min(values) < MIN_RENT:
        return None, None, None
    if len(values) == 1:
        return values[0], None, None
    return None, min(values), max(values)


def _watch_row(home, city, drops):
    """One rental card as a watch row, or None (the reason counted in `drops`). The card must be a home page on the
    site with a street address; a card explicitly not for rent, pending/coming soon, or in another state is left
    out. No list date and no rent are counted but kept."""
    if not isinstance(home, dict):
        drops["notHome"] += 1
        return None
    location = home.get("location") if isinstance(home.get("location"), dict) else {}
    status = home.get("currentStatus") if isinstance(home.get("currentStatus"), dict) else {}
    path = home.get("url") if isinstance(home.get("url"), str) else ""
    if not path.startswith("/") or path.startswith("//"):
        drops["badPath"] += 1
        return None
    address = location.get("fullLocation") or location.get("formattedLocation")
    if not location.get("streetAddress") or not isinstance(address, str):
        drops["noAddress"] += 1
        return None
    if location.get("stateCode") not in (None, CITIES[city][1]):
        drops["wrongState"] += 1
        return None
    tags = [str(tag.get("formattedName") or "").upper() for tag in home.get("fullTags") or [] if isinstance(tag, dict)]
    if status.get("isActiveForRent") is False or any(t.startswith(("COMING SOON", "PENDING", "CONTINGENT")) for t in tags):
        drops["notActive"] += 1
        return None
    row = {"id": HOST + path, "url": HOST + path, "address": address, "status": "Active",
           **facts(zip_code=location.get("zipCode"))}
    listing = home.get("activeForRentListing") or home.get("activeListing") or {}
    listed = listing.get("dateListed") if isinstance(listing, dict) else None
    if isinstance(listed, str) and re.match(r"\d{4}-\d{2}-\d{2}", listed):
        row["listedAt"] = listed
    else:
        drops["noDate"] += 1
    price, low, high = _rent(home.get("price"))
    if price:
        row["price"] = price
    elif low:
        row.update(priceLow=low, priceHigh=high)
    else:
        drops["noPrice"] += 1
    return {k: v for k, v in row.items() if v not in (None, "")}


def watch_page(page, city, mode):
    """{"rows", "total": None (no total is read from the page), "hasNext", "dropped"}. A page with cards may have a
    next page; the watch stops at its page cap, an empty or repeated page, or a missing page."""
    search = ((page.payload("__NEXT_DATA__") or {}).get("props") or {}).get("searchData")
    if not isinstance(search, dict):
        raise ValueError("no search data on the page")
    homes = search.get("homes")
    if homes is None:
        homes = []
    if not isinstance(homes, list):
        raise ValueError("Expected a list of homes")
    drops = dict.fromkeys(DROP_REASONS, 0)
    if not homes:
        drops["zeroHomes"] = 1
    rows = [row for home in homes if (row := _watch_row(home, city, drops)) is not None]
    return {"rows": rows, "total": None, "hasNext": bool(homes), "dropped": drops, "cards": len(homes)}
