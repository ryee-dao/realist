"""Northrop Realty's Philadelphia for-sale properties from its public search and map markup."""
import json
import re
from html import unescape

from ..pages import facts, number, photo_urls

NAME = "Northrop Realty"
HOST = "https://thegroup.northroprealty.com"
# search_type=Residential: homes for sale only (the unfiltered results mix in rentals, which property_row drops)
PATHS = {"philadelphia": "/?search_city=Philadelphia&search_type=Residential&sortorder=DESC-ListingDate"}
REQUEST_INTERVAL = 5


def search_url(city, number):
    return HOST + PATHS[city]


LISTING = re.compile(r'href="((?:https?://thegroup\.northroprealty\.com)?/listing/([^"/?#]+)/)"', re.I)
PHILADELPHIA = re.compile(r"paph\w*-.+-philadelphia-pa-\d{5}", re.I)


def detail_links(page, city):
    """The search results' Philadelphia listing pages, absolute or site-relative links alike, as absolute URLs.
    When there are none the error says only what the page held in numbers (it is kept in the published harvest
    state), so a changed page can be told from an empty or withheld one."""
    found = LISTING.findall(page.html)
    links = [HOST + "/listing/" + slug + "/" for _, slug in found if PHILADELPHIA.fullmatch(slug)]
    if not links:
        teasers = page.html.count('class="snippet-listings"')
        raise ValueError(f"Missing Philadelphia listings ({len(found)} listing links, {teasers} result lists, "
                         f"{len(page.html) // 1000} kB page)")
    return links


def property_row(page, url):
    match = re.search(r'<details-map\b[^>]*?:listing="([^"]+)"', page.html, re.S)
    if not match:
        raise ValueError("Missing Northrop listing data")
    d = json.loads(unescape(match[1]))
    if (d.get("url_details") != url or d.get("ListingStatus") != "Active" or d.get("ListingType") != "Residential"
            or d.get("AddressCity") != "Philadelphia" or d.get("AddressState") != "PA" or not d.get("Address")
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.get("ListingDate") or "")):
        return None
    return {"source": NAME, "url": url, "address": f"{d['Address']}, Philadelphia, PA {d.get('AddressZipCode') or ''}".strip(),
            "price": number(d["ListingPrice"], 1), "date": d["ListingDate"], "description": d.get("ListingRemarks"),
            "broker": d.get("ListingOffice"), "photos": photo_urls(d.get("thumbnails") or [d.get("ListingImage")],
                                                                   "https://feed-images.rewhosting.com/"),
            **facts(d.get("NumberOfBedrooms"), d.get("NumberOfBathrooms"), d.get("NumberOfSqFt"), d.get("ListingSubType"),
                    d.get("Latitude"), d.get("Longitude"), d.get("AddressZipCode"))}
