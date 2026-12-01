"""One-time download of listing photo galleries for Philadelphia homes that have already sold. Standard library only.

    python3 -m engine.sold_photos --store store                   build the index if needed, then download (resumes)
    python3 -m engine.sold_photos --status                        progress so far
    python3 -m engine.sold_photos --store store --limit 5         download at most 5 more homes, then stop

Why: to learn how much each listing-photo finding moves a price, the tagger needs homes whose sale price is known (the
city's recorded sales in the store) together with the photos the home was sold with. Nothing here tags photos.

Where things go
  Everything taken from a publisher (sitemaps, page URLs, photo URLs, photos, description text) is written only under
  ``--dir`` (default /home/node/.devstate/realist-training, outside the repository). The repository holds code only.
  Layout: state.json (progress, resumable), index/ (cached sitemaps and the address index), homes/<parcel>-<date>/
  (p<position>.jpg and home.json), sold-photos.log when launched with nohup.

Which publisher
  Movoto only. It publishes sold ("Closed") property pages with the sold date, sold price, list date, list price and
  the listing's gallery, lists them in its off-market sitemaps, and its robots.txt allows our reader to fetch those
  pages and the photos. The other Philadelphia readers do not qualify (see SOURCES_OUT).

Matching a sale to a listing (every check must pass, else the home is skipped with the reason logged)
  - The sitemap URL's address and the page's own address both normalise (engine.live_listings.home_key, or the
    suffix-tolerant street_core when the key differs only by street suffix) to the recorded sale's address and ZIP.
  - The page says the home is sold (status Closed / isSold), in Philadelphia, PA.
  - The page's sold date is within DATE_SLACK_DAYS of the recorded sale date, and the page's sold price is within
    PRICE_SLACK of the recorded price. A page that shows no sold date or no sold price is skipped as doubtful.
  - The list date is before the sold date and at most LISTED_MAX_DAYS earlier, so the gallery is from that sale.
  - Every gallery photo URL carries the page's MLS number, so the photos belong to that listing and not a later one.

Politeness (the same conventions as engine.live_listings and engine.photo_hold)
  The readers' User-Agent, robots.txt checked for every page, sitemap and photo host, one request at a time with
  REQUEST_INTERVAL between page requests and download_image's 1 s pause per photo. A refusal (HTTP 403/429, an empty
  202 or a bot-check page) stops the whole run and starts a cool-down of 12, 24, 72, then 168 hours for consecutive
  refusals; a restart during a cool-down exits at once. There are no retries around a refusal and no change of
  transport or identity. MAX_TRANSIENT consecutive network errors also stop the run.

Caps
  Per home the same as live tagging: up to PHOTOS_PER_LISTING (24) photos spread across the gallery
  (choose_photos), each at most 5 MB as downloaded, shrunk to a 1024 px JPEG (load_shrinker) and at most
  HOME_MB megabytes per home. The whole download stops at --max-gb (default 15 GB) or --target homes (default 800).

Photo ids: ``<position>-<sha256 of the downloaded bytes, 16 hex>``, where position is the photo's place in the
publisher's gallery order (sequenceNum), counted from 0.
"""
import argparse
import gzip
import hashlib
import http.client
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .listing_sources import movoto
from .listing_sources.pages import Blocked, fetch, USER_AGENT
from .live_listings import COOL_DOWN_HOURS, home_key, street_core
from .model import PRICE_BANDS
from .netguard import urlopen_public
from .photo_hold import Robots

TRAIN_DIR = Path("/home/node/.devstate/realist-training")
CITY = "philadelphia"
SITE = "movoto"
TYPES = {"Single family", "Multi-family"}
WINDOW_DAYS = 365
SITEMAP_INDEX = "https://www.movoto.com/ssl/detail-offmarkethouses/sitemap.xml.gz"
SITEMAP_PART = re.compile(r"^https://www\.movoto\.com/ssl/detail-offmarkethouses/pa_\d+\.xml\.gz$")
URL_SHAPE = re.compile(r"^https://www\.movoto\.com/philadelphia-pa/([a-z0-9-]+)-philadelphia-pa-(\d{5})(?:-[0-9]+_[a-z0-9]+)?/(?:pid_[a-z0-9]+/)?$")
REQUEST_INTERVAL = 1          # seconds between page and sitemap requests, as live_listings
SITEMAP_MAX_BYTES = 30_000_000
SITEMAP_MAX_XML = 300_000_000
DATE_SLACK_DAYS = 14          # MLS close date vs. the city's recorded deed date
PRICE_SLACK = 0.01            # sold price on the page vs. the recorded price
LISTED_MAX_DAYS = 365
MIN_PHOTOS = 3                # as listing_analysis: a lone thumbnail is not a gallery
PHOTOS_PER_LISTING = 24       # as listing_analysis.PHOTOS_PER_LISTING
HOME_MB = 300                 # as --photo-fetch-mb (per run there; per home here)
MAX_TRANSIENT = 5
URLS_PER_HOME = 2             # sitemap URLs tried per home (pid page first, then the newest listing URL)
SOURCES_OUT = {
    "coldwell_banker": "publishes no sold-property sitemap for its Philadelphia region and no Philadelphia recently-sold search page",
    "everyhome": "search pages are Cloudflare-challenged, and its gallery host (Bright MLS media) disallows all robots",
    "trulia": "sold pages work headful; see engine.sold_photos_trulia (sitemaps + Patchright)",
    "weichert": "its sitemaps list only current listings; no sold pages to find",
    "northrop": "IDX site with current listings only",
    "atproperties": "Chicago only", "onekey": "New York only", "urban": "Chicago only",
}


class Doubtful(ValueError):
    """The page does not clearly show this sale; the home is skipped."""


class Stop(Exception):
    """End the run now (refusal, cool-down, cap or too many network errors)."""


def log(message):
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {message}", flush=True)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, suffix=".tmp") as tmp:
        json.dump(data, tmp, separators=(",", ":"))
    os.replace(tmp.name, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------------------- sales (the store)

def band_of(price):
    return next(label for lo, hi, label in PRICE_BANDS if lo <= price < hi)


def recorded_sales(store_root, until=None, window_days=WINDOW_DAYS):
    """Philadelphia single- and multi-family sales of the last ``window_days`` (to the latest sale, or ``until``) that
    the price model can price: a parcel with a property record. The store holds only sales that passed the harvest's
    validity rules (arm's-length deed types, $10,000+, one property). One sale per parcel: the latest."""
    from .characteristics import lookup_name
    from .store import Store

    store = Store(str(store_root))
    lookup = store.read_lookup(lookup_name(CITY))
    if not lookup:
        raise SystemExit(f"no {CITY} property records under {store_root}/_lookups")
    rows = list(store.iter_rows(CITY))
    until = until or max(r["date"] for r in rows)
    since = (date.fromisoformat(until) - timedelta(days=window_days)).isoformat()
    latest = {}
    for r in rows:
        if r.get("type") not in TYPES or not (since < r["date"] <= until) or not r.get("parcel") or r["parcel"] not in lookup:
            continue
        try:
            price = int(float(r["price"]))
        except (TypeError, ValueError):
            continue
        key = home_key(r.get("address"), r.get("zip"))
        if not key or not r.get("zip"):
            continue
        sale = {"id": r["id"], "parcel": r["parcel"], "date": r["date"], "price": price, "type": r["type"],
                "address": r["address"], "zip": r["zip"], "key": key}
        if r["parcel"] not in latest or latest[r["parcel"]]["date"] < sale["date"]:
            latest[r["parcel"]] = sale
    return sorted(latest.values(), key=lambda s: (s["date"], s["id"])), since, until


def spread(sales, seed=20261126):
    """Order homes so any prefix is spread across price bands (equal turns per band) and, within a band, across ZIP
    codes in proportion to their sales (each ZIP's homes in random order, interleaved by fractional rank)."""
    rand = random.Random(seed)
    bands = {}
    for s in sales:
        bands.setdefault(band_of(s["price"]), {}).setdefault(s["zip"], []).append(s)
    queues = []
    for label in [b[2] for b in PRICE_BANDS]:
        zips = bands.get(label) or {}
        ranked = []
        for z in sorted(zips):
            homes = sorted(zips[z], key=lambda s: s["id"])
            rand.shuffle(homes)
            ranked += [((i + rand.random()) / len(homes), z, h["id"], h) for i, h in enumerate(homes)]
        queues.append([h for *_, h in sorted(ranked, key=lambda x: x[:3])])
    out, i = [], 0
    while any(queues):
        q = queues[i % len(queues)]
        if q:
            out.append(q.pop(0))
        i += 1
    return out


# ---------------------------------------------------------------------------- the Movoto address index

def slug_address(url):
    """(address, ZIP) from a Movoto Philadelphia property URL, or None."""
    m = URL_SHAPE.match(url)
    if not m:
        return None
    return m[1].replace("-", " "), m[2]


def keys_of(address, zip_code):
    key = home_key(address, zip_code)
    core = street_core(address, zip_code)
    return key, ("|".join([core[0], " ".join(core[1]), core[2] or "", core[3]]) if core else None)


def parse_sitemap(xml_bytes):
    root = ET.fromstring(xml_bytes)
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return [((e.findtext("s:loc", "", ns) or "").strip(), (e.findtext("s:lastmod", "", ns) or "").strip())
            for e in list(root.findall("s:url", ns)) + list(root.findall("s:sitemap", ns))]


def index_entries(entries):
    """{home_key: [[url, lastmod], ...]} and {street core: [home_key, ...]} for Philadelphia property URLs."""
    by_key, by_core = {}, {}
    for url, lastmod in entries:
        parsed = slug_address(url)
        if not parsed:
            continue
        key, core = keys_of(*parsed)
        if not key:
            continue
        by_key.setdefault(key, []).append([url, lastmod])
        if core and key not in by_core.setdefault(core, []):
            by_core[core].append(key)
    return by_key, by_core


def urls_for(sale, by_key, by_core):
    """Sitemap URLs for a sale's address: the exact key, else a unique same-street-core key (suffix disagreement)."""
    urls = by_key.get(sale["key"])
    if not urls:
        _, core = keys_of(sale["address"], sale["zip"])
        keys = by_core.get(core) or []
        urls = by_key.get(keys[0]) if len(keys) == 1 else None
    if not urls:
        return []
    # the property (pid_) page shows the latest sale; then listing pages, newest first
    pid = sorted((u for u in urls if "/pid_" in u[0]), key=lambda u: u[1], reverse=True)
    rest = sorted((u for u in urls if "/pid_" not in u[0]), key=lambda u: u[1], reverse=True)
    return [u[0] for u in pid + rest][:URLS_PER_HOME]


# ---------------------------------------------------------------------------- reading a sold page

def _day(value):
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def gallery(home):
    """The page's gallery in the publisher's order: [(sequence, url)], only pi.movoto.com photos of this listing."""
    photos = [p for group in home.get("categorizedPhotos") or [] for p in group.get("photos") or [] if isinstance(p, dict)]
    photos.sort(key=lambda p: (p.get("sequenceNum") if isinstance(p.get("sequenceNum"), int) else 10 ** 6,
                               p.get("index") if isinstance(p.get("index"), int) else 10 ** 6))
    out, seen = [], set()
    for p in photos:
        url = p.get("url")
        if isinstance(url, str) and url.startswith(movoto.IMAGE_PREFIX) and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def sold_listing(page, url):
    """What the sold page publishes about the sale and its listing. Raises Doubtful when it is not a sold page."""
    try:
        home = page.payload("__INITIAL_STATE__")["pageData"]
    except (KeyError, TypeError, ValueError) as exc:
        raise Doubtful(f"no page data ({exc})")
    if not isinstance(home, dict) or movoto.HOST + "/" + str(home.get("path")) != url:
        raise Doubtful("page is for another property")
    geo = home.get("geo") or {}
    if geo.get("city") != "Philadelphia" or geo.get("state") != "PA":
        raise Doubtful("not in Philadelphia, PA")
    if not (home.get("isSold") and str(home.get("status")) == "Closed") or home.get("isRentals"):
        raise Doubtful(f"not shown as sold (status {home.get('status')!r})")
    mls = str(home.get("mlsNumber") or "")
    photos = gallery(home)
    return {"url": url, "address": geo.get("formatAddress") or geo.get("address"), "zip": geo.get("zipcode"),
            "soldDate": (_day(home.get("soldDate")) or None), "soldPrice": home.get("closePrice"),
            "listDate": _day(home.get("listDate")), "listPrice": home.get("listPrice"), "mls": mls,
            "photoCount": home.get("photoCount"), "photos": photos, "type": home.get("propertyTypeDisplayName"),
            "description": home.get("description") if isinstance(home.get("description"), str) else None}


def check_match(sale, listing):
    """None when the listing is this sale, else the reason it is doubtful."""
    page_key, page_core = keys_of(listing.get("address") or "", listing.get("zip"))
    sale_key, sale_core = keys_of(sale["address"], sale["zip"])
    if page_key != sale_key and not (page_core and page_core == sale_core):
        return f"page address {listing.get('address')!r} differs"
    sold = listing.get("soldDate")
    if not sold:
        return "page shows no sold date"
    gap = abs((sold - date.fromisoformat(sale["date"])).days)
    if gap > DATE_SLACK_DAYS:
        return f"sold {sold} vs recorded {sale['date']} ({gap} days apart)"
    price = listing.get("soldPrice")
    if type(price) not in (int, float) or price <= 0:
        return "page shows no sold price"
    if abs(price - sale["price"]) > PRICE_SLACK * sale["price"]:
        return f"sold price {price} vs recorded {sale['price']}"
    listed = listing.get("listDate")
    if not listed or listed > sold or (sold - listed).days > LISTED_MAX_DAYS:
        return f"list date {listed} does not fit the sale"
    if not listing.get("mls") or any(listing["mls"] not in u for u in listing["photos"]):
        return "gallery photos are not all from this listing's MLS number"
    if len(listing["photos"]) < MIN_PHOTOS:
        return f"only {len(listing['photos'])} photos"
    return None


# ---------------------------------------------------------------------------- network

def fetch_bytes(url, limit=SITEMAP_MAX_BYTES):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen_public(request, timeout=30) as resp:
            if resp.url != url:
                raise ValueError("sitemap redirected")
            body = resp.read(limit + 1)
            if resp.status == 202 and not body:
                raise Blocked(f"Empty HTTP 202 (bot check) from {url}", 202)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise Blocked(f"HTTP {exc.code} from {url}", exc.code) from exc
        raise
    if len(body) > limit:
        raise ValueError("sitemap exceeds size limit")
    if url.endswith(".gz"):
        with gzip.GzipFile(fileobj=__import__("io").BytesIO(body)) as gz:
            body = gz.read(SITEMAP_MAX_XML + 1)
        if len(body) > SITEMAP_MAX_XML:
            raise ValueError("sitemap exceeds size limit")
    return body


TRANSIENT = (OSError, http.client.HTTPException)


class Downloader:
    def __init__(self, root=TRAIN_DIR, *, load_page=fetch, load_bytes=fetch_bytes, load_image=None, shrink=None,
                 robots=None, pause=time.sleep, now=None, max_bytes=15e9, target=800):
        self.root = Path(root)
        self.load_page, self.load_bytes, self.pause = load_page, load_bytes, pause
        if load_image is None:
            from .listing_analysis import download_image
            load_image = download_image
        self.load_image = load_image
        self.shrink = shrink
        self.robots = robots or Robots()
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.max_bytes, self.target = max_bytes, target
        self.state_path = self.root / "state.json"
        self.state = read_json(self.state_path, None) or {"site": {}, "homes": {}, "bytes": 0}
        self.transient = 0

    # ---- state -----------------------------------------------------------------------------------------------
    def save(self):
        write_json(self.state_path, self.state)

    def site(self):
        return self.state["site"].setdefault(SITE, {"blocks": 0})

    def check_cool_down(self):
        until = self.site().get("coolUntil")
        if until and until > self.now().isoformat():
            raise Stop(f"{SITE} refused us earlier ({self.site().get('lastError')}); cooling down until {until}")

    def refused(self, exc):
        record = self.site()
        record["blocks"] = record.get("blocks", 0) + 1
        hours = COOL_DOWN_HOURS[min(record["blocks"], len(COOL_DOWN_HOURS)) - 1]
        record.update(coolUntil=(self.now() + timedelta(hours=hours)).isoformat(), lastError=str(exc)[:200])
        self.save()
        raise Stop(f"{SITE} refused a request ({exc}); stopping, cool-down {hours} hour(s)")

    def network_error(self, exc):
        self.transient += 1
        log(f"network error ({self.transient}/{MAX_TRANSIENT}): {exc}")
        if self.transient >= MAX_TRANSIENT:
            self.save()
            raise Stop("too many network errors in a row; stopping (restart later to resume)")

    def allowed(self, url):
        if not self.robots.allowed(url):
            parts = urlsplit(url)
            if getattr(self.robots, "parsers", {}).get(f"{parts.scheme}://{parts.netloc}", True) is None:
                # robots.txt could not be read (network trouble): not a verdict on this home, so stop and resume later
                self.robots.parsers.pop(f"{parts.scheme}://{parts.netloc}", None)
                self.save()
                raise Stop(f"robots.txt for {parts.netloc} could not be read; stopping (restart later to resume)")
            raise Doubtful(f"robots.txt disallows {url}")

    # ---- the index -------------------------------------------------------------------------------------------
    def build_index(self):
        """Read Movoto's Pennsylvania off-market sitemaps once (each part cached under index/) into an address index."""
        path = self.root / "index" / "philadelphia.json"
        index = read_json(path)
        if index:
            return index
        self.check_cool_down()
        parts_dir = self.root / "index" / "sitemaps"
        parts_dir.mkdir(parents=True, exist_ok=True)
        top = parts_dir / "index.xml"
        if not top.exists():
            self.allowed(SITEMAP_INDEX)
            top.write_bytes(self._get(SITEMAP_INDEX))
        parts = sorted((u for u, _ in parse_sitemap(top.read_bytes()) if SITEMAP_PART.match(u)),
                       key=lambda u: int(re.search(r"pa_(\d+)", u)[1]))
        if not parts:
            raise Stop("no Pennsylvania parts in Movoto's off-market sitemap index")
        entries = []
        for n, url in enumerate(parts, 1):
            cached = parts_dir / url.rsplit("/", 1)[-1].replace(".gz", "")
            if not cached.exists():
                self.allowed(url)
                self.pause(REQUEST_INTERVAL)
                body = self._get(url)
                tmp = cached.with_suffix(".tmp")
                tmp.write_bytes(body)
                os.replace(tmp, cached)
                log(f"index: sitemap part {n}/{len(parts)} read")
            entries += [e for e in parse_sitemap(cached.read_bytes()) if "/philadelphia-pa/" in e[0]]
        by_key, by_core = index_entries(entries)
        index = {"builtAt": self.now().isoformat(), "parts": len(parts), "urls": len(entries), "byKey": by_key, "byCore": by_core}
        write_json(path, index)
        log(f"index: {len(entries):,} Philadelphia URLs, {len(by_key):,} addresses")
        return index

    def _get(self, url):
        while True:
            try:
                body = self.load_bytes(url)
                self.transient = 0
                return body
            except Blocked as exc:
                self.refused(exc)
            except urllib.error.HTTPError as exc:
                raise Stop(f"HTTP {exc.code} reading {url}")
            except TRANSIENT as exc:
                self.network_error(exc)
                self.pause(30)

    # ---- one home --------------------------------------------------------------------------------------------
    def home_dir(self, sale):
        return self.root / "homes" / f"{sale['parcel']}-{sale['date']}"

    def read_listing(self, sale, url):
        self.allowed(url)
        self.pause(REQUEST_INTERVAL)
        try:
            page = self.load_page(url)
        except Blocked as exc:
            self.refused(exc)
        except urllib.error.HTTPError as exc:
            self.transient = 0
            raise Doubtful(f"HTTP {exc.code}")
        except ValueError as exc:     # a redirect, an oversized page or undecodable text
            self.transient = 0
            raise Doubtful(str(exc)[:120])
        except TRANSIENT as exc:
            self.network_error(exc)
            return None
        self.transient = 0
        return sold_listing(page, url)

    def fetch_photos(self, sale, listing):
        """Download the chosen gallery photos (resuming a partial home). Returns the photo records, or None when a
        network error interrupted the home (it stays pending)."""
        from .listing_analysis import choose_photos, sniff_image
        d = self.home_dir(sale)
        d.mkdir(parents=True, exist_ok=True)
        partial_path = d / "partial.json"
        partial = read_json(partial_path, {}) or {}
        if partial.get("url") != listing["url"]:
            partial = {"url": listing["url"], "photos": {}}
        spent = sum(p["bytes"] for p in partial["photos"].values())
        positions = choose_photos(listing["photos"], PHOTOS_PER_LISTING)
        for pos in positions:
            photo_url = listing["photos"][pos]
            done = partial["photos"].get(str(pos))
            if done and (d / done["file"]).exists():
                continue
            self.allowed(photo_url)
            try:
                body, ext = self.load_image(photo_url)
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 429):
                    self.refused(Blocked(f"HTTP {exc.code} from {photo_url}", exc.code))
                self.transient = 0
                log(f"  photo {pos}: HTTP {exc.code}, left out")
                continue
            except ValueError as exc:
                log(f"  photo {pos}: {exc}, left out")
                continue
            except TRANSIENT as exc:
                self.network_error(exc)
                write_json(partial_path, partial)
                return None
            self.transient = 0
            data, suffix = body, ext
            if self.shrink is not None:
                with tempfile.TemporaryDirectory(prefix="realist-sold-") as tmp:
                    src = Path(tmp, f"in.{ext}")
                    src.write_bytes(body)
                    try:
                        data, suffix = self.shrink(src), "jpg"
                    except (OSError, ValueError) as exc:
                        log(f"  photo {pos}: could not shrink ({exc}), keeping the original")
            if not sniff_image(data):
                log(f"  photo {pos}: not an image after shrinking, left out")
                continue
            if spent + len(data) > HOME_MB * 1e6:
                log(f"  home reached {HOME_MB} MB; remaining photos left out")
                break
            name = f"p{pos:02d}.{suffix}"
            tmp = d / (name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, d / name)
            spent += len(data)
            partial["photos"][str(pos)] = {"position": pos, "file": name, "bytes": len(data), "url": photo_url,
                                           "id": f"{pos:02d}-{hashlib.sha256(body).hexdigest()[:16]}",
                                           "sha256": hashlib.sha256(body).hexdigest(),
                                           "fileSha256": hashlib.sha256(data).hexdigest()}
            write_json(partial_path, partial)
        return [partial["photos"][k] for k in sorted(partial["photos"], key=int)]

    def process(self, sale, index):
        """Try a sale's sitemap URLs. Returns the home's state record ('done'/'skip'), or None to leave it pending."""
        urls = urls_for(sale, index["byKey"], index["byCore"])
        if not urls:
            return {"status": "skip", "reason": "no Movoto page for the address"}
        reasons = []
        for url in urls:
            try:
                listing = self.read_listing(sale, url)
            except Doubtful as exc:
                reasons.append(str(exc))
                continue
            if listing is None:
                return None
            reason = check_match(sale, listing)
            if reason:
                reasons.append(reason)
                continue
            photos = self.fetch_photos(sale, listing)
            if photos is None:
                return None
            if len(photos) < MIN_PHOTOS:
                return {"status": "skip", "reason": f"only {len(photos)} photos downloaded"}
            record = {"parcel": sale["parcel"], "saleId": sale["id"], "address": sale["address"], "zip": sale["zip"],
                      "type": sale["type"], "saleDate": sale["date"], "salePrice": sale["price"], "publisher": movoto.NAME,
                      "url": listing["url"], "listingAddress": listing["address"], "mls": listing["mls"],
                      "soldDate": listing["soldDate"].isoformat(), "soldPrice": listing["soldPrice"],
                      "listDate": listing["listDate"].isoformat() if listing["listDate"] else None,
                      "listPrice": listing["listPrice"], "propertyType": listing["type"],
                      "galleryCount": len(listing["photos"]), "photoCountShown": listing["photoCount"],
                      "photoCount": len(photos), "photos": photos, "description": listing["description"],
                      "fetchedAt": self.now().isoformat()}
            d = self.home_dir(sale)
            write_json(d / "home.json", record)
            (d / "partial.json").unlink(missing_ok=True)
            size = sum(p["bytes"] for p in photos)
            return {"status": "done", "dir": d.name, "photos": len(photos), "bytes": size, "url": listing["url"]}
        return {"status": "skip", "reason": "; ".join(reasons)[:300]}

    # ---- the run ---------------------------------------------------------------------------------------------
    def counts(self):
        homes = self.state["homes"]
        return sum(1 for h in homes.values() if h["status"] == "done"), sum(1 for h in homes.values() if h["status"] == "skip")

    def run(self, sales, limit=None):
        self.check_cool_down()
        index = self.build_index()
        tried = 0
        for sale in sales:
            done, skipped = self.counts()
            if done >= self.target:
                raise Stop(f"target reached: {done} homes")
            if self.state["bytes"] >= self.max_bytes:
                raise Stop(f"size cap reached: {self.state['bytes'] / 1e9:.2f} GB")
            if limit is not None and tried >= limit:
                raise Stop(f"--limit {limit} reached")
            if sale["id"] in self.state["homes"]:
                continue
            tried += 1
            result = self.process(sale, index)
            if result is None:
                continue
            result.update(saleDate=sale["date"], price=sale["price"], band=band_of(sale["price"]), zip=sale["zip"])
            self.state["homes"][sale["id"]] = result
            if result["status"] == "done":
                self.state["bytes"] += result["bytes"]
                self.site()["blocks"] = 0
                log(f"done {done + 1}: {sale['address']} {sale['zip']} sold {sale['date']} ${sale['price']:,} "
                    f"({result['photos']} photos, {result['bytes'] / 1e6:.1f} MB)")
            else:
                log(f"skip: {sale['address']} {sale['zip']} sold {sale['date']}: {result['reason']}")
            self.save()
        raise Stop("candidate list exhausted")


def status(root):
    state = read_json(Path(root) / "state.json", {}) or {}
    homes = (state.get("homes") or {}).values()
    done = [h for h in homes if h["status"] == "done"]
    skipped = [h for h in homes if h["status"] == "skip"]
    by_band = {}
    for h in done:
        by_band[h.get("band")] = by_band.get(h.get("band"), 0) + 1
    reasons = {}
    for h in skipped:
        r = re.sub(r"[\d$,.-]+", "#", h.get("reason", "").split(";")[0])[:60]
        reasons[r] = reasons.get(r, 0) + 1
    print(f"homes done: {len(done)}  skipped: {len(skipped)}  photos: {sum(h.get('photos', 0) for h in done)}  "
          f"size: {(state.get('bytes') or 0) / 1e9:.2f} GB")
    print("done by price band:", json.dumps(by_band))
    print("skip reasons:", json.dumps(dict(sorted(reasons.items(), key=lambda x: -x[1])[:12]), indent=1))
    print("site:", json.dumps(state.get("site")))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dir", default=str(TRAIN_DIR), help="training data folder (outside the repository)")
    parser.add_argument("--store", default="store", help="harvest store folder (a checkout of the data branch)")
    parser.add_argument("--target", type=int, default=800, help="stop after this many homes with photos")
    parser.add_argument("--max-gb", type=float, default=15, help="stop when the photos reach this size")
    parser.add_argument("--limit", type=int, help="try at most this many more homes this run")
    parser.add_argument("--status", action="store_true", help="print progress and exit")
    args = parser.parse_args(argv)
    root = Path(args.dir).expanduser().resolve()
    repo = Path(__file__).resolve().parent.parent
    if root == repo or repo in root.parents:
        raise SystemExit("--dir must be outside the repository: publisher data is never written inside it")
    if args.status:
        return status(root)
    root.mkdir(parents=True, exist_ok=True)
    sales, since, until = recorded_sales(args.store)
    ordered = spread(sales)
    log(f"{len(sales):,} recorded sales {since}..{until} (single/multi-family, with a property record)")
    from .listing_analysis import load_shrinker
    shrink = load_shrinker()
    if shrink is None:
        log("no Pillow or ImageMagick: photos are kept as downloaded")
    dl = Downloader(root, shrink=shrink, max_bytes=args.max_gb * 1e9, target=args.target)
    try:
        dl.run(ordered, limit=args.limit)
    except Stop as exc:
        dl.save()
        done, skipped = dl.counts()
        log(f"stopped: {exc} (done {done}, skipped {skipped}, {dl.state['bytes'] / 1e9:.2f} GB)")
        return 0 if "refused" not in str(exc) and "network" not in str(exc) else 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
