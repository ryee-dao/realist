"""Refresh city listing snapshots from public publisher pages, reading one publisher per city per run.

Each run reads, for every city, the eligible publisher that was tried longest ago, and falls through to the
next one only when that read fails or finds nothing. A publisher that refuses a request (HTTP 403/429 or a
bot-check page) is skipped for a growing cool-down. Attempt, success and failure history is kept in
<output>/<city>/harvest-state.json. Each successful read is kept in sources/<provider>/<city>/new-listings.json,
and <city>/listings.json merges every publisher's latest snapshot into one row per home.
"""
import argparse
import http.client
import json
import math
import os
import random
import re
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .listing_sources import (atproperties, coldwell_banker, compass, everyhome, luxury_presence, mlslistings, movoto,
                              northrop, onekey, trulia, urban, weichert)
from .listing_sources.browser import BrowserSession, browser_loader
from .listing_sources import publishing
from .listing_sources.pages import CITIES, Blocked, InactiveListing, fetch, valid_price, zip_of
from .robots import MAX_CRAWL_DELAY, CrawlDelayTooLong

PROVIDERS = {"movoto": movoto, "weichert": weichert, "coldwell_banker": coldwell_banker, "everyhome": everyhome,
             "atproperties": atproperties, "onekey": onekey, "trulia": trulia, "northrop": northrop, "urban": urban,
             "compass": compass,
             # San Francisco and Alameda County: local sites only, plain HTTP (HTTP_ONLY), a long gap between requests
             "mlslistings": mlslistings, "vanguard": luxury_presence.VANGUARD,
             "corcoran_icon": luxury_presence.CORCORAN_ICON, "red_oak": luxury_presence.RED_OAK}
# Paused for direct HTTP. Trulia is eligible when the browser transport is selected.
PAUSED = {"trulia": "answered HTTP 403 to every search page in November 2026"}
PAGE_LIMIT = 8
PROPERTY_LIMIT = 16
MODES = ("for_sale", "sold")
# Retired harvest modes: their old harvest-state slots ("<key>:rent") are dropped on load, so a retired job never
# shows as down or carries a cool-down into another reader. Rentals are read by the rental watch (engine.listing_watch).
RETIRED_MODES = ("rent",)
# The three scheduled harvests rotate the data type as well as the publisher. A source that has not grown a mode
# yet simply keeps serving for_sale, so the schedule never goes empty.
MODE_BY_HOUR = {0: "for_sale", 12: "for_sale", 16: "sold"}
WINDOW_DAYS = 7
KEEP_DAYS = 180     # the merged file keeps a home until its list date is this old (or a publisher says it is off the market)
SLIM_DAYS = 30      # past this age a kept home drops its photo URLs and per-publisher copies of the description
COOL_DOWN_HOURS = (12, 24, 72, 168)  # per job/site, after the first, second and later consecutive refusals
COOL_DOWN_DAYS = (1, 3, 7)  # kept for the sold-photo readers, which still back off in days
ATTENTION_FAILURES = 3
# On a field conflict, the more authoritative source wins. MLS-backed feeds rank above portals, portals above
# single-brokerage sites. Missing fields are always filled from any source.
SOURCE_CONFIDENCE = {"onekey": 4, "atproperties": 4, "coldwell_banker": 3, "weichert": 3,
                     "movoto": 2, "trulia": 2, "compass": 2, "everyhome": 1, "northrop": 1, "urban": 1,
                     "mlslistings": 4, "vanguard": 1, "corcoran_icon": 1, "red_oak": 1}
FACT_FIELDS = ("beds", "baths", "sqft", "type", "lat", "lon", "zip")
DETAIL_FIELDS = ("description", "photos") + FACT_FIELDS
# detailRead: the row was read from the home's own page (a property or detail page), so its description, when it has
# one, is the publisher's full text. A search card's cut-off blurb is only ever kept as `summary`, never `description`.
ENTRY_FIELDS = ("url", "address", "date", "price", "source", "photos", "description", "summary", "broker",
                "detailRead") + FACT_FIELDS
SOURCE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, http.client.HTTPException)


def window(city, now):
    today = now.astimezone(ZoneInfo(CITIES[city][2])).date()
    return (today - timedelta(days=WINDOW_DAYS - 1)).isoformat(), today.isoformat()


def source_modes(source):
    return tuple(getattr(source, "MODES", ("for_sale",)))


def scheduled_mode(now):
    """The data type for this run: for-sale twice a day, then sold."""
    return MODE_BY_HOUR.get(now.astimezone(timezone.utc).hour, "for_sale")


def source_search_url(source, city, number, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.search_url(city, number, mode)
    return source.search_url(city, number)


def source_api_url(source, city, number, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.api_url(city, number, mode)
    return source.api_url(city, number)


def source_detail_api_url(source, url, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.detail_api_url(url, mode)
    return source.detail_api_url(url)


def source_detail_json(source, payload, url, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.detail_json(payload, url, mode)
    return source.detail_json(payload, url)


def source_search(source, page, city, zone, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.search(page, city, zone, mode)
    return source.search(page, city, zone)


def source_detail(source, page, url, mode):
    if getattr(source, "MODE_AWARE", False):
        return source.detail(page, url, mode)
    return source.detail(page, url)


def source_api_headers(source, page, city, number, mode):
    if not hasattr(source, "api_headers"):
        return None
    if getattr(source, "MODE_AWARE", False):
        return source.api_headers(page, city, number, mode)
    return source.api_headers(page, city, number)


def source_api_body(source, city, number, mode):
    if not hasattr(source, "api_body"):
        return None
    if getattr(source, "MODE_AWARE", False):
        return source.api_body(city, number, mode)
    return source.api_body(city, number)


def check_robots(robots, url):
    if robots is not None and not robots.allowed(url):
        raise ValueError(f"robots.txt disallows {url}")


def gap(robots, url, seconds):
    """Seconds to wait before requesting `url`: the reader's own interval, or the host's robots.txt Crawl-delay when
    that is longer. A Crawl-delay over MAX_CRAWL_DELAY (60 s, or "inf") raises CrawlDelayTooLong, a ValueError, so
    the reader treats the host as unavailable instead of sleeping for it (or crashing on an infinite sleep)."""
    delay = getattr(robots, "crawl_delay", None)
    asked = delay(url) if callable(delay) else None
    if asked is not None and not asked <= MAX_CRAWL_DELAY:
        raise CrawlDelayTooLong(f"robots.txt asks for {asked} s between requests")
    return max(seconds, asked or 0)


def interval(source):
    """The reader's own gap between requests to its host: REQUEST_INTERVAL seconds (1 by default) plus up to JITTER."""
    base, jitter = getattr(source, "REQUEST_INTERVAL", 1), getattr(source, "JITTER", 0)
    return base + random.uniform(0, jitter) if jitter else base


def loader_for(source, load):
    """A plain-HTTP reader (HTTP_ONLY) never uses the browser transport: it gets the honest plain fetch instead."""
    return fetch if getattr(source, "HTTP_ONLY", False) and isinstance(load, BrowserSession) else load


def day_counts(rows):
    counts = {}
    for row in rows:
        day = row.get("date")
        if isinstance(day, str):
            counts[day] = counts.get(day, 0) + 1
    return counts


def stop_day_for(record):
    """The older of the two most recent complete days; None until two days have settled."""
    complete = sorted(day for day, entry in (record.get("days") or {}).items()
                      if isinstance(entry, dict) and entry.get("complete"))
    return complete[-2] if len(complete) >= 2 else None


def update_days(record, candidate, city, now):
    """Remember how many rows each day produced. A day is complete after two reads with the same count."""
    _, today = window(city, now)
    days = record.setdefault("days", {})
    for day, count in (candidate.get("days") or {}).items():
        entry = days.setdefault(day, {"count": 0, "stable": 0, "complete": False})
        if entry.get("count") == count:
            entry["stable"] = entry.get("stable", 0) + 1
        else:
            entry["stable"] = 0
            entry["complete"] = False   # a changed count reopens the day
        entry["count"] = count
        entry["checkedAt"] = now.isoformat()
        if day < today and entry["stable"] >= 1:
            entry["complete"] = True
    cutoff = (now - timedelta(days=30)).date().isoformat()
    for day in list(days):
        if day < cutoff:
            del days[day]


def read_properties(source, links, now, load, pause, robots=None, city=None, previous=None, checked=None):
    """Rows from property pages (publishers that publish the list date only there), and the error that stopped them.

    At most PROPERTY_LIMIT pages are read (a source's own PROPERTY_LIMIT when smaller). A source with `unchanged(url,
    earlier)` reuses an earlier read of a page that has not changed since (`previous`: url -> row, or a {"detailAt"}
    marker for a page that gave no row) instead of reading it again. `checked` (a dict) is told when each page was read
    or reused."""
    rows, read = [], 0
    limit = min(PROPERTY_LIMIT, getattr(source, "PROPERTY_LIMIT", PROPERTY_LIMIT))
    unchanged = getattr(source, "unchanged", None)
    for url in links:
        old = (previous or {}).get(url)
        if callable(unchanged) and old is not None and unchanged(url, old):
            if checked is not None:
                checked[url] = old.get("detailAt")
            if old.get("url") == url:
                rows.append(dict(old))
            continue
        if read >= limit:
            continue   # past the budget only earlier reads are reused
        read += 1
        pause(gap(robots, url, interval(source)))
        try:
            check_robots(robots, url)
            page = load(url)
            row = (source.property_row(page, url, city) if getattr(source, "PROPERTY_CITY", False)
                   else source.property_row(page, url))
        except InactiveListing:
            row = None
        except SOURCE_ERRORS as exc:
            print(f"{source.NAME} property page unavailable: {exc}", file=sys.stderr)
            if getattr(exc, "code", None) == 404:
                continue
            return rows, exc
        if checked is not None:
            checked[url] = now.isoformat()
        if row:
            row["detailAt"] = now.isoformat()
            row["detailRead"] = True
            rows.append(row)
    return rows, None


def read_api(source, city, now, load, pause, mode, robots=None):
    """Rows from the publisher's own JSON endpoint, called inside the browser session.

    An adapter opts in with API=True, api_url(city, number) and search_json(payload, city, zone); MODE_AWARE=True
    adds the mode argument to search_url/api_url/search_json. The page parser stays the fallback."""
    zone = ZoneInfo(CITIES[city][2])
    earliest, today = window(city, now)
    limit = min(getattr(source, "MAX_PAGES", PAGE_LIMIT), PAGE_LIMIT)
    rows, pages, days = {}, 0, {}
    skipped = {"date": 0, "price": 0}
    partial = getattr(source, "SAMPLE", False)
    search_page = source_search_url(source, city, 1, mode)
    page = load(search_page)   # mint the session and read the page's CSRF/site-context metadata
    if hasattr(load, "wait") and getattr(source, "API_WAIT_MS", 0):
        load.wait(source.API_WAIT_MS)
    url = source_api_url(source, city, 1, mode)
    for number in range(1, limit + 1):
        payload = load.json(url, page_url=search_page, method=getattr(source, "API_METHOD", "GET"),
                            headers=source_api_headers(source, page, city, number, mode),
                            body=source_api_body(source, city, number, mode))
        candidates = (source.search_json(payload, city, zone, mode)
                      if getattr(source, "MODE_AWARE", False) else source.search_json(payload, city, zone))
        pages += 1
        days.update(day_counts(candidates))
        for row in candidates:
            day = row.get("date")
            if day and not earliest <= day <= today:
                skipped["date"] += 1
            elif not valid_price(row.get("price")):
                skipped["price"] += 1
            else:
                if not day:
                    row["dateUnknown"] = True
                rows.setdefault(row["url"], row)
        next_url = source_api_url(source, city, number + 1, mode)
        if next_url is None or next_url == url:
            break
        if number == limit:
            partial = True
            break
        url = next_url
        pause(gap(robots, url, 1))
    return {"source": source.NAME, "pages": pages, "partial": partial, "interrupted": False, "error": None,
            "skipped": skipped, "transport": "api", "days": days,
            "rows": sorted(rows.values(), key=lambda r: r.get("date") or "", reverse=True)}


def read_source(source, city, now, load, pause, mode="for_sale", robots=None, stop_day=None, previous=None):
    """`previous`: this source's last snapshot for the city, for sources that reuse unchanged property pages."""
    zone = ZoneInfo(CITIES[city][2])
    earliest, today = window(city, now)
    limit = min(getattr(source, "MAX_PAGES", PAGE_LIMIT), PAGE_LIMIT)
    rows, pages, error, days, checked = {}, 0, None, {}, {}
    earlier = {u: {"detailAt": t} for u, t in ((previous or {}).get("checked") or {}).items() if isinstance(t, str)}
    earlier.update({r["url"]: r for r in (previous or {}).get("rows") or [] if isinstance(r, dict) and r.get("url")})
    skipped = {"date": 0, "price": 0}   # rows read but not kept: listed outside the window, or no usable price
    partial, interrupted = getattr(source, "SAMPLE", False), False
    if (getattr(source, "API", False) and hasattr(load, "json") and hasattr(source, "api_url")
            and hasattr(source, "search_json")):
        try:
            check_robots(robots, source_search_url(source, city, 1, mode))
            check_robots(robots, source_api_url(source, city, 1, mode))
            return read_api(source, city, now, load, pause, mode, robots)
        except SOURCE_ERRORS as exc:
            if not hasattr(source, "search"):
                raise   # API-only publisher: there is no page parser to fall back to
            print(f"{city}: {source.NAME} API unavailable, falling back to pages: {exc}", file=sys.stderr)
    url = source_search_url(source, city, 1, mode)
    for number in range(1, limit + 1):
        links = None
        try:
            check_robots(robots, url)
            page = load(url)
            if hasattr(source, "detail_links"):
                links = list(dict.fromkeys(source.detail_links(page, city)))
                candidates, error = read_properties(source, links, now, load, pause, robots, city, earlier, checked)
            else:
                candidates = source_search(source, page, city, zone, mode)
        except SOURCE_ERRORS as exc:
            if not pages:
                raise
            print(f"{city}: {source.NAME} page {number}: {exc}", file=sys.stderr)
            error, candidates = exc, []
        pages += 1
        days.update(day_counts(candidates))
        for row in candidates:
            day = row.get("date")
            if day and not earliest <= day <= today:
                skipped["date"] += 1
            elif not valid_price(row.get("price")):
                skipped["price"] += 1
            else:
                if not day:
                    row["dateUnknown"] = True
                rows.setdefault(row["url"], row)
        if error is not None:
            interrupted = partial = True
            break
        if getattr(source, "DATE_ORDERED", False) and candidates:
            page_dates = [r.get("date") for r in candidates if isinstance(r.get("date"), str)]
            # Newest-first pages: past the window, or past the older of two settled days, there is nothing new.
            if page_dates and (max(page_dates) < earliest or (stop_day and min(page_dates) < stop_day)):
                break
        if links:  # one results page with listings is sampled through its property pages
            partial = True
            break
        next_url = source_search_url(source, city, number + 1, mode)
        if next_url is None or next_url == url:
            break
        linked = urlsplit(next_url)
        if (getattr(source, "LINKED_PAGES", True) and next_url not in page.links and linked.path not in page.links
                and f"{linked.path}?{linked.query}" not in page.links):
            break
        if number == limit:
            partial = True
            break
        url = next_url
        pause(gap(robots, url, interval(source)))
    out = {"source": source.NAME, "pages": pages, "partial": partial, "interrupted": interrupted, "error": error,
           "skipped": skipped, "transport": "page", "days": days,
           "rows": sorted(rows.values(), key=lambda r: r.get("date") or "", reverse=True)}
    if checked:
        out["checked"] = checked
        out["detailsRead"] = sum(1 for t in checked.values() if t == now.isoformat())
    return out


def transport_name():
    return os.environ.get("REALIST_LISTING_TRANSPORT", "patchright")


def is_browser_closed(exc):
    text = str(exc).lower()
    return any(s in text for s in ("connection closed", "target closed", "browser has been closed",
                                   "target page, context or browser has been closed"))


def paused_publishers():
    if transport_name() == "patchright":
        return {key: reason for key, reason in PAUSED.items() if key != "trulia"}
    return PAUSED


def capabilities():
    """What each publisher can be asked for. The runner only requests a mode a source declares."""
    return {key: {"modes": list(source_modes(source)), "api": bool(getattr(source, "API", False))}
            for key, source in PROVIDERS.items()}


def eligible(city, mode="for_sale"):
    """Publishers read for the city. In a public build a source the publish switch withholds for the city
    (engine/listing_sources/publishing.py) is never read: nothing from it could be published anyway."""
    return [key for key, source in PROVIDERS.items()
            if city in getattr(source, "PATHS", CITIES) and mode in source_modes(source) and key not in paused_publishers()
            and not publishing.withheld(key, city)]


def publisher_slot(key, mode):
    """Per job, per site: for-sale keeps the historical key, sold gets its own cooldown record."""
    return key if mode == "for_sale" else f"{key}:{mode}"


def publisher_record(publishers, key, mode):
    return publishers.get(publisher_slot(key, mode)) or {}


def retired_slot(slot):
    """True for a harvest-state slot of a retired mode ("trulia:rent")."""
    return slot.partition(":")[2] in RETIRED_MODES


def drop_retired(publishers):
    """The harvest-state publishers without slots of retired modes (old caches still hold them)."""
    return {slot: record for slot, record in publishers.items() if not retired_slot(slot)}


def rotation(city, publishers, now, requested=None, mode="for_sale"):
    """Publishers to try this run: the least recently attempted first, leaving out those cooling down."""
    if requested:
        return [requested]
    names = eligible(city, mode)
    ready = [k for k in names if (publisher_record(publishers, k, mode).get("coolUntil") or "") <= now.isoformat()]
    return sorted(ready, key=lambda k: (publisher_record(publishers, k, mode).get("lastAttemptAt") or "", names.index(k)))


# Sites run on one platform share its servers and its rate limits: a refusal (403/429/bot check) at one rests every
# site on the platform, in every place, for the same cool-down (the three Bay Area brokerages answered 429 together).
PLATFORMS = {"luxury_presence": ("vanguard", "corcoran_icon", "red_oak")}


def platform_siblings(key):
    return next((members for members in PLATFORMS.values() if key in members), ())


def rest_platform(publishers, key, until, city, why=None, blocks=None):
    """Give every site on `key`'s platform that reads `city` the cool-down `until` (never shortening one) and the
    platform's count of consecutive refusals, so the next refusal anywhere on it earns the next, longer step."""
    if blocks is None:
        blocks = max([(publishers.get(publisher_slot(key, m)) or {}).get("blocks") or 0 for m in MODES])
    for sibling in platform_siblings(key):
        source = PROVIDERS.get(sibling)
        if source is None or city not in getattr(source, "PATHS", CITIES):
            continue
        for mode in source_modes(source):
            record = publishers.setdefault(publisher_slot(sibling, mode), {})
            if until and until > (record.get("coolUntil") or ""):
                record["coolUntil"] = until
                record["blocks"] = max(record.get("blocks") or 0, blocks)
                if sibling != key:
                    record["restedFor"] = why or f"{key} refused"


def share_platform_rests(root, city, publishers, now):
    """Apply cool-downs that a platform's sites earned in the other places' harvests to this place's sites."""
    for other in CITIES:
        if other == city:
            continue
        theirs = read_snapshot(Path(root) / other / "harvest-state.json").get("publishers") or {}
        for slot, record in theirs.items():
            key = slot.split(":")[0]
            until = (record or {}).get("coolUntil") or ""
            if platform_siblings(key) and until > now.isoformat():
                rest_platform(publishers, key, until, city, f"{key} refused in {other}", (record or {}).get("blocks") or 0)


def note_success(record, now, rows):
    record.update(lastSuccessAt=now.isoformat(), lastRows=rows, failures=0, blocks=0, coolUntil=None, lastError=None,
                  failingSince=None)


def note_failure(record, now, exc):
    record["failures"] = record.get("failures", 0) + 1
    if not record.get("failingSince"):   # the first failure since the last good read (engine/source_status.py)
        record["failingSince"] = now.isoformat()
    record["lastError"] = str(exc)[:300]
    if isinstance(exc, Blocked):
        record["blocks"] = record.get("blocks", 0) + 1
        hours = COOL_DOWN_HOURS[min(record["blocks"], len(COOL_DOWN_HOURS)) - 1]
        record["coolUntil"] = (now + timedelta(hours=hours)).isoformat()


def collect(city, now, publishers, previous, requested=None, load=fetch, pause=time.sleep, mode="for_sale", robots=None, store=None,
            on_read=None, earlier=None):
    """The best fresh snapshot for the city. `on_read(key, mode, candidate, exc, record)` is told about every publisher
    tried (record: its harvest-state entry, with any cool-down). `earlier(key, mode)`: that publisher's last snapshot."""
    keys = rotation(city, publishers, now, requested, mode)
    if not keys and mode != "for_sale":
        mode, keys = "for_sale", rotation(city, publishers, now, requested, "for_sale")
    best = None
    for key in keys:
        record = publishers.setdefault(publisher_slot(key, mode), {})
        if (record.get("coolUntil") or "") > now.isoformat() and not requested:
            continue   # rested during this run: another site on its platform refused
        record["lastAttemptAt"] = now.isoformat()
        record["lastMode"] = mode
        try:
            candidate = read_source(PROVIDERS[key], city, now, loader_for(PROVIDERS[key], load), pause, mode, robots,
                                    stop_day_for(record), earlier(key, mode) if earlier else None)
        except SOURCE_ERRORS as exc:
            if is_browser_closed(exc):
                raise   # let the caller restart the browser rather than failing every later publisher
            print(f"{city}: {key} unavailable: {exc}", file=sys.stderr)
            note_failure(record, now, exc)
            if isinstance(exc, Blocked):
                rest_platform(publishers, key, record.get("coolUntil"), city)
            if on_read:
                on_read(key, mode, None, exc, record)
            continue
        candidate["provider"] = key
        candidate["mode"] = mode
        if mode == "sold" and candidate.get("rows"):
            match_record_dates(candidate["rows"], city, store)
        update_days(record, candidate, city, now)
        if on_read:
            on_read(key, mode, candidate, candidate.get("error"), record)
        error = candidate.pop("error")
        if candidate["rows"] and not candidate["interrupted"]:
            note_success(record, now, len(candidate["rows"]))
            best = candidate
            break
        note_failure(record, now, error or ValueError(f"no listings dated in the last {WINDOW_DAYS} days"))
        if isinstance(error, Blocked):
            rest_platform(publishers, key, record.get("coolUntil"), city)
        if best is None or len(candidate["rows"]) > len(best["rows"]):
            best = candidate
    if best is None or not best["rows"]:
        if previous.get("status") == "ready" and (not requested or previous.get("provider") == requested):
            return {**previous, "stale": True}
        return {"status": "unavailable"}
    best.pop("interrupted")
    return {**best, "status": "ready", "asOf": now.isoformat(), "stale": False}


def enrich(snapshot, previous, now, limit, load=fetch, pause=time.sleep, inactive=None, robots=None):
    """Add property-page details to rows that lack them; returns the refusal that stopped it, if any.

    A property page that says the listing is no longer for sale removes the row, and its URL is added to `inactive`."""
    source = PROVIDERS[snapshot["provider"]]
    load = loader_for(source, load)
    limit = getattr(source, "DETAIL_LIMIT", limit) if limit else 0   # a reader's own budget replaces the default
    cached = {row["url"]: row for row in previous.get("rows", [])}
    pending = []
    for row in snapshot["rows"]:
        if row.get("detailAt") or not row.get("date"):
            continue   # an undated row is filled from another source at merge, not from a detail page here
        old = cached.get(row["url"], {})
        if old.get("date") == row.get("date") and old.get("price") == row.get("price"):
            for key in DETAIL_FIELDS + ("detailAt", "detailAttemptAt", "detailRead"):
                if old.get(key) not in (None, "", []) and (key != "photos" or len(old[key]) >= len(row.get(key) or [])):
                    row[key] = old[key]
        if row.get("detailAt", "") < (now - timedelta(hours=12)).isoformat():
            pending.append(row)
    for row in sorted(pending, key=lambda r: r.get("detailAttemptAt", ""))[:limit]:
        row["detailAttemptAt"] = now.isoformat()
        snapshot["detailsRead"] = snapshot.get("detailsRead", 0) + 1
        try:
            page_url = source.detail_url(row["url"]) if hasattr(source, "detail_url") else row["url"]
            pause(gap(robots, page_url, interval(source)))
            check_robots(robots, page_url)
            mode = snapshot.get("mode", "for_sale")
            if (getattr(source, "API", False) and hasattr(load, "json") and hasattr(source, "detail_api_url")
                    and hasattr(source, "detail_json")):
                detail = source_detail_json(source, load.json(source_detail_api_url(source, row["url"], mode),
                                                             page_url=row["url"]), row["url"], mode)
            else:
                detail = source_detail(source, load(page_url), row["url"], mode)
            row.update({k: v for k, v in detail.items() if k in DETAIL_FIELDS and v not in (None, "", [])})
            row["detailAt"] = now.isoformat()
            row["detailRead"] = True
            if detail.get("galleryUrl"):
                pause(gap(robots, detail["galleryUrl"], interval(source)))
                row["photos"] = source.gallery(load(detail["galleryUrl"])) or row["photos"]
        except InactiveListing:
            snapshot["rows"].remove(row)
            if inactive is not None:
                inactive.append(row["url"])
        except SOURCE_ERRORS as exc:
            if is_browser_closed(exc):
                raise
            print(f"{source.NAME} detail unavailable: {exc}", file=sys.stderr)
            if isinstance(exc, Blocked):
                return exc
        except Exception as exc:   # a fault in one listing's handling skips that listing, never the whole harvest
            print(f"{source.NAME} detail skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
    return None


def attention(city, publishers, now):
    """Publishers the owner should look at: paused, cooling down after a refusal, or failing repeatedly."""
    notes = [{"provider": key, "paused": reason} for key, reason in paused_publishers().items()
             if city in getattr(PROVIDERS[key], "PATHS", CITIES)]
    for key, mode in dict.fromkeys((k, m) for m in MODES for k in eligible(city, m)):
        record = publisher_record(publishers, key, mode)
        cooling = (record.get("coolUntil") or "") > now.isoformat()
        if cooling or record.get("failures", 0) >= ATTENTION_FAILURES:
            note = {"provider": key, "failures": record.get("failures", 0),
                    "coolUntil": record.get("coolUntil") if cooling else None,
                    "lastSuccessAt": record.get("lastSuccessAt"), "lastError": record.get("lastError")}
            if mode != "for_sale":
                note["mode"] = mode
            notes.append(note)
    return notes


# ---- one row per home across publishers ----------------------------------------------------------------------

SUFFIXES = {"STREET": "ST", "ST": "ST", "AVENUE": "AVE", "AVE": "AVE", "AV": "AVE", "ROAD": "RD", "RD": "RD",
            "DRIVE": "DR", "DR": "DR", "PLACE": "PL", "PL": "PL", "BOULEVARD": "BLVD", "BLVD": "BLVD", "COURT": "CT",
            "CT": "CT", "LANE": "LN", "LN": "LN", "TERRACE": "TER", "TER": "TER", "TERR": "TER", "PARKWAY": "PKWY",
            "PKWY": "PKWY", "SQUARE": "SQ", "SQ": "SQ", "CIRCLE": "CIR", "CIR": "CIR", "HIGHWAY": "HWY", "HWY": "HWY",
            "PLAZA": "PLZ", "PLZ": "PLZ", "WAY": "WAY", "PIKE": "PIKE", "ALLEY": "ALY", "ALY": "ALY", "WALK": "WALK",
            "ROW": "ROW", "PARK": "PARK", "LOOP": "LOOP", "TRAIL": "TRL", "TRL": "TRL", "TURNPIKE": "TPKE", "TPKE": "TPKE",
            "EXPRESSWAY": "EXPY", "EXPY": "EXPY", "CRESCENT": "CRES", "CRES": "CRES", "MEWS": "MEWS"}
DIRECTIONS = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "N": "N", "S": "S", "E": "E", "W": "W",
              "NORTHEAST": "NE", "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW", "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW"}
UNIT_WORDS = {"APT", "APARTMENT", "UNIT", "#", "STE", "SUITE", "FL", "FLOOR", "RM", "ROOM"}


# ZIP prefixes (Queens, Brooklyn, western Nassau) where "84-27" can be one house number rather than a range
QUEENS_ZIPS = ("110", "111", "112", "113", "114", "116")


def _address_parts(address, zip_code=None):
    """(number, street words, the street's core words, unit, ZIP) for a street address, or None.

    The core is the street without its suffix and trailing direction ("BELMAR" for "Belmar Ter" or "Belmar Street"),
    used only to spot one home listed under two suffixes (see fold_variants)."""
    if not isinstance(address, str) or not address.strip():
        return None
    text = unescape(address).upper()
    zip_code = zip_code or zip_of(text)
    segments = text.split(",")
    head = segments[0]
    if len(segments) > 1 and re.match(r"\s*(?:#|(?:UNIT|APT|APARTMENT|SUITE|STE)\b)", segments[1]):
        head += " " + segments[1]  # the unit after a comma: "2306 W Chicago, Unit 3, Chicago, IL"
    head = re.sub(r"[^\w#\s-]", " ", head).replace("#", " # ")
    tokens = head.split()
    if not tokens or not re.match(r"\d", tokens[0]):
        return None
    # A hyphenated number is one Queens-style house number ("84-27 Parsons Blvd" is 8427, "121-61 Flatlands Ave" in
    # Brooklyn is 12161) in a QUEENS_ZIPS code when its second part has two digits, or, with no ZIP known, when both
    # parts are short. Elsewhere it is a range ("743-747", "2429-31", Manhattan's "20-26"): its first number.
    queens = re.fullmatch(r"(\d{1,3})-(\d{1,3}[A-Z]?)", tokens[0])
    if queens and (str(zip_code).startswith(QUEENS_ZIPS) and re.fullmatch(r"\d\d[A-Z]?", queens[2]) if zip_code else True):
        number = queens[1] + queens[2]
    else:
        number = re.match(r"\d+[A-Z]?", tokens[0])[0]
    rest = tokens[1:]
    while rest and re.fullmatch(r"0+", rest[0]):
        rest = rest[1:]  # a stray "00" after the number: "2001 00 Hamilton St #1516"
    # The street ends at its last suffix word before any unit word; a Movoto-style city name may follow it.
    stop = next((i for i, t in enumerate(rest) if t in UNIT_WORDS), len(rest))
    ends = [i for i in range(1, stop) if rest[i] in SUFFIXES]
    end = ends[-1] + 1 if ends else stop
    trailing = None
    if ends and end < stop and rest[end] in DIRECTIONS:
        trailing = DIRECTIONS[rest[end]]
        end += 1
    street = [SUFFIXES[t] if ends and i == ends[-1] else re.sub(r"^(\d+)(?:ST|ND|RD|TH)$", r"\1", DIRECTIONS.get(t, t))
              for i, t in enumerate(rest[:end])]
    if trailing and len(street) > 1 and street[0] == trailing:
        street.pop()  # "1906 E Allegheny Ave E Philadelphia": the direction repeated after the suffix
        trailing = None
    if stop < len(rest):
        unit = next((t for t in rest[stop + 1:] if t not in UNIT_WORDS), None)
    elif end < len(rest) and re.search(r"\d", rest[end]) and len(rest[end]) <= 6:
        unit = rest[end]  # an unlabelled unit after the street: "2429 N Front St 31"
    else:
        unit = None
    if not street:
        return None
    # "St Marks Ave" and "Saint Marks Ave": a leading ST (after any direction) is Saint, never the suffix
    lead = 1 if len(street) > 2 and street[0] in DIRECTIONS.values() else 0
    if len(street) > lead + 1 and street[lead] == "ST":
        street[lead] = "SAINT"
    unit = re.sub(r"[^A-Z0-9]", "", unit or "").lstrip("0") or None
    if unit is None and re.fullmatch(r"\d+[A-Z]", number):
        number, unit = number[:-1], number[-1]  # "271E Signs Rd" is "271 Signs Rd # E"
    core = street[:len(street) - (trailing is not None) - bool(ends)]
    return number, street, core, unit, zip_code


def home_key(address, zip_code=None):
    """A publisher-independent key for a street address: number, street, unit and ZIP code.

    "220 S Green Street #4S, Chicago, IL 60607" and "220 South Green St Unit 4S Chicago, IL 60607" share a key.
    Queens-style house numbers ("84-27", in a QUEENS_ZIPS code) are joined; elsewhere a range ("2429-31", "743-747")
    keeps its first number. A stray "00" after the number and a trailing direction repeating the leading one are dropped.
    """
    parts = _address_parts(address, zip_code)
    if parts is None:
        return None
    number, street, _, unit, zip_code = parts
    return " ".join([number] + street) + (f" #{unit}" if unit else "") + (f" {zip_code}" if zip_code else "")


def street_core(address, zip_code=None):
    """Number, street without suffix or trailing direction, unit and ZIP: the same home under two suffixes shares it.
    None without a ZIP code or a street name (a bare direction is not one)."""
    parts = _address_parts(address, zip_code)
    if parts is None:
        return None
    number, _, core, unit, zip_code = parts
    if not zip_code or not any(w not in DIRECTIONS.values() for w in core):
        return None
    return (number, tuple(core), unit, str(zip_code))


def same_price(a, b):
    return type(a) in (int, float) and type(b) in (int, float) and abs(a - b) <= 0.005 * max(a, b)


def base_key(key):
    return str(key).split(" ~")[0]


def match_record_dates(rows, city, store_root):
    """Give an undated sold row the recorded sale's date when address and price identify exactly one sale."""
    if not store_root:
        return 0
    try:
        from .sold_photos import keys_of, recorded_sales
        sales, _, _ = recorded_sales(store_root)
    except (SystemExit, OSError, ValueError):
        return 0
    by_key = {}
    for sale in sales:
        key, _ = keys_of(sale["address"], sale["zip"])
        if key:
            by_key.setdefault(key, []).append(sale)
    filled = 0
    for row in rows:
        if not row.get("dateUnknown"):
            continue
        key, _ = keys_of(row.get("address") or "", row.get("zip"))
        candidates = [s for s in by_key.get(key, []) if same_price(s["price"], row.get("price"))]
        if len(candidates) == 1:
            row["date"] = candidates[0]["date"]
            row.pop("dateUnknown", None)
            filled += 1
    return filled


def source_confidence(entry):
    return SOURCE_CONFIDENCE.get(entry.get("provider"), 0)


MIN_GALLERY = 3       # photo links a home needs before the photo reader looks at it (listing_analysis.MIN_PHOTOS)
MIN_TEXT = 40         # characters a description needs to be worth summarising (listing_summary.MIN_TEXT_CHARS)
# What some publishers write on a property page that has no description of its own.
PLACEHOLDER_TEXT = re.compile(r"\s*(?:no (?:property )?description\b[^.]{0,60}\.?|none|n/?a|tbd|coming soon)\W*", re.I)


def full_text(text):
    """True for a usable description: not missing, not a known "no description" placeholder, not a stub."""
    return (isinstance(text, str) and len(text.strip()) >= MIN_TEXT
            and PLACEHOLDER_TEXT.fullmatch(text) is None)


def text_rank(text):
    """Sort key for choosing a home's description: a usable full text first, then the longer one."""
    return (full_text(text), len(text) if isinstance(text, str) else 0)


def fullest(row, *others):
    """Give `row` the largest photo gallery and the fullest description among itself, `others` (rows) and every copy
    in its `sources`, whichever publisher is listed first."""
    pool = [row, *others, *(e for e in row.get("sources") or [] if isinstance(e, dict))]
    photos = max((p.get("photos") or [] for p in pool), key=len)
    if len(photos) > len(row.get("photos") or []):
        row["photos"] = list(photos)
    text = max((p.get("description") for p in pool), key=text_rank)
    if text_rank(text) > text_rank(row.get("description")):
        row["description"] = text
    return row


def merge_home(key, entries):
    entries.sort(key=lambda e: e["asOf"], reverse=True)  # the most recent read first
    # An undated row (for example Compass) borrows a date only from another source at the same price.
    dated = [e for e in entries if e.get("date")]
    for entry in entries:
        if not entry.get("date"):
            twin = next((e for e in dated if same_price(e.get("price"), entry.get("price"))), None)
            if twin is not None:
                entry["date"] = twin["date"]
                entry.pop("dateUnknown", None)
    dated = [e for e in entries if e.get("date")]
    if not dated:
        return None   # genuinely missing: skip rather than invent a date
    latest = entries[0]
    gallery = max(entries, key=lambda e: len(e.get("photos") or []))
    text = max(entries, key=lambda e: text_rank(e.get("description")))
    ranked = sorted(entries, key=lambda e: (source_confidence(e), e.get("asOf") or ""), reverse=True)
    row = {"key": key, "url": latest["url"], "address": latest["address"], "date": min(e["date"] for e in dated),
           "price": latest["price"], "source": latest["source"], "photos": gallery.get("photos") or [],
           "description": text.get("description"), "summary": next((e["summary"] for e in ranked if e.get("summary")), None),
           "broker": next((e["broker"] for e in ranked if e.get("broker")), None)}
    for field in FACT_FIELDS:
        # Fill from any source; on a conflict the higher-confidence source wins.
        value = next((e[field] for e in ranked if e.get(field) is not None), None)
        if value is not None:
            row[field] = value
    row["sources"] = entries
    return row


VARIANT_METERS = 150  # two rows whose coordinates are farther apart than this are never folded as one home


def _meters(a, b):
    try:
        lat1, lon1, lat2, lon2 = (math.radians(float(v)) for v in (a["lat"], a["lon"], b["lat"], b["lon"]))
    except (KeyError, TypeError, ValueError):
        return None
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def same_home(a, b):
    """Whether two rows whose addresses differ only in street suffix or trailing direction (one street_core) are one
    home: one price, no publisher listing them under different URLs at different prices, and, when both rows have
    coordinates, no more than VARIANT_METERS apart."""
    if not same_price(a.get("price"), b.get("price")):
        return False
    far = _meters(a, b)
    if far is not None and far > VARIANT_METERS:
        return False
    for ea in a.get("sources") or []:
        for eb in b.get("sources") or []:
            if (isinstance(ea, dict) and isinstance(eb, dict) and ea.get("provider") == eb.get("provider")
                    and ea.get("url") != eb.get("url")
                    and not same_price(ea.get("price", a.get("price")), eb.get("price", b.get("price")))):
                return False
    return True


def _core(row):
    return street_core(row.get("address"), row.get("zip"))


def fold_variants(rows):
    """Merge rows that are one home whose publishers disagree on the street suffix ("5502 Belmar Ter" and "5502 Belmar
    Street", same ZIP, unit and price; see same_home). The kept key is the one with the most publishers, then one
    without a "~n" slot, then the lexicographically first. Rows without a street_core pass through."""
    out, groups = [], {}
    for r in rows:
        core = _core(r)
        if core is None:
            out.append(r)
        else:
            groups.setdefault(core, []).append(r)
    for group in groups.values():
        group.sort(key=lambda r: (-len({e.get("provider") for e in r["sources"]}), " ~" in r["key"], r["key"]))
        clusters = []
        for r in group:
            home = next((c for c in clusters if all(same_home(m, r) for m in c)), None)
            if home is None:
                clusters.append([r])
            else:
                home.append(r)
        for c in clusters:
            if len(c) == 1:
                out.append(c[0])
                continue
            entries = []
            for e in (e for m in c for e in m["sources"]):
                twin = next((x for x in entries if x["provider"] == e["provider"]
                             and (x["url"] == e["url"] or same_price(x.get("price"), e.get("price")))), None)
                if twin is None:
                    entries.append(e)
                elif len(e.get("photos") or []) > len(twin.get("photos") or []):
                    entries[entries.index(twin)] = e
            out.append(merge_home(c[0]["key"], entries))
    return out


def merge_city(root, city, now, inactive=(), mode="for_sale"):
    """One row per home: every publisher's latest snapshot read within the last WINDOW_DAYS, plus every home kept from
    the previous merged file, so homes accumulate while they are on the market.

    Each run reads one publisher's newest pages, so an older home simply stops being seen; that alone never drops it.
    Each row carries `firstSeen` and `lastSeen` (when a publisher's read last listed it). A home is dropped when its
    list date is over KEEP_DAYS old, or when a property page said it is no longer for sale (`inactive` URLs, kept in
    `offMarket` so another publisher's older snapshot does not bring it back). Homes listed over SLIM_DAYS ago lose
    their photo URLs and per-publisher descriptions to keep the file small.
    """
    _, today = window(city, now)
    earliest = (datetime.fromisoformat(today) - timedelta(days=KEEP_DAYS)).date().isoformat()
    slim_before = (datetime.fromisoformat(today) - timedelta(days=SLIM_DAYS)).date().isoformat()
    name = "new-listings.json" if mode == "for_sale" else f"new-{mode}-listings.json"
    output = "listings.json" if mode == "for_sale" else "sold-listings.json"
    previous = read_snapshot(root / city / output)
    off = {u: d for u, d in (previous.get("offMarket") or {}).items() if isinstance(d, str) and d >= earliest}
    off.update({u: today for u in inactive})
    cutoff = (now - timedelta(days=WINDOW_DAYS)).isoformat()
    homes, publishers = {}, {}
    for path in sorted((root / "sources").glob(f"*/{city}/{name}")):
        snapshot, provider = read_snapshot(path), path.parts[-3]
        if snapshot.get("status") != "ready" or (snapshot.get("asOf") or "") < cutoff:
            continue
        if publishing.withheld(provider, city):
            continue   # a public build: not merged, so no count or scorecard is derived from it either
        publishers[provider] = {"source": snapshot.get("source"), "asOf": snapshot["asOf"], "partial": snapshot.get("partial"),
                                "rows": 0, "requests": snapshot.get("pages", 0) + snapshot.get("detailsRead", 0)}
        if isinstance(snapshot.get("skipped"), dict):
            publishers[provider]["skipped"] = snapshot["skipped"]
        for row in snapshot.get("rows") or []:
            if not (isinstance(row, dict) and row.get("url") and valid_price(row.get("price"))):
                continue
            date = row.get("date")
            if date and not earliest <= date <= today:
                continue
            entry = {"provider": provider, "asOf": snapshot["asOf"],
                     **{k: row[k] for k in ENTRY_FIELDS if row.get(k) not in (None, "", [])}}
            if not date:
                entry["dateUnknown"] = True
            key = home_key(row.get("address"), row.get("zip")) or row["url"]
            # Two URLs from one publisher at one address are two homes only when their prices differ (units listed
            # without a unit number). At the same price it is one home under two links (a publisher's search and
            # property pages can link it differently), and the entry with the larger gallery is kept.
            slot, n, twin = key, 1, None
            while True:
                mine = [e for e in homes.get(slot, []) if e["provider"] == provider]
                twin = next((e for e in mine if same_price(e.get("price"), entry.get("price"))), None)
                if twin is not None or not mine:
                    break
                n += 1
                slot = f"{key} ~{n}"
            if twin is not None:
                if len(entry.get("photos") or []) > len(twin.get("photos") or []):
                    homes[slot][homes[slot].index(twin)] = entry
                continue
            homes.setdefault(slot, []).append(entry)
            publishers[provider]["rows"] += 1
    # Source scorecard: how many rows were the only copy of a home, and how many duplicated another publisher.
    for entries in homes.values():
        providers = {e["provider"] for e in entries}
        for entry in entries:
            stat = publishers.get(entry["provider"])
            if stat is not None:
                stat["duplicate" if len(providers) > 1 else "unique"] = \
                    stat.get("duplicate" if len(providers) > 1 else "unique", 0) + 1
    fresh = fold_variants([row for key, entries in homes.items() if (row := merge_home(key, entries)) is not None])
    rows = carry_forward(fresh, previous.get("rows") or [], off, earliest)
    apply_backfill(rows, read_snapshot(root / city / BACKFILL_FILE).get("pages") or {})
    for r in rows:
        if r["date"] < slim_before:
            slim(r)
    rows.sort(key=lambda r: (r["date"], r.get("address") or ""), reverse=True)
    merged = {"status": "ready", "city": city, "mode": mode, "asOf": now.isoformat(),
              "from": min((r["date"] for r in rows), default=today), "through": today, "keepDays": KEEP_DAYS,
              "publishers": publishers, "entries": sum(len(r["sources"]) for r in rows), "homes": len(rows),
              "seenThisWeek": len(fresh), "offMarket": off, "rows": rows}
    return public_view(merged, city)   # unchanged unless this is a public build and a source is withheld here


def _urls(row):
    return {row.get("url")} | {e.get("url") for e in row.get("sources") or [] if isinstance(e, dict)}


def public_row(row, city, public=None):
    """The row as the sources the publish switch allows for `city` describe it, or None when only withheld sources
    had it. A row with a withheld source's entry is rebuilt with merge_home from the other entries alone, so no fact,
    date, gallery or description of the withheld source survives; firstSeen/lastSeen come from the kept entries."""
    if not isinstance(row, dict):
        return None
    entries = [e for e in row.get("sources") or [] if isinstance(e, dict)]
    kept = [e for e in entries if not publishing.entry_withheld(e, city, public)]
    if not entries:
        return None if publishing.row_withheld(row, city, public) else row
    if len(kept) == len(entries) and not publishing.row_withheld(row, city, public):
        return row
    if not kept or not all(e.get("url") and valid_price(e.get("price")) and e.get("address") for e in kept):
        return None   # the kept copies cannot describe the home on their own (e.g. slimmed seed entries)
    kept = [dict(e, asOf=e.get("asOf") or "") for e in kept]
    out = merge_home(row.get("key") or kept[0].get("url"), kept)
    if out is None:
        return None
    seen = sorted(e["asOf"] for e in kept if e.get("asOf"))
    if seen:
        out["firstSeen"], out["lastSeen"] = seen[0], seen[-1]
    for k in ("seeded", "inSnapshot"):
        if k in row:
            out[k] = row[k]
    return out


def public_view(doc, city, public=None):
    """A merged listings document (merge_city's) with every withheld source removed (public_row per home; the
    source's publisher entry, counts and off-market links dropped). Unchanged when nothing is withheld."""
    if not publishing.withheld_sources(city, public) or not isinstance(doc, dict):
        return doc
    rows = [r for r in (public_row(x, city, public) for x in doc.get("rows") or []) if r is not None]
    out = dict(doc, rows=rows)
    if isinstance(doc.get("publishers"), dict):
        out["publishers"] = {k: v for k, v in doc["publishers"].items()
                             if not publishing.withheld(k, city, public)
                             and not (isinstance(v, dict) and publishing.withheld(v.get("source"), city, public))}
    if isinstance(doc.get("offMarket"), dict):
        out["offMarket"] = {u: d for u, d in doc["offMarket"].items() if not publishing.withheld(u, city, public)}
    if "homes" in doc:
        out["homes"] = len(rows)
    if "entries" in doc:
        out["entries"] = sum(len(r.get("sources") or []) for r in rows)
    if "seenThisWeek" in doc:
        cutoff = doc.get("asOf", "")[:10]
        out["seenThisWeek"] = min(doc["seenThisWeek"], len(rows)) if cutoff else len(rows)
    if "seeded" in doc:
        out["seeded"] = sum(1 for r in rows if r.get("seeded"))
    if rows:
        out["from"] = min(r["date"] for r in rows if r.get("date")) if any(r.get("date") for r in rows) else doc.get("from")
    return out


def carry_forward(fresh, previous, off, earliest):
    """Fresh rows get firstSeen/lastSeen; earlier rows not read again are kept unless too old or off the market.

    An earlier row whose key no address of its own produces any more (home_key changed) is re-keyed first. An earlier
    row for a home already kept, at the same address or one differing only in suffix (same_home), is folded into it."""
    by_key, by_url = {}, {}
    for old in previous:
        if isinstance(old, dict) and old.get("key"):
            rekey(old)
            by_key[old["key"]] = old
            for u in _urls(old):
                by_url[u] = old
    out, used = [], set()
    for row in fresh:
        if _urls(row) & set(off):
            continue
        seen = [e["asOf"] for e in row["sources"] if e.get("asOf")]
        old = by_key.get(row["key"]) or next((by_url[u] for u in _urls(row) if u in by_url), None)
        if old is not None:
            used.add(id(old))
            row["date"] = min(row["date"], old.get("date") or row["date"])
            # the copies other publishers gave earlier (not in this week's reads) stay with the home, so a fresh search
            # card (a Trulia thumbnail and blurb, say) never replaces another publisher's full text or gallery
            have = _urls(row)
            row["sources"] = row["sources"] + [e for e in old.get("sources") or [] if isinstance(e, dict)
                                               and e.get("url") and e["url"] not in have and e["url"] not in off]
            fullest(row, old)
        row["firstSeen"] = min([s for s in [(old or {}).get("firstSeen")] + seen if s])
        row["lastSeen"] = max(seen + [(old or {}).get("lastSeen") or ""])
        out.append(row)
    keys = {r["key"] for r in out}
    by_base, by_core = {}, {}

    def index(r):
        by_base.setdefault(base_key(r["key"]), []).append(r)
        core = _core(r)
        if core is not None:
            by_core.setdefault(core, []).append(r)

    for r in out:
        index(r)
    for old in previous:
        if (not isinstance(old, dict) or id(old) in used or not old.get("url")
                or (old.get("date") or "") < earliest or _urls(old) & set(off)):
            continue
        seen = [e.get("asOf") for e in old.get("sources") or [] if isinstance(e, dict) and e.get("asOf")]
        old.setdefault("firstSeen", min(seen) if seen else None)
        old.setdefault("lastSeen", max(seen) if seen else None)
        # an earlier row for an address already kept at the same price is that home under another link: fold it in
        twin = (next((r for r in by_base.get(base_key(old["key"]), []) if same_price(r.get("price"), old.get("price"))), None)
                or next((r for r in by_core.get(_core(old), []) if same_home(r, old)), None))
        if twin is not None:
            twin["date"] = min(twin["date"], old.get("date") or twin["date"])
            twin["firstSeen"] = min([x for x in (twin.get("firstSeen"), old.get("firstSeen")) if x], default=None)
            twin["lastSeen"] = max([x for x in (twin.get("lastSeen"), old.get("lastSeen")) if x], default=None)
            fullest(twin, old)
            have = _urls(twin)
            twin["sources"] = twin.get("sources", []) + [e for e in old.get("sources") or []
                                                         if isinstance(e, dict) and e.get("url") not in have]
            continue
        if old.get("key") in keys:
            continue   # a home read again under this key, at another price
        out.append(old)
        index(old)
    return out


def rekey(row):
    """Give a stored row the key the current home_key gives its address, when no address it holds still produces its
    key (a stored "743747 S MILDRED ST 19147" becomes "743 S MILDRED ST 19147"); a "~n" slot is kept."""
    key = str(row.get("key"))
    base, sep, slot = key.partition(" ~")
    zip_code = row.get("zip")
    held = [(row.get("address"), zip_code)] + [(e.get("address"), e.get("zip") or zip_code)
                                               for e in row.get("sources") or [] if isinstance(e, dict)]
    current = {home_key(a, z) for a, z in held}
    new = home_key(row.get("address"), zip_code)
    if new and base not in current and base != row.get("url"):
        row["key"] = new + sep + slot


def slim(row):
    """Drop what an older home no longer needs: photo URLs and the per-publisher photo lists and descriptions."""
    row.pop("photos", None)
    for e in row.get("sources") or []:
        if isinstance(e, dict):
            e.pop("photos", None)
            e.pop("description", None)


# ---- files ---------------------------------------------------------------------------------------------------

def read_snapshot(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_snapshot(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(snapshot, tmp, separators=(",", ":"), allow_nan=False)
    os.replace(tmp.name, path)


def resolve_mode(city, mode, store=None):
    """The scheduled mode when any publisher supports it, else for_sale (so a run is never empty)."""
    if mode == "for_sale" or (mode == "sold" and not store):
        return "for_sale"
    return mode if eligible(city, mode) else "for_sale"


class WatchBuffer:
    """The for-sale side of the listing watch (engine.listing_watch, --watch DIR). Reads are collected during the
    harvest and applied afterwards (apply), so the watch's replay never runs on the harvest's time, and any watch
    failure is logged once, in one line naming no source, and never fails the harvest. Each read is logged as a
    sampled read: per-listing history (first/last seen, asking price) but never absence."""

    def __init__(self, directory):
        self.directory, self.calls, self.broken, self._cools = Path(directory), [], False, None

    def fail(self, exc):
        if not self.broken:
            print(f"listing watch: not updated this run ({type(exc).__name__})", file=sys.stderr, flush=True)
        self.broken = True

    def host_cooldowns(self, now):
        """{source: coolUntil} for hosts any watch reader (the rental reader too) saw refuse, still cooling."""
        if self._cools is None:
            try:
                from .listing_watch import peek_cooldowns
                self._cools = {slot[5:]: until for slot, until in peek_cooldowns(self.directory).items()
                               if slot.startswith("host:")}
            except Exception as exc:
                self.fail(exc)
                self._cools = {}
        return {key: until for key, until in self._cools.items() if until > now.isoformat()}

    def recorder(self, city, now):
        def on_read(key, mode, candidate, exc, record=None):
            if self.broken or mode != "for_sale":
                return
            try:
                rows = [{"id": r["url"], "url": r["url"], "address": r.get("address"), "price": r.get("price"),
                         "listedAt": r.get("date"), **{k: r[k] for k in FACT_FIELDS if r.get(k) is not None}}
                        for r in (candidate or {}).get("rows") or []]
                pages = (candidate or {}).get("pages", 0)
                self.calls.append({
                    "source": key, "city": city, "started": now, "ended": datetime.now(timezone.utc), "rows": rows,
                    "expected": (pages + 1 if candidate.get("interrupted") else pages) if candidate else None,
                    "pages": pages,
                    "refusal": str(getattr(exc, "code", None) or "bot-check") if isinstance(exc, Blocked) else None,
                    "error": str(exc)[:300] if exc else None,
                    "coolUntil": (record or {}).get("coolUntil") if isinstance(exc, Blocked) else None})
            except Exception as err:
                self.fail(err)
        return on_read

    def apply(self, now=None):
        if self.broken:
            return
        now = now or datetime.now(timezone.utc)
        try:
            from .listing_watch import Watch
            watch = Watch(self.directory, warn=lambda text: print(f"listing watch: {text}", file=sys.stderr))
            for c in self.calls:
                watch.record_read(c["source"], c["city"], "for_sale", "sample", c["started"], c["ended"], c["rows"],
                                  c["expected"], c["pages"], None, c["refusal"], c["error"])
                if c["coolUntil"]:
                    watch.set_source(f"host:{c['source']}", now, coolUntil=c["coolUntil"])
            watch.note_unreadable(now)
            watch.commit(now)
            watch.prune()
            watch.write_views(self.directory / "views")
        except Exception as exc:
            self.fail(exc)


# ---- backfill: finish reading homes already shown ----------------------------------------------------------------
#
# The search pages give a home's basics, one thumbnail and often a cut-off blurb (kept as `summary`); the full text and
# gallery come only from the home's own page, and the harvest opens at most --details of those a run. The backfill goes
# back to homes already in the merged file (inside the SLIM_DAYS display window) that still lack a usable gallery
# (fewer than MIN_GALLERY photo links) or a usable description (none, a placeholder, or only a blurb), and opens their
# own pages through the publishers' existing readers and transport, one request at a time at the reader's usual pace.
# It never searches.
#
# Rotation: each incomplete home gets the sites that can show it, one after another in the same run, until its gallery
# and description are both filled (they may come from different sites; each copy is credited to its own site): the
# links the harvest already holds for it, and a link built from its street address where a site's links are the
# address itself (BUILT_LINKS: EveryHome in Philadelphia). Sites are tried fewest recent refusals first; no site is
# special-cased (Trulia is one of them). A site that gives nothing, a 404, or is resting just means the next site for
# that home. A refusal (403/429/bot check, or robots.txt) ends that site for the whole run with the usual cool-down;
# nothing is ever done to get past one.
#
# Limits: the run's budget counts every page opened (a gallery page too); each site gets at most half of it
# (--backfill-per-source); each link is opened at most BACKFILL_TRIES times, BACKFILL_RETRY_HOURS apart, and never again
# once it gave a gallery and full text, said the home is off the market, or is gone (404, or a built link that is not
# the home). Built links stop for the run after BUILT_MISSES_IN_A_ROW misses in a row.
#
# What a page gave (photo links, description, facts) is kept in <city>/BACKFILL_FILE, private like the snapshots, and
# laid over the matching publisher copy at every merge (a built link adds that site's copy to the home).
# harvest-state.json keeps only counts, dates and outcomes per link (`backfill`), never text.

BACKFILL_FILE = "backfill-details.json"
BACKFILL_TRIES = 2
BACKFILL_RETRY_HOURS = 24
BUILT_MISSES_IN_A_ROW = 5
# Sites whose property links are the street address itself, by place: provider -> its reader module, which offers
# built_url(address, zip, city) and same_home(page, address, zip, price). Other sites' links carry their own ids.
BUILT_LINKS = {"philadelphia": ("everyhome",)}


class NotSameHome(ValueError):
    """A built link opened a page about another home (or no home): its data is not used."""


def backfill_reader(key):
    """True when the publisher has a reader for a home's own page (a detail or property page)."""
    source = PROVIDERS.get(key)
    return source is not None and (hasattr(source, "detail") or hasattr(source, "property_row"))


def entry_settled(entry):
    """True when this publisher copy already came from the home's own page, so reading that page again adds nothing:
    it says so (detailRead), or it has a usable description (only a home's own page gives one), or it comes from a
    reader that reads nothing but property pages and kept something from it (a slimmed seed copy kept nothing)."""
    if entry.get("detailRead") or full_text(entry.get("description")):
        return True
    return bool(not hasattr(PROVIDERS.get(entry.get("provider")), "detail") and backfill_reader(entry.get("provider"))
                and (entry.get("photos") or entry.get("description")))


def backfill_needs(row):
    """(gallery missing, description missing) for a merged row."""
    return len(row.get("photos") or []) < MIN_GALLERY, not full_text(row.get("description"))


def backfill_window(city, now):
    _, today = window(city, now)
    return (datetime.fromisoformat(today) - timedelta(days=SLIM_DAYS)).date().isoformat()


def backfill_candidates(rows, city, now):
    """The homes worth finishing: listed within SLIM_DAYS (the display window, before photo links are dropped), last
    seen within it, and lacking a usable gallery and/or description. Homes missing both come first; newest list date
    first within each group."""
    since = backfill_window(city, now)
    out = []
    for row in rows:
        if not isinstance(row, dict) or (row.get("date") or "") < since:
            continue
        seen = str(row.get("lastSeen") or row.get("firstSeen") or "")[:10]
        if seen and seen < since:
            continue
        gallery, text = backfill_needs(row)
        if gallery or text:
            first = next((e.get("provider") for e in row.get("sources") or [] if isinstance(e, dict)), None)
            out.append({"row": row, "gallery": gallery, "text": text, "first": first or "unknown"})
    out.sort(key=lambda c: str(c["row"].get("key") or ""))
    out.sort(key=lambda c: (c["gallery"] and c["text"], c["row"].get("date") or ""), reverse=True)
    return out


def page_spent(record):
    """True when a link is never to be opened again by the backfill."""
    return bool(record) and (record.get("done") or (record.get("tries") or 0) >= BACKFILL_TRIES)


def page_waiting(record, now):
    """True while a link tried before must wait BACKFILL_RETRY_HOURS before its next try."""
    last = (record or {}).get("lastAt") or ""
    return bool(last) and last > (now - timedelta(hours=BACKFILL_RETRY_HOURS)).isoformat()


def refusal_rank(publishers, key):
    """Fewest recent refusals first, then fewest recent failures, then the more authoritative publisher."""
    record = publisher_record(publishers, key, "for_sale")
    return record.get("blocks") or 0, record.get("failures") or 0, -SOURCE_CONFIDENCE.get(key, 0), key


def built_link(key, row, city):
    """The link `key`'s site would have for the home, built from its street address, or None."""
    reader = PROVIDERS.get(key)
    build = getattr(reader, "built_url", None)
    if key not in BUILT_LINKS.get(city, ()) or not callable(build):
        return None
    try:
        return build(row.get("address"), row.get("zip") or zip_of(row.get("address") or ""), city)
    except (TypeError, ValueError, AttributeError):
        return None


def backfill_options(cand, city, pages, publishers):
    """Every link that could fill the home, in rotation order: [{"key", "url", "built"}]. The links the harvest holds
    (copies not already read from their own page) and the built links of BUILT_LINKS sites that hold no copy of the
    home, sorted by refusal_rank (a held link before a built one at a tie). Links whose tries are spent are left out;
    the second value says whether any were (for the "tries exhausted" count)."""
    row = cand["row"]
    entries = list({e["url"]: e for e in row.get("sources") or []
                    if isinstance(e, dict) and e.get("url") and e.get("provider")}.values())
    held = {e["provider"] for e in entries}
    options = [{"key": e["provider"], "url": e["url"], "built": False} for e in entries
               if backfill_reader(e["provider"]) and not entry_settled(e)]
    for key in BUILT_LINKS.get(city, ()):
        url = built_link(key, row, city) if key not in held else None
        if url and url not in {o["url"] for o in options}:
            options.append({"key": key, "url": url, "built": True})
    live = [o for o in options if not page_spent(pages.get(o["url"]))]
    live.sort(key=lambda o: (refusal_rank(publishers, o["key"])[:2], o["built"], refusal_rank(publishers, o["key"])[2:]))
    return live, len(live) < len(options)


def read_backfill_page(source, key, url, city, load, pause, robots, gallery_ok, verify=None):
    """One home's own page through the publisher's existing reader (as enrich and read_properties read them). Returns
    (detail fields, requests made). `verify(page)`, for a built link, must confirm the page is the home before anything
    is read from it (else NotSameHome). Raises what the reader raises."""
    page_url = source.detail_url(url) if hasattr(source, "detail_url") else url
    pause(gap(robots, page_url, interval(source)))
    check_robots(robots, page_url)
    if hasattr(source, "detail") and not (verify is None and getattr(source, "API", False) and hasattr(load, "json")
                                          and hasattr(source, "detail_api_url") and hasattr(source, "detail_json")):
        page = load(page_url)
        if verify is not None and not verify(page):
            raise NotSameHome("the page is about another home")
        detail = source_detail(source, page, url, "for_sale")
    elif hasattr(source, "detail"):
        detail = source_detail_json(source, load.json(source_detail_api_url(source, url, "for_sale"), page_url=url),
                                    url, "for_sale")
    else:
        page = load(page_url)
        detail = (source.property_row(page, url, city) if getattr(source, "PROPERTY_CITY", False)
                  else source.property_row(page, url)) or {}
    out = {k: v for k, v in detail.items() if k in DETAIL_FIELDS and v not in (None, "", [])}
    if detail.get("galleryUrl") and gallery_ok:
        pause(gap(robots, detail["galleryUrl"], interval(source)))
        check_robots(robots, detail["galleryUrl"])
        try:
            out["photos"] = source.gallery(load(detail["galleryUrl"])) or out.get("photos") or []
        except Blocked as exc:
            exc.partial = (out, 2)   # the property page was read; its gallery page was refused
            raise
        return out, 2
    return out, 1


def apply_backfill(rows, details):
    """Lay what backfill reads gave (<city>/BACKFILL_FILE pages: url -> fields) over the matching publisher copies,
    add the copy a built link found (its "for": the home's links) to its home, then give each row the fullest
    description and the largest gallery among its copies."""
    if not details:
        return rows
    built = {}
    for url, got in details.items():
        if isinstance(got, dict) and got.get("built"):
            for u in got.get("for") or []:
                built.setdefault(u, []).append(url)
    for row in rows:
        urls = _urls(row)
        for url in dict.fromkeys(u for x in urls for u in built.get(x, [])):
            got = details[url]
            if url not in urls and not any(isinstance(e, dict) and e.get("provider") == got.get("provider")
                                           for e in row.get("sources") or []):
                row.setdefault("sources", []).append(
                    {"provider": got.get("provider"), "source": getattr(PROVIDERS.get(got.get("provider")), "NAME", None),
                     "url": url, "asOf": got.get("readAt"), "address": row.get("address"), "price": row.get("price"),
                     "date": row.get("date")})
        touched = False
        for entry in row.get("sources") or []:
            got = details.get(entry.get("url")) if isinstance(entry, dict) else None
            if not isinstance(got, dict):
                continue
            touched = True
            if len(got.get("photos") or []) > len(entry.get("photos") or []):
                entry["photos"] = list(got["photos"])
            if text_rank(got.get("description")) > text_rank(entry.get("description")):
                entry["description"] = got["description"]
            for field in FACT_FIELDS:
                if entry.get(field) is None and got.get(field) is not None:
                    entry[field] = got[field]
                if row.get(field) is None and got.get(field) is not None:
                    row[field] = got[field]
            entry["detailRead"] = True
        if touched:
            fullest(row)
    return rows


def parse_budget(text, cities=CITIES):
    """--backfill: one number for every place ("40") or per place ("philadelphia=60,san-francisco=10"; a place not
    named gets 0)."""
    text = str(text or "0").strip()
    if re.fullmatch(r"\d+", text):
        return {city: int(text) for city in cities}
    out = {city: 0 for city in cities}
    for part in filter(None, (p.strip() for p in text.split(","))):
        city, _, number = part.partition("=")
        if city not in cities or not re.fullmatch(r"\d+", number.strip()):
            raise ValueError(f"bad --backfill entry {part!r}: use NUMBER or CITY=NUMBER,...")
        out[city] = int(number)
    return out


def _bump(counts, *path):
    d = counts
    for k in path[:-1]:
        d = d.setdefault(k, {})
    d[path[-1]] = d.get(path[-1], 0) + 1


def backfill(root, city, rows, publishers, state, now, budget, per_source=None, load=fetch, pause=time.sleep,
             robots=None, inactive=None, dry_run=False, log=None, only=None):
    """Open up to `budget` pages (at most `per_source` per site, default half the budget rounded up) of homes in `rows`
    that are not fully read, rotating each home through its sites until it is filled. Updates `publishers` (refusal
    cool-downs), `state["backfill"]` (per-link tries, the run's counts) and <city>/BACKFILL_FILE, appends off-market
    links to `inactive`, and returns the run's counts. With dry_run nothing is requested or written: the counts and
    the planned first link per home are returned and logged. `only` (a list of home keys, for a supervised local run)
    keeps just those candidates, in that order."""
    log = log or (lambda text: print(text, flush=True))
    per_source = per_source if per_source is not None else math.ceil(budget / 2)
    since = backfill_window(city, now)
    window_urls = set().union(*(_urls(r) for r in rows if isinstance(r, dict) and (r.get("date") or "") >= since))
    stored = (state.get("backfill") or {}).get("pages") or {}
    cands = backfill_candidates(rows, city, now)
    if only is not None:
        rank = {k: i for i, k in enumerate(only)}
        cands = sorted((c for c in cands if c["row"].get("key") in rank), key=lambda c: rank[c["row"]["key"]])
    built_urls = {u for c in cands for k in BUILT_LINKS.get(city, ()) if (u := built_link(k, c["row"], city))}
    keep = window_urls | built_urls
    pages = {u: dict(r) for u, r in stored.items() if u in keep and isinstance(r, dict)}
    overlay_path = Path(root) / city / BACKFILL_FILE
    overlay = {u: d for u, d in (read_snapshot(overlay_path).get("pages") or {}).items()
               if u in window_urls or (isinstance(d, dict) and set(d.get("for") or []) & window_urls)}
    usable = {k for k in eligible(city, "for_sale") if backfill_reader(k)}
    counts = {"candidates": len(cands), "missing": {"gallery": 0, "description": 0, "both": 0}, "bySource": {},
              "read": 0, "requests": 0, "filled": {"gallery": 0, "description": 0, "both": 0}, "partial": 0,
              "empty": 0, "offMarket": 0, "refused": {}, "failed": {}, "remaining": 0,
              "waiting": {"budget": 0, "cap": 0, "day": 0, "resting": 0}, "exhausted": 0, "nothing": 0,
              "budget": budget, "perSource": per_source, "readBySource": {}, "rotated": 0,
              "built": {"opened": 0, "notThere": 0, "gave": 0, "stopped": False}}
    for c in cands:
        counts["missing"]["both" if c["gallery"] and c["text"] else "gallery" if c["gallery"] else "description"] += 1
        counts["bySource"][c["first"]] = counts["bySource"].get(c["first"], 0) + 1
    stopped, used, plan, browser_gone, misses = {}, {}, [], False, 0
    for cand in cands:
        gallery, text = cand["gallery"], cand["text"]
        options, some_spent = backfill_options(cand, city, pages, publishers)
        opened, answered, why, off_market = 0, 0, None, False
        for option in options:
            if not (gallery or text) or browser_gone:
                break
            key, url, built = option["key"], option["url"], option["built"]
            cooling = (publisher_record(publishers, key, "for_sale").get("coolUntil") or "") > now.isoformat()
            if key not in usable or key in stopped or cooling or (built and counts["built"]["stopped"]):
                why = why or "resting"
                continue
            if page_waiting(pages.get(url), now):
                why = "day" if why in (None, "resting") else why
                continue
            source = PROVIDERS[key]
            # a reader whose gallery is a second page (EveryHome) opens a home only with room for both pages, so a
            # home is never left with its description and no gallery because the budget ran out between the two
            cost = 2 if hasattr(source, "gallery") else 1
            if used.get(key, 0) + cost > per_source:
                why = "cap" if why in (None, "resting", "day") else why
                continue
            if counts["requests"] + cost > budget:
                why = "budget"
                if counts["requests"] >= budget:
                    break
                continue
            if dry_run:
                used[key] = used.get(key, 0) + cost
                counts["requests"] += cost
                need = "both" if gallery and text else "gallery" if gallery else "description"
                plan.append({"date": cand["row"].get("date"), "key": cand["row"].get("key"), "missing": need,
                             "source": key + (" (built link)" if built else "")})
                opened += 1
                break   # a dry run plans each home's first site only
            try:   # robots.txt and its Crawl-delay are checked before any request; a refusal there ends the site too
                page_url = source.detail_url(url) if hasattr(source, "detail_url") else url
                gap(robots, page_url, 0)
                check_robots(robots, page_url)
            except ValueError as exc:
                stopped[key] = "robots"
                _bump(counts, "refused", key, "robots")
                why = why or "resting"
                log(f"{city} backfill: {key} stopped for this run (robots.txt: {type(exc).__name__})")
                continue
            record = pages.setdefault(url, {"provider": key, "tries": 0})
            record.update(provider=key, tries=(record.get("tries") or 0) + 1, lastAt=now.isoformat())
            if built:
                record["built"] = True
                counts["built"]["opened"] += 1
            gallery_ok = True   # room for the gallery page was checked above
            verify = None
            if built:
                row = cand["row"]
                verify = lambda page, s=source, r=row: s.same_home(page, r.get("address"), r.get("zip") or zip_of(
                    r.get("address") or ""), r.get("price"))
            got, made, result = None, 1, None
            try:
                got, made = read_backfill_page(source, key, url, city, loader_for(source, load), pause, robots,
                                               gallery_ok, verify)
            except InactiveListing:
                result = "notThere" if built else "offMarket"
            except Blocked as exc:
                got, made = getattr(exc, "partial", (None, 1))
                result = "refused"
                reason = str(getattr(exc, "code", None) or "bot-check")
                _bump(counts, "refused", key, reason)
                slot = publisher_slot(key, "for_sale")
                note_failure(publishers.setdefault(slot, {}), now, exc)
                rest_platform(publishers, key, publishers[slot].get("coolUntil"), city)
                for sibling in platform_siblings(key) or (key,):
                    stopped[sibling] = "refused"
                why = why or "resting"
                log(f"{city} backfill: {key} refused ({reason}); no more {key} pages this run")
            except SOURCE_ERRORS as exc:
                if is_browser_closed(exc):
                    browser_gone = True
                if built:   # a built link that is not there (404) or not this home: never again, never a refusal
                    result = "notThere"
                else:
                    result = "gone" if getattr(exc, "code", None) == 404 else "failed"
                    _bump(counts, "failed", key, result)
                    print(f"{city} backfill: {key} page unavailable: {type(exc).__name__}", file=sys.stderr, flush=True)
            except Exception as exc:   # a fault in one listing's handling skips that listing, never the harvest
                result = "failed"
                _bump(counts, "failed", key, "fault")
                print(f"{city} backfill: {key} page skipped: {type(exc).__name__}", file=sys.stderr, flush=True)
            opened += 1
            answered += result != "refused"
            used[key] = used.get(key, 0) + made
            counts["requests"] += made
            counts["read"] += 1
            counts["readBySource"][key] = counts["readBySource"].get(key, 0) + 1
            if built:
                if result == "notThere":
                    counts["built"]["notThere"] += 1
                    misses += 1
                    if misses >= BUILT_MISSES_IN_A_ROW and not counts["built"]["stopped"]:
                        counts["built"]["stopped"] = True
                        log(f"{city} backfill: built links stopped for this run after {misses} misses in a row")
                elif result != "refused":
                    misses = 0
            if result in ("offMarket", "notThere", "gone"):
                record.update(result=result, done=True)
                if result == "offMarket":
                    counts["offMarket"] += 1
                    if inactive is not None:
                        inactive.append(url)
                    off_market = True
                    break   # a site says the home is no longer for sale: the merge drops it
                continue
            photos, desc = (got or {}).get("photos") or [], (got or {}).get("description")
            gained_gallery = gallery and len(photos) >= MIN_GALLERY
            gained_text = text and full_text(desc)
            if gained_gallery or gained_text:   # kept, and the copy counts as read from now on (entry_settled)
                overlay[url] = {**(got or {}), "provider": key, "readAt": now.isoformat()}
                if built:
                    overlay[url].update(built=True, **{"for": sorted(_urls(cand["row"]) - {None})})
                    counts["built"]["gave"] += 1
            if gained_gallery and gained_text:
                counts["filled"]["both"] += 1
            elif gained_gallery:
                counts["filled"]["gallery"] += 1
            elif gained_text:
                counts["filled"]["description"] += 1
            gallery, text = gallery and not gained_gallery, text and not gained_text
            if result is None:
                result = "filled" if not (gallery or text) else "partial" if gained_gallery or gained_text else "empty"
            if len(photos) >= MIN_GALLERY and full_text(desc):
                record["done"] = True   # the page gave a gallery and full text: never opened again
            record["result"] = result
        if opened > 1:
            counts["rotated"] += 1
        if off_market or not (gallery or text) or (dry_run and opened):
            continue
        if (gallery, text) != (cand["gallery"], cand["text"]):
            counts["partial"] += 1
        elif answered:
            counts["empty"] += 1
        if why in ("budget", "cap", "day", "resting") or browser_gone:
            counts["remaining"] += 1
            counts["waiting"][why or "resting"] += 1
        elif backfill_options(cand, city, pages, publishers)[0]:
            counts["remaining"] += 1     # a link tried this run that may be tried once more after a day
            counts["waiting"]["day"] += 1
        else:
            counts["exhausted" if opened or some_spent else "nothing"] += 1
    if dry_run:
        log(backfill_line(city, counts, dry_run=True))
        for n, step in enumerate(plan, 1):
            log(f"  {n}. {step['date']} {step['missing']} via {step['source']}: {step['key']}")
        counts["plan"] = plan
        return counts
    state["backfill"] = {"pages": pages, "lastRun": {"at": now.isoformat(),
                                                     **{k: v for k, v in counts.items() if k != "plan"}}}
    write_snapshot(overlay_path, {"city": city, "updatedAt": now.isoformat(), "pages": overlay})
    log(backfill_line(city, counts))
    return counts


def backfill_line(city, c, dry_run=False):
    """The run's backfill counts in one line (counts only, never text)."""
    def parts(d):
        return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0])) if v) or "none"

    def nested(d):
        return "; ".join(f"{k} " + ", ".join(f"{r} {n}" for r, n in v.items()) for k, v in sorted(d.items())) or "none"
    m, f, w = c["missing"], c["filled"], c["waiting"]
    head = (f"{city} backfill{' (dry run, no requests)' if dry_run else ''}: budget {c['budget']} pages, "
            f"{c['perSource']} per site; candidates {c['candidates']} (missing both {m['both']}, gallery only "
            f"{m['gallery']}, description only {m['description']}; first source: {parts(c['bySource'])})")
    if dry_run:
        return head + f"; would open {c['requests']} pages; then remaining {c['remaining']} ({parts(w)}); " \
                      f"tries exhausted {c['exhausted']}; nothing left to open {c['nothing']}"
    b = c["built"]
    return (head + f"; read {c['read']} pages ({c['requests']} requests: {parts(c['readBySource'])}); filled "
            f"both {f['both']}, gallery {f['gallery']}, description {f['description']}; homes left partial "
            f"{c['partial']}, empty {c['empty']}; homes that went to a next site {c['rotated']}; built links opened "
            f"{b['opened']}, gave {b['gave']}, not there {b['notThere']}{' (stopped)' if b['stopped'] else ''}; "
            f"off market {c['offMarket']}; refused {nested(c['refused'])}; failed "
            f"{nested(c['failed'])}; remaining {c['remaining']} ({parts(w)}); tries exhausted {c['exhausted']}; "
            f"nothing left to open {c['nothing']}")


def write_state(path, state, publishers, notes, now):
    """harvest-state.json: rotation and cool-downs, plus the backfill's per-page tries (counts and dates only)."""
    doc = {"updatedAt": now.isoformat(), "publishers": publishers, "attention": notes}
    if isinstance(state.get("backfill"), dict):
        doc["backfill"] = state["backfill"]
    write_snapshot(path, doc)


def backfill_merged(root, city, now, merged, publishers, state, budget, per_source, load, pause, robots, inactive,
                    only=None):
    """Run the backfill over the merged homes and merge again when it found anything; never fails the harvest."""
    found = []
    try:
        counts = backfill(root, city, merged.get("rows") or [], publishers, state, now, budget, per_source, load, pause,
                          robots, found, only=only)
    except Exception as exc:
        print(f"{city} backfill: stopped by a fault ({type(exc).__name__}); the harvest carries on",
              file=sys.stderr, flush=True)
        return merged
    if found or any(counts["filled"].values()) or counts["partial"]:
        inactive.extend(found)
        merged = merge_city(Path(root), city, now, inactive, "for_sale")
    return merged


def backfill_only(root, city, now, budget, per_source=None, load=fetch, pause=time.sleep, robots=None, dry_run=False,
                  only=None):
    """The backfill alone, over the merged homes already on disk (no search pages are read)."""
    root = Path(root)
    state_path = root / city / "harvest-state.json"
    state = read_snapshot(state_path)
    publishers = drop_retired(state.get("publishers") or {})
    share_platform_rests(root, city, publishers, now)
    merged = read_snapshot(root / city / "listings.json")
    if not merged.get("rows"):
        print(f"{city} backfill: no merged listings", flush=True)
        return None
    if dry_run:
        return backfill(root, city, merged["rows"], publishers, state, now, budget, per_source, dry_run=True,
                        only=only)
    merged = backfill_merged(root, city, now, merged, publishers, state, budget, per_source, load, pause, robots, [],
                             only)
    notes = attention(city, publishers, now)
    write_state(state_path, state, publishers, notes, now)
    write_snapshot(root / city / "listings.json", merged)
    return (state.get("backfill") or {}).get("lastRun")


def publish(root, city, requested, details, now=None, load=fetch, pause=time.sleep, mode="for_sale", robots=None,
            store=None, watch=None, backfill_budget=0, backfill_per_source=None):
    now = now or datetime.now(timezone.utc)
    mode = resolve_mode(city, mode, store)
    name = "new-listings.json" if mode == "for_sale" else f"new-{mode}-listings.json"
    target, state_path = root / city / name, root / city / "harvest-state.json"
    state = read_snapshot(state_path)
    publishers = drop_retired(state.get("publishers") or {})
    if watch is not None:   # a refusal the rental reader saw at a host pauses the for-sale reads of that host too
        for key, until in watch.host_cooldowns(now).items():
            for slot in {publisher_slot(key, m) for m in MODES}:
                record = publishers.setdefault(slot, {})
                if until > (record.get("coolUntil") or ""):
                    record["coolUntil"] = until
    share_platform_rests(root, city, publishers, now)

    def earlier(key, kind):
        return read_snapshot(root / "sources" / key / city / ("new-listings.json" if kind == "for_sale" else f"new-{kind}-listings.json"))

    snapshot = collect(city, now, publishers, read_snapshot(target), requested, load, pause, mode, robots, store,
                       watch.recorder(city, now) if watch is not None else None, earlier)
    fresh = snapshot["status"] == "ready" and not snapshot["stale"]
    mode = snapshot.get("mode", mode)
    inactive = []
    if fresh:
        per_source = root / "sources" / snapshot["provider"] / city / name
        refused = enrich(snapshot, read_snapshot(per_source), now, details, load, pause, inactive, robots)
        if refused:
            slot = publisher_slot(snapshot["provider"], snapshot.get("mode", mode))
            note_failure(publishers.setdefault(slot, {}), now, refused)
            rest_platform(publishers, snapshot["provider"], publishers[slot].get("coolUntil"), city)
        write_snapshot(per_source, snapshot)
    merged = merge_city(root, city, now, inactive, mode)
    if backfill_budget and mode == "for_sale":
        merged = backfill_merged(root, city, now, merged, publishers, state, backfill_budget, backfill_per_source,
                                 load, pause, robots, inactive)
    notes = attention(city, publishers, now)
    write_snapshot(target, {**snapshot, "attention": notes})
    write_state(state_path, state, publishers, notes, now)
    output = "listings.json" if mode == "for_sale" else "sold-listings.json"
    write_snapshot(root / city / output, merged)
    for note in notes:
        prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "attention: "
        print(f"{prefix}{city}: {note['provider']} " + ", ".join(f"{k}={v}" for k, v in note.items() if k != "provider" and v),
              file=sys.stderr)
    print(f"{city}: {snapshot.get('source', 'unavailable')}, {len(snapshot.get('rows', []))} {mode} listings"
          f" via {snapshot.get('transport', 'page')}{' (stale)' if snapshot.get('stale') else ''}; merged "
          f"{merged['homes']} homes from {merged['entries']} rows of {len(merged['publishers'])} publishers", flush=True)
    return fresh


# ---- seed: carry homes already harvested elsewhere into the hosted store ----------------------------------------

# Only what the site already shows about a home. No description, summary, broker text or photo URLs: the seed is
# stored on a public branch. `signals` are the description's tags by name only ({tag: True}; never the phrase that
# matched, however short), so a seeded home keeps its description tags before the harvest reads its page again.
SEED_FIELDS = ("key", "url", "address", "price", "date", "beds", "baths", "sqft", "type", "lat", "lon", "zip",
               "firstSeen", "lastSeen")
SEED_SOURCE_FIELDS = ("provider", "source", "url", "asOf")


def seed_signals(row):
    """The description's tags for the seed, by name only ({tag: True}, never the phrase they matched): from the row's
    own text when it has one, else those a seeded row carried."""
    from .listing_analysis import signal_names, text_of, text_signals   # late import: the heavier module
    text = text_of(row)
    found = text_signals(text) if text else (row.get("signals") if isinstance(row.get("signals"), dict) else {})
    return signal_names(found)


def seed_row(row):
    out = {k: row[k] for k in SEED_FIELDS if row.get(k) not in (None, "", [])}
    signals = seed_signals(row)
    if signals:
        out["signals"] = signals
    out["source"] = row.get("source")
    out["sources"] = [{k: e[k] for k in SEED_SOURCE_FIELDS if e.get(k)} for e in row.get("sources") or [] if isinstance(e, dict) and e.get("url")]
    if not out.get("lastSeen"):
        seen = [e["asOf"] for e in out["sources"] if e.get("asOf")]
        if seen:
            out["lastSeen"] = max(seen)
            out.setdefault("firstSeen", min(seen))
    return out


def export_seed(root, out_dir, now=None, cities=CITIES):
    """Write <out_dir>/<city>.json: the merged homes still within KEEP_DAYS, slimmed to SEED_FIELDS. Returns counts."""
    now = now or datetime.now(timezone.utc)
    counts = {}
    for city in cities:
        # the seed goes to the public data branch: always without the sources the publish switch withholds
        merged = public_view(read_snapshot(Path(root) / city / "listings.json"), city, public=True)
        _, today = window(city, now)
        earliest = (datetime.fromisoformat(today) - timedelta(days=KEEP_DAYS)).date().isoformat()
        rows = [seed_row(r) for r in merged.get("rows") or []
                if isinstance(r, dict) and r.get("url") and r.get("key") and (r.get("date") or "") >= earliest]
        if not rows:
            continue
        write_snapshot(Path(out_dir) / f"{city}.json", {"city": city, "exportedAt": now.isoformat(), "keepDays": KEEP_DAYS,
                                                       "fields": list(SEED_FIELDS), "homes": len(rows), "rows": rows})
        counts[city] = len(rows)
    return counts


def import_seed(seed_dir, root, now=None, cities=CITIES):
    """Add seed homes the merged file does not already hold (same key or a shared URL), marked `seeded`.

    A home the harvester has is never overwritten, homes past KEEP_DAYS or reported off the market are skipped, and
    importing twice adds nothing. A later read of the same home replaces the stub (merge_city's carry_forward)."""
    now = now or datetime.now(timezone.utc)
    added = {}
    for city in cities:
        seed = read_snapshot(Path(seed_dir) / f"{city}.json")
        if not seed.get("rows"):
            continue
        path = Path(root) / city / "listings.json"
        merged = read_snapshot(path) or {"status": "ready", "city": city, "asOf": now.isoformat(), "publishers": {}, "rows": []}
        rows = merged.setdefault("rows", [])
        _, today = window(city, now)
        earliest = (datetime.fromisoformat(today) - timedelta(days=KEEP_DAYS)).date().isoformat()
        keys = {r.get("key") for r in rows if isinstance(r, dict)}
        urls = set().union(*(_urls(r) for r in rows if isinstance(r, dict))) | set(merged.get("offMarket") or {})
        n = 0
        for r in seed["rows"]:
            r = public_row(r, city, public=publishing.public_build()) if isinstance(r, dict) else r
            if (not isinstance(r, dict) or not r.get("url") or not r.get("key") or (r.get("date") or "") < earliest
                    or not valid_price(r.get("price")) or r["key"] in keys or _urls(r) & urls):
                continue
            rows.append({**{k: r[k] for k in SEED_FIELDS + ("source", "signals") if r.get(k) is not None},
                         "sources": [e for e in r.get("sources") or [] if isinstance(e, dict)], "seeded": True})
            keys.add(r["key"])
            urls |= _urls(r)
            n += 1
        if n:
            rows.sort(key=lambda x: (x.get("date") or "", x.get("address") or ""), reverse=True)
            merged.update(homes=len(rows), entries=sum(len(x.get("sources") or []) for x in rows),
                          seeded=sum(1 for x in rows if x.get("seeded")))
            write_snapshot(path, merged)
        added[city] = n
    return added


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export-seed", type=Path, metavar="DIR", help="write a slimmed seed of the merged listings and stop")
    parser.add_argument("--import-seed", type=Path, metavar="DIR", help="add a seed's homes to the merged listings and stop")
    parser.add_argument("--city", choices=CITIES)
    parser.add_argument("--source", choices=PROVIDERS, help="read this publisher now, ignoring the rotation and cool-downs")
    parser.add_argument("--mode", choices=MODES + ("auto",), default="for_sale",
                        help="data type to read; auto follows the three-a-day schedule (for_sale, for_sale, sold)")
    parser.add_argument("--capture", choices=PROVIDERS, metavar="PROVIDER",
                        help="open the publisher's search page and record its XHR/fetch calls for building an adapter")
    parser.add_argument("--capture-out", type=Path, default=Path("capture"), help="directory for --capture output")
    parser.add_argument("--details", default=20, type=int, help="maximum extra property pages per city, per run")
    parser.add_argument("--backfill", default="0", metavar="N | CITY=N,...",
                        help="after the for-sale read, open up to N own pages of homes already shown that lack a gallery "
                             "or a full description (one number for every place, or per place); default 0: off")
    parser.add_argument("--backfill-per-source", type=int, metavar="N",
                        help="at most N backfill pages per publisher per place (default: half the place's budget, rounded up)")
    parser.add_argument("--backfill-only", action="store_true",
                        help="run only the backfill over the merged listings already in --output (no search pages)")
    parser.add_argument("--backfill-keys", type=Path, metavar="FILE",
                        help="local runs: only the homes whose keys FILE lists (a JSON list, or one key a line), in "
                             "that order")
    parser.add_argument("--backfill-dry-run", action="store_true",
                        help="print each place's backfill candidates and planned order, without any request, and stop")
    parser.add_argument("--output", type=Path, default=Path("web/public/data"))
    parser.add_argument("--store", type=Path, help="harvest store (data-branch checkout) for sold-date matching")
    parser.add_argument("--watch", type=Path, metavar="DIR",
                        help="also log each for-sale read in this listing watch directory (engine.listing_watch)")
    args = parser.parse_args()
    if args.export_seed or args.import_seed:
        chosen = [args.city] if args.city else list(CITIES)
        if args.export_seed:
            print(f"seed written to {args.export_seed}: {export_seed(args.output, args.export_seed, cities=chosen)}")
        else:
            print(f"seed homes added: {import_seed(args.import_seed, args.output, cities=chosen)}")
        sys.exit(0)
    if args.details < 0:
        parser.error("--details must be nonnegative")
    try:
        budgets = parse_budget(args.backfill)
    except ValueError as exc:
        parser.error(str(exc))
    if args.backfill_per_source is not None and args.backfill_per_source < 0:
        parser.error("--backfill-per-source must be nonnegative")
    only = None
    if args.backfill_keys:
        text = args.backfill_keys.read_text()
        only = json.loads(text) if text.lstrip().startswith("[") else [k.strip() for k in text.splitlines() if k.strip()]
    if args.backfill_dry_run:
        for city in [args.city] if args.city else list(CITIES):
            backfill_only(args.output, city, datetime.now(timezone.utc), budgets[city], args.backfill_per_source,
                          dry_run=True, only=only)
        sys.exit(0)
    transport = os.environ.get("REALIST_LISTING_TRANSPORT", "patchright")
    if transport not in ("http", "patchright"):
        parser.error("REALIST_LISTING_TRANSPORT must be http or patchright")
    chosen = [args.city] if args.city else list(getattr(PROVIDERS.get(args.source), "PATHS", CITIES))
    if args.capture:
        source = PROVIDERS[args.capture]
        supported = getattr(source, "PATHS", CITIES)
        city = args.city or next(iter(supported))
        if city not in supported:
            parser.error(f"{args.capture} does not cover {city}")
        if transport != "patchright":
            parser.error("--capture needs REALIST_LISTING_TRANSPORT=patchright")
        mode = scheduled_mode(datetime.now(timezone.utc)) if args.mode == "auto" else args.mode
        url = source_search_url(source, city, 1, mode)
        from .photo_hold import Robots
        with browser_loader() as session:
            check_robots(Robots(), url)
            requests = session.capture(url)
        args.capture_out.mkdir(parents=True, exist_ok=True)
        path = args.capture_out / f"{args.capture}-{city}-{mode}.json"
        write_snapshot(path, {"provider": args.capture, "city": city, "mode": mode, "url": url,
                              "capturedAt": datetime.now(timezone.utc).isoformat(), "requests": requests})
        print(f"captured {len(requests)} XHR/fetch requests from {url} into {path}", flush=True)
        for request in requests:
            body = request.get("body") or ""
            if "json" in (request.get("contentType") or "") or body.lstrip().startswith(("{", "[")):
                print(f"  {request['method']} {request['status']} {request['url']} ({len(body)} bytes)", flush=True)
        sys.exit(0)
    supported = getattr(PROVIDERS.get(args.source), "PATHS", CITIES)
    if args.city and args.city not in supported:
        parser.error(f"{args.source} does not cover {args.city}")
    mode = scheduled_mode(datetime.now(timezone.utc)) if args.mode == "auto" else args.mode
    from .photo_hold import Robots
    robots = Robots()
    print(f"Listing transport: {transport}; mode: {mode}", flush=True)
    watch = WatchBuffer(args.watch) if args.watch else None

    def run_city(city):
        # One browser per city, so a renderer crash cannot take the other cities with it. A crash gets one restart.
        # A city read only by plain-HTTP sources (HTTP_ONLY) never starts the browser.
        keys = [args.source] if args.source else (eligible(city, mode) or eligible(city))
        plain = bool(keys) and all(getattr(PROVIDERS[k], "HTTP_ONLY", False) for k in keys)
        for attempt in (1, 2):
            try:
                with (browser_loader() if transport == "patchright" and not plain else nullcontext(fetch)) as load:
                    if args.backfill_only:
                        backfill_only(args.output, city, datetime.now(timezone.utc), budgets[city],
                                      args.backfill_per_source, load=load, robots=robots, only=only)
                        return True
                    return publish(args.output, city, args.source, args.details, load=load, mode=mode, robots=robots,
                                   store=args.store, watch=watch, backfill_budget=budgets[city],
                                   backfill_per_source=args.backfill_per_source)
            except SOURCE_ERRORS as exc:
                if transport == "patchright" and attempt == 1 and is_browser_closed(exc):
                    print(f"{city}: browser closed; restarting once", file=sys.stderr, flush=True)
                    continue
                raise
        return False

    def safe_city(city):
        # One city's fault is logged and fails the run (so it shows red), but the other cities, the watch segment and
        # the cards are still written.
        # A listing source that refused or failed is not a fault: it is recorded in harvest-state.json, summed up in
        # listing-sources.json (engine/source_status.py) and flagged by the Data pipeline after it deploys. Failing this
        # run for it would also stop that site rebuild (it only follows a successful harvest). A run asked to read
        # one named source (--source) still fails when that source gave nothing fresh.
        try:
            fresh = run_city(city)
        except Exception as exc:
            print(f"{city}: harvest failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return False
        if not fresh and not args.source:
            print(f"{city}: no fresh listings this run (a listing source is unavailable); the run carries on",
                  file=sys.stderr, flush=True)
            return True
        return fresh

    results = [safe_city(c) for c in chosen]
    if watch is not None:   # one segment per run; the Data pipeline seals it into the encrypted vault
        watch.apply()
    if not args.backfill_only:   # a backfill-only run leaves the cards to the next harvest or Data pipeline
        from . import listing_cards   # rebuild the New listings page's cards from the merged files (never fails the run)
        listing_cards.refresh(args.output, chosen)
    sys.exit(0 if all(results) else 1)
