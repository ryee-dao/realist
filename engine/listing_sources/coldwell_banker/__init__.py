"""Coldwell Banker Realty publishes dated offers and galleries in Schema.org markup.

Rentals (engine.listing_watch only, plain HTTP): the Philadelphia rentals index lists every rental, 24 cards a page,
"Newest" first with "Coming Soon" cards pinned to the top, and reports the total. Each card carries the address and
unit, rent, beds, baths, square feet, type, status, listing id, MLS number and coordinates.
"""
import re
from html import unescape
from urllib.parse import urlsplit

from ..pages import facts, number, photo_urls, valid_price

NAME = "Coldwell Banker Realty"
HOST = "https://www.coldwellbankerhomes.com"
PATHS = {"nyc": "/ny/new-york/", "philadelphia": "/pa/philadelphia/", "chicago": "/il/chicago/"}
# A full-enumeration watch (engine.listing_watch). Not in MODES, so the for-sale harvester never reads rentals here.
WATCH = {"rent": {"paths": {"philadelphia": "/pa/philadelphia/rentals/"}, "interval": 12, "jitter": 0.3,
                  "restEvery": 25, "restFor": 60}}
AGO = {"minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}


# The "Newest" results pin every "Coming Soon" home to the top, and those pages never carry an active listing's date.
# In December 2026 there were two to three pages of them (Philadelphia and Chicago), so a page that mixes them with
# active homes is read only when it has at least this many active cards; otherwise the reader goes on to the next page,
# where the newest active homes continue.
MIN_ACTIVE = 8
# A light read (engine/live_listings.py read_light) may open this many search pages to get past the pinned ones; it
# stops at the first page with active homes.
LIGHT_PAGES = 3


def search_url(city, number):
    base = HOST + PATHS[city]
    return base if number == 1 else f"{base}p_{number}/"


def card_statuses(html):
    """pid -> the status each search card states in its summary ("Active", "Coming Soon", ...; None when missing).
    The corner badge is not the status: a pinned "Coming Soon" home can wear a "Price Reduced" badge."""
    out = {}
    for card in html.split(CARD)[1:]:
        pid = _attr(card[:card.find(">")], "data-pid")
        if pid:
            plain = _card_items(card)
            out[pid] = plain[1] if len(plain) > 1 else None
    return out


def detail_links(page, city):
    """Property pages of the active homes on a results page; [] when the page holds only pinned "Coming Soon" homes,
    or too few active ones to be worth a sample while another page follows."""
    collection = next((s for s in page.schema() if s.get("@type") == "CollectionPage"), None)
    if collection is None:
        raise ValueError("Missing Coldwell Banker collection")
    entries = collection["mainEntity"]["itemListElement"]
    statuses = card_statuses(page.html)
    if entries and not statuses:
        raise ValueError("Missing Coldwell Banker result cards")
    # NYC results use individual borough and postal city slugs.
    prefix = HOST + ("/ny/" if city == "nyc" else PATHS[city])
    links = []
    for s in entries:
        url = s.get("url", "")
        pid = re.search(r"/pid_(\d+)/", url)
        if url.startswith(prefix) and pid and statuses.get(pid[1]) != "Coming Soon":
            links.append(url)
    pinned = any(status == "Coming Soon" for status in statuses.values())
    if pinned and len(links) < MIN_ACTIVE and re.search(r'<link\s+rel="next"', page.html):
        return []
    return links


def property_row(page, url):
    home = next((s for s in page.schema() if "RealEstateListing" in s.get("@type", [])), {})
    if not home:
        raise ValueError("Missing Coldwell Banker listing markup")
    offer = home.get("offers", {})
    if (home.get("url") != url or offer.get("availability") != "https://schema.org/InStock"
            or offer.get("priceCurrency") != "USD" or not valid_price(offer.get("price"))):
        return None
    if not re.search(r"<strong>Status:\s*</strong>\s*Active\s*</li>", page.html, re.I):
        return None
    day = home.get("datePosted", "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    images = home.get("image") or []
    if isinstance(images, str):
        images = [images]
    return {"url": url, "source": NAME, "address": home["name"], "price": offer["price"], "date": day,
            "description": unescape(home.get("description") or "") or None,
            "photos": photo_urls((x for x in images if urlsplit(x).hostname in {"m.cbhomes.com", "m1.cbhomes.com"}), "https://"),
            **home_facts(home.get("mainEntity") or {})}


def home_facts(residence):
    features = {f.get("name"): f.get("value") for f in residence.get("amenityFeature") or [] if isinstance(f, dict)}
    geo, address = residence.get("geo") or {}, residence.get("address") or {}
    return facts(residence.get("numberOfBedrooms"), residence.get("numberOfBathroomsTotal"),
                 (residence.get("floorSize") or {}).get("value"), features.get("Property Type") or features.get("Structure Type"),
                 geo.get("latitude"), geo.get("longitude"), address.get("postalCode"))


# ---- rentals index (engine.listing_watch) ---------------------------------------------------------------------

CARD = '<div class="property-snapshot-psr-panel"'


def watch_url(city, mode, number):
    base = HOST + WATCH[mode]["paths"][city]
    return base if number == 1 else f"{base}p_{number}/"


def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment or "")).replace("\xa0", " ")).strip()


def _attr(head, name):
    match = re.search(rf'\b{name}="([^"]*)"', head)
    return unescape(match[1]) if match else None


def _card_items(card):
    """The card's summary list without its "Updated ..." and "MLS #" lines: [type, status, ...]."""
    summary = re.search(r'<div class="description-summary"><ul>(.*?)</ul>', card, re.S)
    items = [_text(x) for x in re.findall(r"<li(?![^>]*updated-info)[^>]*>(.*?)</li>", summary[1], re.S)] if summary else []
    return [x for x in items if not x.upper().startswith("MLS #")]


def watch_page(page, city, mode):
    """{"rows": one dict per card, "total": the reported result count, "lastPage", "hasNext": whether the page links a
    next page (its own <link rel="next">; the reader ends the sweep where it is missing)}. Each row's `updatedAgo` is the
    card's "Updated N hours ago" in seconds (a lower bound on how long it has been listed). Raises ValueError when
    the page does not have the expected shape (no result count, or cards that do not match the page's item list)."""
    html = page.html
    count = re.search(r'class="total-result-count"[^>]*data-count="(\d+)"', html)
    if not count:
        raise ValueError("Missing result count")
    path = WATCH[mode]["paths"][city]
    rows = []
    for card in html.split(CARD)[1:]:
        head = card[:card.find(">")]
        pid, detail = _attr(head, "data-pid"), _attr(head, "data-detailurl")
        # the detail link's town can differ from the index's (a Philadelphia street filed under another town's name), so
        # only the state part of the path is required
        if not (pid and pid.isdigit() and detail and detail.startswith("/" + path.split("/")[1] + "/") and "/pid_" in detail):
            raise ValueError("Unexpected rental card")
        street = re.search(r'<span class="street-address">(.*?)</span>', card, re.S)
        unit = re.search(r'<span class="unit-number">(.*?)</span>', card, re.S)
        place = re.search(r'<span class="city-st-zip[^"]*">(.*?)</span>', card, re.S)
        street, unit, place = _text(street[1]) if street else "", _text(unit[1]) if unit else "", _text(place[1]) if place else ""
        unit = unit.lstrip("#").strip() or None
        address = None
        if street and not street.startswith("["):   # "[Address not provided]"
            address = street + (f" #{unit}" if unit else "") + (f", {place}" if place else "")
        price = re.search(r'class="price-normal">\s*\$([\d,]+)', card)
        summary = re.search(r'<div class="description-summary"><ul>(.*?)</ul>', card, re.S)
        items = [_text(x) for x in re.findall(r"<li(?![^>]*updated-info)[^>]*>(.*?)</li>", summary[1], re.S)] if summary else []
        mls = next((x.split("#", 1)[1].strip() for x in items if x.upper().startswith("MLS #")), None)
        updated = re.search(r'class="updated-info"[^>]*>\s*Updated\s+(\d+|an?)\s+(minute|hour|day|week|month|year)s?\s+ago', card, re.I)
        plain = [x for x in items if not x.upper().startswith("MLS #")]
        badge = re.search(r'class="property-status-indicator-text"[^>]*>([^<]+)', card)
        values = dict(re.findall(r'<li class="([^"]+)"><div class="val">([^<]*)</div>', card))
        status = plain[1] if len(plain) > 1 else None
        rows.append({"id": pid, "mls": mls, "url": HOST + detail, "address": address, "unit": unit,
                     "price": int(price[1].replace(",", "")) if price else None,
                     "status": status, "badge": _text(badge[1]) if badge else None, "pinned": status == "Coming Soon",
                     "updatedAgo": ((int(updated[1]) if updated[1].isdigit() else 1) * AGO[updated[2].lower()]
                                    if updated else None),
                     **facts(values.get("beds") or values.get("bed"), values.get("total-baths") or values.get("total-bath"),
                             values.get("sq.-ft."), plain[0] if plain else None,
                             _attr(head, "data-lat"), _attr(head, "data-lng"),
                             (re.search(r"\b(\d{5})\b", place) or [None, None])[1])})
    listed = next((s for s in page.schema() if s.get("@type") == "CollectionPage"), None)
    expected = (((listed or {}).get("mainEntity") or {}).get("numberOfItems"))
    if expected is not None and number(expected) != len(rows):
        raise ValueError("Rental cards do not match the page's item list")
    pages = [int(n) for n in re.findall(re.escape(path) + r"p_(\d+)/", html)]
    return {"rows": rows, "total": int(count[1]), "lastPage": max(pages) if pages else None,
            "hasNext": re.search(r'<link\s+rel="next"\s+href="[^"]*' + re.escape(path) + r'p_\d+/"', html) is not None}
