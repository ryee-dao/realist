"""EveryHome's regional search cards include an explicit list date and brokerage status."""
import re
from datetime import datetime
from html import unescape

from ..pages import facts, photo_urls, zip_of

NAME = "EveryHome"
HOST = "https://www.everyhome.com"
PATHS = {"philadelphia": "/Home-Search/"}
SAMPLE = True  # one search page, sampled
MAX_PAGES = 1


def search_url(city, number):
    return HOST + PATHS[city]


def search(page, city, zone):
    cards = re.split(r"<div class=['\"]thumb col-lg-", page.html)[1:]
    if not cards:
        raise ValueError("Missing EveryHome listing cards")
    rows = []
    for card in cards:
        tour = re.search(r"data-stat='A'[^>]*data-address='([^']+)'", card)
        posted = re.search(r"Listed on (\w+ \d{1,2}, \d{4})", card)
        offer = re.search(r"href='(https://www\.everyhome\.com/Home/[^']+)'[^>]*>\$([\d,]+)</a>", card)
        if not (tour and posted and offer and re.search(r", Philadelphia, PA \d{5}$", tour[1])):
            continue
        images = re.findall(r"data-src='([^']+)'", card)
        broker = re.search(r"Listed by:\s*([^<]+)", card)
        rows.append({"url": offer[1], "source": NAME, "address": unescape(tour[1]),
                     "price": int(offer[2].replace(",", "")), "date": datetime.strptime(posted[1], "%b %d, %Y").date().isoformat(),
                     "photos": photo_urls(images, HOST + "/wee_pics/"), "broker": unescape(unescape(broker[1])).strip() if broker else None,  # published double-escaped
                     **facts(zip_code=zip_of(tour[1]))})
    return rows


def detail(page, url):
    if page.metadata.get("og:url") != url:
        raise ValueError("EveryHome property URL changed")
    description = re.search(r"<p class='descript'>(.*?)</p>", page.html, re.S)
    return {"description": unescape(re.sub("<[^>]+>", " ", description[1])).strip() if description else page.metadata.get("og:description"),
            "photos": photo_urls([page.metadata.get("og:image")], HOST + "/wee_pics/"),
            "galleryUrl": next((link for link in page.links if link and link == url.replace("/Home/", "/Photo-Gallery/")), None),
            **home_facts(page.html)}


# ---- a property-page link built from a street address (the backfill's fallback; engine/live_listings.py) --------
#
# EveryHome's property links are the street address spelled out: number (the first of a range), direction and street
# type in full, the unit as "Unit-<id>", then city, state and ZIP: /Home/954-North-5th-Street-Philadelphia-
# Pennsylvania-19123. built_url gives that link for an address, or None when the address does not fit the pattern.
# A built link is only a guess: the page it opens is used only when it names the same home (same_home).
STATES = {"philadelphia": ("Philadelphia", "Pennsylvania")}
DIRECTIONS = {"N": "North", "S": "South", "E": "East", "W": "West", "NORTH": "North", "SOUTH": "South", "EAST": "East",
              "WEST": "West"}
STREET_TYPES = {"ST": "Street", "STREET": "Street", "AVE": "Avenue", "AV": "Avenue", "AVENUE": "Avenue", "RD": "Road",
                "ROAD": "Road", "DR": "Drive", "DRIVE": "Drive", "PL": "Place", "PLACE": "Place", "LN": "Lane",
                "LANE": "Lane", "CT": "Court", "COURT": "Court", "TER": "Terrace", "TERR": "Terrace",
                "TERRACE": "Terrace", "BLVD": "Boulevard", "BOULEVARD": "Boulevard", "CIR": "Circle", "CIRCLE": "Circle",
                "PKWY": "Parkway", "PARKWAY": "Parkway", "SQ": "Square", "SQUARE": "Square", "WAY": "Way",
                "ALY": "Alley", "ALLEY": "Alley", "WALK": "Walk", "ROW": "Row", "MEWS": "Mews", "PIKE": "Pike"}
UNIT_WORDS = {"#", "UNIT", "APT", "APARTMENT", "STE", "SUITE"}


def _word(token):
    if re.fullmatch(r"\d+(?:ST|ND|RD|TH)", token.upper()):
        return token.lower()                     # "49Th" -> "49th"
    return token.capitalize() if token.isupper() or token.islower() else token


def built_url(address, zip_code, city="philadelphia"):
    """The EveryHome property link the address would have, or None (no street number, no ZIP, a character the
    pattern cannot spell, or no street type to end the street on)."""
    if city not in STATES or not isinstance(address, str) or not re.fullmatch(r"\d{5}(?:-\d{4})?", str(zip_code or "")):
        return None   # the ZIP ends the link: only digits may go into it
    street = unescape(address).split(",")[0]
    if "," in address and re.match(r"\s*(?:#|(?:unit|apt|apartment|suite|ste)\b)", address.split(",")[1], re.I):
        street += " " + address.split(",")[1]   # "2306 W Chicago, Unit 3, ..."
    street = re.sub(r"\s+(?:philadelphia)\s*$", "", street.replace("#", " # "), flags=re.I)
    tokens = street.split()
    if len(tokens) < 3 or not re.fullmatch(r"\d+(?:-\d+)?", tokens[0]):
        return None
    number, rest = tokens[0].split("-")[0], tokens[1:]
    stop = next((i for i, t in enumerate(rest) if t.upper() in UNIT_WORDS), len(rest))
    name, unit = rest[:stop], [t for t in rest[stop:] if t.upper() not in UNIT_WORDS]
    ends = [i for i, t in enumerate(name) if i > 0 and t.upper() in STREET_TYPES]
    if not ends:
        return None
    end = ends[-1]
    extra = name[end + 1:]                       # after the type: a repeated direction ("Ave E") or a bare unit ("31", "B")
    extra = [t for t in extra if t.upper() not in DIRECTIONS]
    if extra and not unit and len(extra) == 1 and re.fullmatch(r"[A-Za-z0-9]{1,5}", extra[0]):
        unit = extra
    elif extra:
        return None
    words = [DIRECTIONS[name[0].upper()]] if name[0].upper() in DIRECTIONS and end > 1 else []
    words += [_word(t) for t in name[len(words):end]] + [STREET_TYPES[name[end].upper()]]
    if len(unit) > 1 or any(not re.fullmatch(r"[A-Za-z0-9]+", w) for w in words + unit):
        return None
    parts = [number] + words + (["Unit", unit[0].upper()] if unit else []) + list(STATES[city]) + [str(zip_code)[:5]]
    return f"{HOST}/Home/" + "-".join(parts)


def same_home(detail_page, address, zip_code, price=None, tolerance=0.1):
    """True when an opened EveryHome page (a built link) names this home: its ZIP, its street number and street name
    in the page's own address (og:title or the address heading), and, when the page shows a price, one within
    `tolerance` of ours."""
    html = detail_page.html
    shown = " ".join(filter(None, [detail_page.metadata.get("og:title"), detail_page.metadata.get("og:description")]))
    match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    shown = unescape(re.sub("<[^>]+>", " ", (match[1] if match else "") + " " + shown))
    tokens = (address or "").split(",")[0].split()
    if not tokens or str(zip_code)[:5] not in shown:
        return False
    number = tokens[0].split("-")[0]
    name = next((t for t in tokens[1:] if t.upper() not in DIRECTIONS and not re.fullmatch(r"\d+\w*", t)), "")
    if not re.search(rf"\b{re.escape(number)}\b", shown) or not name or name.lower() not in shown.lower():
        return False
    if price:
        found = re.search(r"\$\s?([\d,]{5,})", shown) or re.search(r"\$\s?([\d,]{5,})", html)
        if found and abs(int(found[1].replace(",", "")) - price) > tolerance * price:
            return False
    return True


def home_facts(html):
    details = {unescape(k).strip(): unescape(v).strip() for k, v in
               re.findall(r"<div class='detl col-xs-6'>([^<]*)</div><div class='detl col-xs-6'>([^<]*)</div>", html)}
    full, partial = (details.get(k, "").replace(",", "") for k in ("Full Baths", "Partial Baths"))
    baths = int(full) + 0.5 * int(partial or 0) if full.isdigit() and (partial or "0").isdigit() else None
    lat = re.search(r"Lattitude : (-?[\d.]+)<", html)
    lon = re.search(r"Longitude : (-?[\d.]+)<", html)
    return facts(details.get("Bedrooms"), baths, details.get("Interior SqFt"), None,
                 lat[1] if lat else None, lon[1] if lon else None)


def gallery(page):
    urls = re.findall(r"""<img[^>]+\bsrc=['"]([^'"]+)['"][^>]*\balt=['"]image\d+""", page.html, re.I)
    return photo_urls(urls, ("https://bright-media01.prd.brightmls.com/", HOST + "/"))
