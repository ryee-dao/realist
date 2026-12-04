"""Trulia's public, server-rendered city results and property pages.

Modes: for_sale and rent. Sold homes are handled by engine.sold_photos_trulia (sitemap + detail pages), because the
sold search cards do not carry a sold date.
"""
from ..pages import CITIES, InactiveListing, day_at, photo_urls, valid_price

NAME = "Trulia"
HOST = "https://www.trulia.com"
DATE_ORDERED = True  # /new-listings/ pages run newest first
MODES = ("for_sale", "rent", "sold")
MODE_AWARE = True
# The cities it is read for; never every city in pages.CITIES (the search URL is built from the city name).
PATHS = {"philadelphia": "Philadelphia,PA", "nyc": "New_York,NY", "chicago": "Chicago,IL"}


def search_url(city, number, mode="for_sale"):
    name, state, _ = CITIES[city]
    if mode == "rent":
        base = f"{HOST}/for_rent/{name},{state}/"
    elif mode == "sold":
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
    elif mode == "rent":
        listing = home.get("activeForRentListing") or home.get("activeListing") or {}
        active = (home.get("currentStatus") or {}).get("isActiveForRent")
        day = day_at(listing.get("dateListed"), zone)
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
    elif mode == "rent":
        active = status.get("isActiveForRent")
    else:
        active = status.get("isActiveForSale")
    if not active or status.get("label") == "Coming Soon":
        raise InactiveListing("Listing is no longer active")
    return {"description": (home.get("description") or {}).get("value"), "photos": photos(home)}
