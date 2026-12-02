"""RE/MAX's Philadelphia rental search: watch-only, full-enumeration (engine.listing_watch, mode rent).

The search is server-rendered Schema.org: the city page carries a CollectionPage with `numberOfItems` and a list of
up to 24 RealEstateListing entries (MLS number, address, rent, beds, baths, square feet, listing URL). The page's
"next" button loads the next 24 cards in the same browser session. The site is protected by a bot check that a real
headful Chrome (the shared Patchright session) usually passes; when it serves the challenge instead, the read is
refused and the watch cools down rather than guessing.

Full sweeps read the city page from start to end. The MLS number is the same identifier Coldwell Banker uses, so the
watch can join the two sources by MLS before falling back to address and unit.
"""
from urllib.error import HTTPError

from .. import human
from ..pages import Blocked, Page, facts, number

NAME = "RE/MAX"
HOST = "https://www.remax.com"
MODES = ()   # not a for-sale publisher: the harvester never reads it
WATCH = {"rent": {"paths": {"philadelphia": "/homes-for-rent/pa/philadelphia/city/4260000"},
                  "interval": 2.5, "jitter": 0.5, "maxPages": 200, "pageSize": 24, "absentReads": 2}}
READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError)
NEXT = '[data-testid="srp-pagination-next-page"]'


def watch_url(city, mode, number):
    """The city search page. The full sweep uses the per-ZIP pages; this is the session page and the single-page URL."""
    return HOST + WATCH[mode]["paths"][city]


def zip_url(city, zip_code):
    return f"{HOST}/homes-for-rent/pa/philadelphia/zip/{zip_code}"


def _row(item):
    if not isinstance(item, dict):
        return None
    url = item.get("url")
    identifier = item.get("identifier") or {}
    mls = identifier.get("value") if isinstance(identifier, dict) else None
    offer = item.get("offers") or {}
    home = offer.get("itemOffered") or {}
    address = home.get("address") or {}
    street = address.get("streetAddress")
    price = offer.get("price")
    if not url or not street or not isinstance(price, (int, float)) or price <= 0:
        return None
    place = " ".join(part for part in (address.get("addressLocality"), address.get("addressRegion"),
                                       address.get("postalCode")) if part)
    kind = "building" if home.get("@type") in ("ApartmentComplex", "ApartmentBuilding", "Building") else "unit"
    floor = home.get("floorSize") or {}
    row = {"id": str(mls or url), "mls": str(mls) if mls else None, "url": url,
           "address": f"{street}, {place}".strip(", "), "price": int(price), "status": "Active", "kind": kind,
           **facts(home.get("numberOfBedrooms"), home.get("numberOfBathroomsTotal"), floor.get("value"),
                   None, None, None, address.get("postalCode"))}
    return {k: v for k, v in row.items() if v not in (None, "")}


def watch_page(page, city, mode):
    """One page's rows, the ZIP's reported total, and whether the page shows a full set of cards."""
    collection = next((obj for obj in page.schema() if obj.get("@type") == "CollectionPage"), None)
    if collection is None:
        raise ValueError("Missing RE/MAX collection")
    entity = collection.get("mainEntity") or {}
    items = entity.get("itemListElement") or []
    rows = [row for item in items if (row := _row((item or {}).get("item"))) is not None]
    total = number(entity.get("numberOfItems")) or len(rows)
    return {"rows": rows, "total": total, "hasNext": len(items) >= int(WATCH[mode]["pageSize"]),
            "pageSize": int(WATCH[mode]["pageSize"])}


def watch_session(load, city, mode, scope, known, pause, robots, interval, budget, monotonic, log, max_pages=None,
                  start_url=None):
    """Read the city page (or `start_url`, for a diagnostic) page by page, clicking the page's own "next" button.
    Returns the pages, the reported total and the refusal/error state; `reachedEnd` is false if the sequence was cut
    short."""
    pages, refusal, error, why = [], None, None, None
    not_found, reached_end = False, True
    page_limit = max_pages or int(WATCH[mode]["maxPages"])
    t0 = monotonic()
    url = start_url or watch_url(city, mode, 1)
    if robots is not None and not robots.allowed(url):
        return {"pages": [], "total": None, "refusal": "robots", "error": "robots.txt disallows the search page",
                "why": None, "notFound": False, "reachedEnd": False, "expected": 0}
    try:
        page = load(url)
        parsed = watch_page(page, city, mode)
    except Blocked as exc:
        refusal, error = str(exc.code or "bot-check"), exc
        return {"pages": [], "total": None, "refusal": refusal, "error": error, "why": why,
                "notFound": not_found, "reachedEnd": False, "expected": 0, "refusalExc": exc}
    except HTTPError as exc:
        not_found, error = exc.code in (404, 410), exc
        return {"pages": [], "total": None, "refusal": None, "error": error, "why": why,
                "notFound": not_found, "reachedEnd": False, "expected": 0}
    except ValueError as exc:
        # A 200 page without the listing collection is the site's anti-bot shell, not a listing page.
        return {"pages": [], "total": None, "refusal": "bot-check", "error": exc, "why": why,
                "notFound": False, "reachedEnd": False, "expected": 0,
                "refusalExc": Blocked("RE/MAX page had no listing collection", 200)}
    except READ_ERRORS as exc:
        return {"pages": [], "total": None, "refusal": None, "error": exc, "why": why,
                "notFound": False, "reachedEnd": False, "expected": 0}
    total = parsed.get("total")
    pages.append(parsed)
    page_number, seen = 1, {str(row["id"]) for row in parsed["rows"]}
    while parsed.get("hasNext"):
        if page_number >= page_limit:
            why, reached_end = "page cap", False
            break
        if monotonic() - t0 + interval > budget:
            error, why, reached_end = "time budget", "time budget", False
            break
        human.delay(pause, interval, WATCH[mode].get("jitter", 0.5))
        try:
            button = load.page.locator(NEXT)
            if button.count() == 0 or button.first.get_attribute("disabled") is not None:
                break
            if page_number % 3 == 0:
                human.scroll(load.page, 1)   # read a little before turning the page
            before = load.page.url
            human.click(load, button.first)
            # The SPA updates the URL and cards after a server round-trip. Wait for the URL to move on, rather
            # than a fixed sleep, so a slow page is not read twice and a fast one is not delayed.
            for _ in range(20):
                load.wait(250)
                if load.page.url != before:
                    human.settle(load, 300, 700)   # let the cards finish swapping after the route change
                    break
            parsed = watch_page(Page(load.page.content()), city, mode)
        except Blocked as exc:
            refusal, error = str(exc.code or "bot-check"), exc
            return {"pages": pages, "total": total, "refusal": refusal, "error": error, "why": why,
                    "notFound": not_found, "reachedEnd": False, "expected": len(pages), "refusalExc": exc}
        except ValueError as exc:
            return {"pages": pages, "total": total, "refusal": "bot-check", "error": exc, "why": why,
                    "notFound": not_found, "reachedEnd": False, "expected": len(pages),
                    "refusalExc": Blocked("RE/MAX page had no listing collection", 200)}
        except READ_ERRORS as exc:
            error = exc
            reached_end = False
            break
        except Exception as exc:   # a browser timeout or a closed page: partial, not a crash
            error = exc
            reached_end = False
            break
        fresh = [row for row in parsed["rows"] if str(row["id"]) not in seen]
        if not fresh:
            break   # the click did not move: stop rather than count the same cards twice
        pages.append(parsed)
        seen.update(str(row["id"]) for row in fresh)
        page_number += 1
        if scope == "incremental":
            counted = [row for row in parsed["rows"] if not row.get("pinned")]
            if counted and all(str(row["id"]) in known for row in counted):
                return {"pages": pages, "total": total, "refusal": None, "error": None, "why": None,
                        "notFound": False, "reachedEnd": True, "expected": len(pages)}
    if not pages and error is None and refusal is None:
        error = ValueError("no listings")
    return {"pages": pages, "total": total, "refusal": refusal, "error": error, "why": why,
            "notFound": not_found, "reachedEnd": reached_end and error is None and refusal is None,
            "expected": len(pages)}
