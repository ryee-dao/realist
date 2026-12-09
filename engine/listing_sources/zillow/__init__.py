"""Zillow's Philadelphia rental search: watch-only, sampled from the city list.

Zillow server-renders each result page with its Next.js state (`__NEXT_DATA__`): the rows, the reported total and the
page's own order. The public list view caps a search (often at five to nine pages) and hides the rest, so even a small
ZIP/type partition cannot be enumerated reliably. The scheduled watch therefore reads the 24 accessible pages of the
city rental search, one page every 60–120 seconds, as a **sample**: it records price history and cross-checks, never
absence. `absentReads=0` keeps it from blocking another source's removal. A full read (or a `start_url` diagnostic)
still uses ZIP + type partitions and bedroom splits, but is not part of the scheduled watch.

The `/api/`, `/graphql/` and `?searchQueryState=` forms are robots-disallowed; the server-rendered pages are allowed.
Zillow has no MLS number in its search cards, so the watch joins these rows by address and unit.
"""
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

from .. import human
from ..pages import Blocked, facts, number

NAME = "Zillow"
HOST = "https://www.zillow.com"
MODES = ()
WATCH = {"rent": {"paths": {"philadelphia": "/philadelphia-pa/rentals/"},
                  "interval": 90, "jitter": 0.25, "maxPages": 24, "pageSize": 41,
                  "sample": True, "absentReads": 0}}
ZIPS = ("19102", "19103", "19104", "19106", "19107", "19111", "19114", "19115", "19116", "19118", "19119",
        "19120", "19121", "19122", "19123", "19124", "19125", "19126", "19127", "19128", "19129", "19130",
        "19131", "19132", "19133", "19134", "19135", "19136", "19138", "19139", "19140", "19141", "19142",
        "19143", "19144", "19145", "19146", "19147", "19148", "19149", "19151", "19152", "19153", "19154")
TYPES = ("house,townhouse_type", "condo,apartment_duplex_type")
BED_SPLITS = ("0-1_beds", "1-1_beds", "2-2_beds", "3-3_beds", "4-4_beds")
PAGE_SIZE = 41
READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError)


def zip_sample_url(zip_code, number=1):
    """A robots-allowed ZIP rental page, for a manual diagnostic."""
    return f"{HOST}/philadelphia-pa-{zip_code}/rentals/" + ("" if number == 1 else f"{number}_p/")


def watch_url(city, mode, number):
    base = HOST + WATCH[mode]["paths"][city]
    return base if number == 1 else f"{base}{number}_p/"


def partition_url(city, zip_code, type_filter=None, bed_filter=None, number=1):
    path = f"/homes/for_rent/Philadelphia-PA-{zip_code}/"
    for part in (type_filter, bed_filter):
        if part:
            path += f"{part}/"
    return HOST + path + ("" if number == 1 else f"{number}_p/")


def _price(text):
    match = re.search(r"[\d,]+", str(text or ""))
    return int(match[0].replace(",", "")) if match else None


def _row(item, now):
    if not isinstance(item, dict):
        return None
    zpid = item.get("zpid") or item.get("id")
    url = item.get("detailUrl") or ""
    address = item.get("address")
    if not zpid or not url or not address:
        return None
    geo = item.get("latLong") or {}
    building = bool(item.get("isBuilding"))
    units = item.get("units") or []
    prices = [p for p in (_price(unit.get("price")) for unit in units if isinstance(unit, dict)) if p]
    price = number(item.get("unformattedPrice")) or _price(item.get("price"))
    row = {"id": str(zpid), "url": url if url.startswith("http") else HOST + url, "address": address,
           "kind": "building" if building else "unit", "status": "Active",
           **facts(item.get("beds"), item.get("baths"), item.get("area"), None,
                   geo.get("latitude"), geo.get("longitude"), item.get("addressZipcode"))}
    if building:
        if prices:
            row.update(priceLow=min(prices), priceHigh=max(prices))
    elif price:
        row["price"] = int(price)
    days = number(item.get("daysOnZillow"))
    if days is not None and 0 <= days <= 3650:
        row["listedAt"] = (now - timedelta(days=days)).isoformat(timespec="seconds")
    return {k: v for k, v in row.items() if v not in (None, "")}


def watch_page(page, city, mode):
    """Rows, the partition's reported total and whether another page exists."""
    data = page.payload("__NEXT_DATA__")
    state = (((data.get("props") or {}).get("pageProps") or {}).get("searchPageState") or {}).get("cat1") or {}
    results = (state.get("searchResults") or {}).get("listResults") or []
    total = (state.get("searchList") or {}).get("totalResultCount")
    now = datetime.now(timezone.utc)
    rows = [row for item in results if (row := _row(item, now)) is not None]
    return {"rows": rows, "total": number(total) or len(rows), "hasNext": len(results) >= PAGE_SIZE,
            "pageSize": PAGE_SIZE}


def _read_partition(load, city, mode, zip_code, type_filter, bed_filter, scope, known, pause, robots, interval,
                    budget, monotonic, t0, max_pages=None, probe=False):
    """All pages of one partition. Returns (pages, total, complete, refusal, error, refusal_exc)."""
    pages, total, complete, refusal, error, refusal_exc = [], None, True, None, None, None
    page_limit = max_pages or int(WATCH[mode]["maxPages"])
    number = 1
    while True:
        if number > page_limit:
            complete = False
            break
        if monotonic() - t0 + interval > budget:
            return pages, total, False, None, "time budget", None
        url = partition_url(city, zip_code, type_filter, bed_filter, number)
        if robots is not None and not robots.allowed(url):
            return pages, total, False, "robots", f"robots.txt disallows {url}", None
        if number > 1:
            human.delay(pause, interval, WATCH[mode].get("jitter", 0.5))
        try:
            parsed = watch_page(load(url), city, mode)
        except Blocked as exc:
            return pages, total, False, str(exc.code or "bot-check"), exc, exc
        except HTTPError as exc:
            if exc.code in (404, 410):
                return [], 0, True, None, None, None   # this ZIP/type has no search page
            return pages, total, False, None, exc, None
        except READ_ERRORS as exc:
            return pages, total, False, None, exc, None
        pages.append(parsed)
        if total is None:
            total = parsed.get("total")
        if probe and number == 1 and total and int(total) > page_limit * PAGE_SIZE:
            complete = False   # the caller will split this partition by bedrooms
            break
        if not parsed.get("hasNext"):
            break
        if scope == "incremental":
            counted = [row for row in parsed["rows"] if not row.get("pinned")]
            if counted and all(str(row["id"]) in known for row in counted):
                break
        number += 1
    if scope != "incremental" and complete and total is not None:
        complete = len(pages) >= math.ceil(int(total) / PAGE_SIZE)
    return pages, total, complete, refusal, error, refusal_exc


def _read_sequence(load, city, mode, start_url, scope, pause, robots, interval, budget, monotonic, max_pages):
    """One page sequence (the city sample, or a ZIP/type page for a diagnostic). Returns the pages, the reported total
    and the refusal/error state."""
    pages, refusal, error, why = [], None, None, None
    not_found, reached_end, total = False, True, None
    page_limit = max_pages or int(WATCH[mode]["maxPages"])
    t0 = monotonic()
    number = 1
    while True:
        if number > page_limit:
            reached_end = scope == "sample"   # a sample's page cap is its end; a full sequence is cut short
            why = "page cap"
            break
        if number > 1 and monotonic() - t0 + interval > budget:
            error, why, reached_end = "time budget", "time budget", False
            break
        url = start_url + ("" if number == 1 else f"{number}_p/")
        if robots is not None and not robots.allowed(url):
            refusal, error = "robots", "robots.txt disallows the search page"
            break
        if number > 1:
            human.delay(pause, interval, WATCH[mode].get("jitter", 0.5))
        try:
            parsed = watch_page(load(url), city, mode)
            if hasattr(load, "page"):
                human.scroll(load.page, 1)
                human.settle(load, 200, 600)
        except Blocked as exc:
            refusal, error = str(exc.code or "bot-check"), exc
            return {"pages": pages, "total": total, "refusal": refusal, "error": error, "why": why,
                    "notFound": not_found, "reachedEnd": False, "expected": len(pages), "refusalExc": exc}
        except HTTPError as exc:
            not_found, error = exc.code in (404, 410) and number == 1, exc
            break
        except READ_ERRORS as exc:
            error = exc
            break
        pages.append(parsed)
        if total is None:
            total = parsed.get("total")
        if not parsed.get("hasNext"):
            break
        number += 1
    if not pages and error is None and refusal is None:
        error = ValueError("no listings")
    return {"pages": pages, "total": total, "refusal": refusal, "error": error, "why": why,
            "notFound": not_found, "reachedEnd": reached_end and error is None and refusal is None,
            "expected": len(pages)}


def watch_session(load, city, mode, scope, known, pause, robots, interval, budget, monotonic, log, max_pages=None,
                  start_url=None):
    """A sample reads one page sequence (the city page, or `start_url` for a diagnostic). A full read uses ZIP + type
    partitions and splits the large ones by bedrooms; only fully covered partitions contribute to its total."""
    if start_url or scope == "sample":
        return _read_sequence(load, city, mode, start_url or watch_url(city, mode, 1), scope, pause, robots,
                              interval, budget, monotonic, max_pages)
    pages, refusal, error, why = [], None, None, None
    not_found, reached_end, covered_total = False, True, 0
    page_limit = max_pages or int(WATCH[mode]["maxPages"])
    t0 = monotonic()
    for zip_code in ZIPS:
        if refusal is not None or error is not None:
            break
        for type_filter in TYPES:
            if refusal is not None or error is not None:
                break
            part, total, complete, ref, err, ref_exc = _read_partition(
                load, city, mode, zip_code, type_filter, None, scope, known, pause, robots, interval, budget,
                monotonic, t0, page_limit, probe=True)
            if ref is not None or err is not None:
                refusal, error = ref, err
                if ref_exc is not None:
                    return {"pages": pages, "total": covered_total, "refusal": refusal, "error": error,
                            "why": why, "notFound": not_found, "reachedEnd": False, "expected": len(pages),
                            "refusalExc": ref_exc}
                break
            if scope == "incremental":
                pages.extend(part)
                if total:
                    covered_total += int(total)
                continue
            if complete and total is not None and int(total) <= page_limit * PAGE_SIZE:
                pages.extend(part)
                covered_total += int(total)
                continue
            # Too large for the page cap: read bedroom splits and keep the partition only if their union covers it.
            split_pages, seen = list(part), {str(row["id"]) for page in part for row in page["rows"]}
            for bed_filter in BED_SPLITS:
                sub, _, _, ref, err, ref_exc = _read_partition(
                    load, city, mode, zip_code, type_filter, bed_filter, scope, known, pause, robots, interval,
                    budget, monotonic, t0, page_limit)
                if ref is not None or err is not None:
                    refusal, error = ref, err
                    if ref_exc is not None:
                        return {"pages": pages, "total": covered_total, "refusal": refusal, "error": error,
                                "why": why, "notFound": not_found, "reachedEnd": False, "expected": len(pages),
                                "refusalExc": ref_exc}
                    break
                split_pages.extend(sub)
                seen.update(str(row["id"]) for page in sub for row in page["rows"])
            if total is not None and len(seen) >= int(total) - 10:
                pages.extend(split_pages)
                covered_total += int(total)
            else:
                # left unwatched; the read's own run-log line says PARTIAL limit/cap (never the site's name: the
                # rental watch names its sources by code)
                why = why or "partition over page cap"
    if not pages and error is None and refusal is None:
        error = ValueError("no listings")
    return {"pages": pages, "total": covered_total, "refusal": refusal, "error": error, "why": why,
            "notFound": not_found, "reachedEnd": reached_end and error is None and refusal is None,
            "expected": len(pages)}
