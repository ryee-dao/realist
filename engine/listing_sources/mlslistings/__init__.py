"""MLSListings, the public site of a Northern California listing service, server-renders county searches newest first.

Each results page lists about 30 homes with price, status, facts and "N Days on Site" (the list date is today less
that). A property page's light markdown view (?view=md, which the site documents for automated readers in its
llms.txt) carries a metadata block with the county and coordinates. robots.txt (read live on 2026-12-03) disallows
only /mymlslistings/ for every agent and sets no Crawl-delay; the reader keeps its own long gap anyway.

The property page also carries the listing's photo links (its schema.org "image" list), the full remarks and, for
income properties, a unit table with each unit's bedrooms. Like every other reader's, these go only into the harvest's
own snapshots (git-ignored locally, the sealed cache in CI): photo links feed the photo hold (engine/photo_hold.py) and
are never published; the remarks feed the description tags and, for 30 days, the site's listing-detail file. Whether
anything from this source is published at all is the per-place switch in engine/listing_sources/publishing.py.
"""
import json
import re
from datetime import datetime, timedelta
from html import unescape

from ..bay_area import address_parts, in_place
from ..pages import InactiveListing, facts, number

NAME = "MLSListings"
HOST = "https://www.mlslistings.com"
# The county search as the site's own county link redirects to it (criteria: county, for sale, newest first). The
# page number is in the path; each page links the next with the same criteria.
CRITERIA = {
    "san-francisco": ("san-francisco-county",
                      "H4sIAAAAAAAACnWPwUrEMBCGX2WZq41M09K0uYmu4Emh9QEm2akbWNIlmcou4rtLtB48eBz-7_v55wMyU_LH18xp5BN7CUt8OoDFakvKAX"
                      "One91po6h1XrX9fFCu1rXqB3Zz4zwZZ-DXmPgiYGGkuHtMFH3IftndL2uU6x9mup4ZLPwkz-mFUshHqEASxUzfSzbErcU8hSwhvo1Csmaw"
                      "cOclvDNU4BOT8ANJYTXqTtVaYTNhY_VgUd_2xuBQtzeIFrE0UZb9hf0qXL77X-k35fMLa9uEcSgBAAARuwH5t6rXjaRL4b2JIv93p322A"
                      "A18yvVRNvrZoVQpZg"),
    "alameda": ("alameda-county",
                "H4sIAAAAAAAACnWPsU7EMBBEfwVtS4w2ceLk3CGguAqkCx-wtjecpZBD9gbdCfHvyBAKCuo3bzTzAZkp-eNz5nTgmb3E07IPYLHayD6AhX"
                "7yU-0mUnpwrWoNaTUEJNV1dfA9Okemg19j5LOAhduZXjnQ1d1pXeTyh46XNwYLP-QxPVGK-QgVSKIl0_eGLeLWYs4xS1xeDkKy5lLtJb4z"
                "VOATk_A9Sck22BhVNwr1iNpqY9v2ptGDGZr-GtEilibK8nBmvwqXX_8ru035_AJOI70vIgEAAAPicfSMX98F_aDvmqGypAEy2LuZOnid9_"
                "EVjoUY4k2G"),
}
PATHS = {city: f"/Search/Result/{slug}/1?view=list&criteria={criteria}" for city, (slug, criteria) in CRITERIA.items()}
DATE_ORDERED = True       # newest first: the harvest stops at the first page past the window
MAX_PAGES = 4             # per scheduled run; about 120 homes, a few days of either place
HTTP_ONLY = True          # plain HTTP with the honest agent, never the browser transport
REQUEST_INTERVAL = 3      # seconds between requests to this host, plus up to JITTER more (owner, 2026-12-03: "go faster")
JITTER = 2
DETAIL_LIMIT = 40         # property pages per run (photo links, coordinates and county; never-read homes first)
NOT_HOMES = re.compile(r"commercial|land|lot\b|business|parking|boat|timeshare", re.I)
OPEN = {"active", "new", "back on market", "price change"}


def search_url(city, number):
    slug, criteria = CRITERIA[city]
    return f"{HOST}/Search/Result/{slug}/{number}?view=list&criteria={criteria}"


def today_in(zone):
    return datetime.now(zone).date()


def _fact(card, label):
    match = re.search(r'<strong class="info-item-value[^"]*">\s*([^<]*?)\s*</strong>\s*'
                      r'<span class="info-item-label[^"]*">\s*' + re.escape(label) + r"\s*</span>", card)
    return match[1] if match else None


def baths(text):
    """ "4/1" is four full baths and one half bath; "2" is two."""
    full, _, half = str(text or "").partition("/")
    if not full.strip().isdigit() or (half and not half.strip().isdigit()):
        return None
    return int(full) + 0.5 * int(half or 0)


def search(page, city, zone):
    cards = page.html.split("<!-- Listing Result Card -->")[1:]
    if not cards and "Listing Result Card" not in page.html:
        raise ValueError("Missing MLSListings result cards")
    today = today_in(zone)
    rows = []
    for card in cards:
        link = re.search(r'href="(/property/[a-z0-9]+/[a-z0-9-]+/\d+)"', card)
        address = re.search(r'<h5 class="card-title[^"]*"><a [^>]*\btitle="([^"]+)"', card)
        price = re.search(r'<strong class="listing-price[^"]*">\s*\$([\d,]+)\s*</strong>', card)
        status = re.search(r'status-marker[^"]*">\s*([^<]+?)\s*<', card)
        days = re.search(r">\s*(\d+) Days? on Site\s*<", card)
        kind = re.search(r'listing-type[^>]*>\s*([^<]+?)\s*<', card)
        if not (link and address and price and status and days):
            continue
        address = re.sub(r"\s+", " ", unescape(address[1])).strip()
        town, state, zip_code = address_parts(address)
        kind = unescape(kind[1]) if kind else None
        if (status[1].strip().lower() not in OPEN or not in_place(city, zip_code, town, state)
                or (kind and NOT_HOMES.search(kind))):
            continue
        broker = re.search(r"Broker:</span>\s*<strong[^>]*>\s*([^<]+?)\s*<", card)
        rows.append({"url": HOST + link[1], "address": address, "price": int(price[1].replace(",", "")),
                     "date": (today - timedelta(days=int(days[1]))).isoformat(), "source": NAME, "photos": [],
                     "summary": None, "broker": unescape(broker[1]) if broker else None,
                     **facts(_fact(card, "Bd"), baths(_fact(card, "Ba")), number(_fact(card, "Sq Ft"), 1), kind,
                             zip_code=zip_code)})
    return rows


def detail_url(url):
    """The property page's markdown view: the canonical URL without its trailing listing key, plus ?view=md."""
    return re.sub(r"/\d+$", "", url) + "?view=md"


def metadata(html):
    match = re.search(r"<!-- llm:section=metadata -->.*?^---\s*$(.*?)^---\s*$", html, re.S | re.M)
    if not match:
        raise ValueError("Missing MLSListings listing metadata")
    out = {}
    for line in match[1].splitlines():
        key, sep, value = line.partition(":")
        if sep and re.fullmatch(r"[a-z_]+", key.strip()):
            value = value.strip()
            out[key.strip()] = unescape(value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value)
    return out


def detail(page, url):
    meta = metadata(page.html)
    if meta.get("listing_id", "").lower() != url.split("/property/", 1)[-1].split("/", 1)[0].lower():
        raise ValueError("Property no longer matches this listing")
    if meta.get("status", "").strip().lower() not in OPEN:
        raise InactiveListing("Listing is no longer active for sale")
    county = meta.get("county", "")
    if county and county not in ("San Francisco County", "Alameda County"):
        raise InactiveListing(f"Listing is in {county}")
    full, half = number(meta.get("baths_full")), number(meta.get("baths_half"))
    beds = number(meta.get("beds"), 1) or unit_beds(page.html)
    out = facts(beds, (full + 0.5 * (half or 0)) if full else None,
                number(meta.get("sqft_living"), 1), None, meta.get("lat"), meta.get("lng"), meta.get("zip"))
    out["photos"] = photos(page.html)
    out["description"] = remarks(page.html)
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def _section(html, name):
    match = re.search(r"<!-- llm:section=" + re.escape(name) + r" -->(.*?)<!-- /llm:section -->", html, re.S)
    return match[1] if match else ""


def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def photos(html):
    """The listing's photo links, in gallery order, from the page's schema.org RealEstateListing "image" list."""
    for raw in re.findall(r'<script type="application/ld(?:\+|&#x2B;)json">\s*(.*?)\s*</script>', html, re.S):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "RealEstateListing":
            images = data.get("image")
            images = images if isinstance(images, list) else [images]
            urls = [i if isinstance(i, str) else (i or {}).get("url") if isinstance(i, dict) else None for i in images]
            return list(dict.fromkeys(u for u in urls if isinstance(u, str) and u.startswith("https://")))
    return []


def remarks(html):
    """The listing's remarks (its description), as plain text, or None."""
    section = _section(html, "remarks")
    text = _text(re.sub(r"<h2[^>]*>.*?</h2>", " ", section, flags=re.S))
    return text or None


def unit_beds(html):
    """Bedrooms over the unit table of an income property ("Unit Details": Unit #, Sq Ft, Beds, ...), or None when the
    page has no such table or any listed unit's bedrooms are missing."""
    section = _section(html, "property-units")
    table = re.search(r"Unit Details.*?<thead>(.*?)</thead>\s*<tbody>(.*?)</tbody>", section, re.S)
    if not table:
        return None
    heads = [_text(h).lower() for h in re.findall(r"<th[^>]*>(.*?)</th>", table[1], re.S)]
    if "beds" not in heads:
        return None
    col, total = heads.index("beds"), 0
    rows = re.findall(r"<tr>(.*?)</tr>", table[2], re.S)
    for row in rows:
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        beds = number(cells[col]) if col < len(cells) else None
        if beds is None:
            return None
        total += beds
    return total or None
