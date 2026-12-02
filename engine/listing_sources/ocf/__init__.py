"""OCF Realty's Philadelphia rentals index: watch-only (engine.listing_watch, plain HTTP, mode rent).

Server-rendered cards, 15 a page ("Viewing page N of M"); paging is a GET form, so page N is /rentals/?page=N. Each card
links a unit (/rentals/<slug>/) or a building (/buildings/<slug>/), with the address and unit, neighborhood, rent or a
rent range (like "$1450 - 1990/mo"), "Available: <date>", and beds/baths/square feet for units. There is no total, no
coordinates, no listed date and no listing-service number. "Featured Community" cards sit at the top of page 1; other
grid cards that are not listings (promotions) are ignored.
Not a for-sale publisher: it is not in live_listings.PROVIDERS and the harvester never reads it.
"""
import re
from html import unescape

from ..pages import number

NAME = "OCF Realty"
HOST = "https://www.ocfrealty.com"
MODES = ()   # nothing for the for-sale harvester
WATCH = {"rent": {"paths": {"philadelphia": "/rentals/"}, "fullEveryRun": True, "interval": 8, "jitter": 0.3,
                  "restEvery": 2, "restFor": 30,
                  # about 70 rentals: a sweep counts when it saw all but max(1, 2%) of the recent level
                  "slack": {"share": 0.02, "min": 1},
                  # no stated total, so a card the parser silently missed on the last page cannot be detected:
                  # three counting sweeps (three days) without a listing, instead of two, before it is removed
                  "absentReads": 3}}
ANCHOR = re.compile(r'<a class="(rental[^"]*)" href="([^"]*)"(.*?)</a>', re.S)
LISTING = re.compile(r"https://www\.ocfrealty\.com/(?:rentals|buildings)/[a-z0-9-]+/")


def watch_url(city, mode, number):
    base = HOST + WATCH[mode]["paths"][city]
    return base if number == 1 else f"{base}?page={number}"


def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment or "")).replace("\xa0", " ")).strip()


def _rent(text):
    """(low, high) from "$2,295/mo" or "$1450 - 1990/mo"; (None, None) when it is not a rent."""
    values = [int(v.replace(",", "")) for v in re.findall(r"\d[\d,]*", text or "")]
    if not values or not re.search(r"/\s*mo", text or ""):
        return None, None
    return min(values), max(values)


def watch_page(page, city, mode):
    """{"rows", "total": None (the site states none), "hasNext", "pageCount"}. Raises ValueError when the page does not
    have the expected shape: no "Viewing page N of M", or a page before the last that does not hold the page size the
    page itself selects."""
    html = page.html
    where = re.search(r"Viewing page (\d+) of (\d+)", html)
    size = re.search(r'<select name="per-page">.*?<option value="(\d+)" selected', html, re.S)
    if not where or not size:
        raise ValueError("Missing pagination")
    current, last = int(where[1]), int(where[2])
    rows, others = [], 0
    for classes, url, body in ANCHOR.findall(html):
        if not LISTING.fullmatch(url):
            others += 1   # a grid card that is not a listing (a promotion): ignored, but it fills a slot
            continue
        building = "building" in classes.split()
        title = _text((re.search(r"<h5[^>]*>(.*?)</h5>", body, re.S) or [None, ""])[1])
        if not title or 'class="unit-price"' not in body:
            raise ValueError("Malformed rental card")
        street = title.split(": ", 1)[1] if ": " in title else title
        street = re.sub(r"\s*[–—-]\s*(Unit\b)", r", \1", street)          # "723 S 56th St – Unit B"
        address = f"{street}, Philadelphia, PA" if re.match(r"\d", street) else None
        unit = re.search(r",\s*(?:Unit\s+)?([^,]+)$", street) if "," in street else None
        hood = _text((re.search(r'class="unit-neighborhood">(.*?)</p>', body, re.S) or [None, ""])[1])
        details = _text((re.search(r'class="unit-details">(.*?)</p>', body, re.S) or [None, ""])[1])
        part = dict((k, v) for v, k in re.findall(r"([\d.]+)\s*(bds|ba|hba|sqft)", details))
        low, high = _rent(_text((re.search(r'class="unit-price">(.*?)</p>', body, re.S) or [None, ""])[1]))
        available = _text((re.search(r'class="unit-avail">(.*?)</p>', body, re.S) or [None, ""])[1])
        baths = number(part.get("ba"))
        if baths is not None and number(part.get("hba")):
            baths += 0.5 * number(part["hba"])
        kind = "building" if building else ("commercial" if unit and unit[1].strip().lower() == "commercial" else "unit")
        row = {"id": url[len(HOST):], "url": url, "address": address, "kind": kind,
               "unit": unit[1].strip() if unit and kind == "unit" else None,
               "neighborhood": re.sub(r"\s*-\s*View Building$", "", hood) or None,
               "beds": number(part.get("bds")), "baths": baths, "sqft": number(part.get("sqft"), 1),
               "available": available.split(":", 1)[1].strip() if available.startswith("Available:") else None,
               "pinned": "featured-text" in body}
        if low is not None and (kind == "building" or low != high):
            row.update(priceLow=low, priceHigh=high)   # a range (or a building's "from"): not a unit's rent
        elif low is not None:
            row["price"] = low
        rows.append({k: v for k, v in row.items() if v not in (None, "")})
    if current < last and len(rows) + others != int(size[1]):
        raise ValueError("A page before the last does not hold a full page of cards")
    if not rows and current <= last:
        raise ValueError("No rental cards")
    return {"rows": rows, "total": None, "hasNext": current < last, "pageCount": last}
