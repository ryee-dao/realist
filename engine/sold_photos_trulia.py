"""Download sold-home photo galleries from Trulia for the Philadelphia training set. Standard library + Patchright.

    python3 -m engine.sold_photos_trulia --status
    python3 -m engine.sold_photos_trulia --limit 20 --pages 5
    python3 -m engine.sold_photos_trulia --target 300 --max-gb 5

Why this source
  Trulia's /sold/ pages work headful (Patchright), its robots.txt allows the sold pages and the
  /pictures/thumbs_*/zillowstatic/ photo paths, and each home page publishes the sold date, sold price, list
  history, MLS number and the full gallery. It is a second source for the same training layout as Movoto.

Matching a sale to a listing (every check must pass, else the home is skipped with the reason logged)
  - The listing address and ZIP normalise to the recorded sale's address and ZIP (suffix-tolerant).
  - The page's sold date is within DATE_SLACK_DAYS of the recorded deed date.
  - The page's sold price is within PRICE_SLACK of the recorded price.
  - The list date is before the sold date and at most LISTED_MAX_DAYS earlier.
  - At least MIN_PHOTOS gallery photos are published.
  Trulia does not put the MLS number in its photo URLs, so the Movoto MLS-in-URL check is not used here.

Where things go
  The same root as engine.sold_photos (default /home/node/.devstate/realist-training, outside the repository):
  homes/<parcel>-<date>/p*.jpg and home.json, which engine.sold_tagging picks up automatically. Trulia keeps its
  own state-trulia.json so it can run beside the Movoto downloader without racing state.json. A home already
  present under homes/ is never downloaded twice.

Politeness
  One request at a time, REQUEST_INTERVAL (1 s) between search and detail pages, robots.txt checked for every page
  and photo, and a 403/429 or bot check stops the run with the same 1/3/7-day cool-down as the other readers.
  There are no retries around a refusal and no change of identity. --pages and --limit cap each run.

Extending
  Copy the small source-specific parts: SEARCH_URL/read_search (list the sold homes), trulia_listing (turn one
  detail page into the shared listing dict), check_match (address/date/price/photos). Everything else (matching
  index, photo download, state, caps) is reused from engine.sold_photos.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
from datetime import date
from pathlib import Path

from .listing_sources.browser import browser_loader
from .listing_sources.pages import Blocked
from .photo_hold import Robots
from .sold_photos import (LISTED_MAX_DAYS, MIN_PHOTOS, PRICE_SLACK, REQUEST_INTERVAL, TRAIN_DIR,
                          TRANSIENT, Downloader, Doubtful, Stop, keys_of, log, read_json, recorded_sales, write_json)

SITE = "trulia"
SEARCH_URL = "https://www.trulia.com/sold/Philadelphia,PA/"
SITEMAP_URL = "https://www.trulia.com/sitemaps/xml/newest_off_market_listings.xml.gz"
SITEMAP_INDEX = "https://www.trulia.com/sitemaps/xml/recent_updates/index.xml"
SITEMAP_PARTS = 10
DATE_SLACK_DAYS = 45   # Trulia's sold date is the MLS close; the deed can be recorded weeks later
PHOTO_PREFIX = "https://www.trulia.com/pictures/"


def _day(value):
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def search_page(number):
    return SEARCH_URL if number == 1 else f"{SEARCH_URL}{number}_p/"


def listing_url(home):
    url = home.get("url") or ""
    return url if url.startswith("http") else "https://www.trulia.com" + url


def search_price(home):
    """The sold price shown on a sold search card, as an int, or None."""
    digits = re.sub(r"[^\d]", "", str((home.get("price") or {}).get("formattedPrice") or ""))
    return int(digits) if digits else None


def trulia_listing(page, url):
    """One sold home's page as the shared listing dict. Raises Doubtful when the page is not that sold home."""
    try:
        home = page.payload("__NEXT_DATA__")["props"]["homeDetails"]
    except (KeyError, TypeError, ValueError) as exc:
        raise Doubtful(f"no page data ({exc})")
    page_url = home.get("url") or home.get("homeUrl") or ""
    if page_url and not (url.endswith(page_url) or page_url.endswith(url)):
        raise Doubtful("page is for another property")
    location = home.get("location") or {}
    address = location.get("formattedLocation") or location.get("homeFormattedAddress")
    zip_code = location.get("zipCode")
    sold = home.get("lastSold") or {}
    sold_date = _day(sold.get("soldDate"))
    sold_price = (sold.get("soldPrice") or {}).get("price")
    history = [e for e in home.get("priceHistory") or [] if isinstance(e, dict)]
    listed = sorted((e for e in history if "list" in str(e.get("event") or "").lower()
                     and _day(e.get("date")) and (sold_date is None or _day(e.get("date")) <= sold_date)),
                    key=lambda e: str(e.get("date") or ""))
    chosen = listed[-1] if listed else None
    list_date = _day(chosen.get("date")) if chosen else None
    list_price = (chosen.get("price") or {}).get("price") if chosen else None
    mls = next((m[1] for e in history for m in [re.search(r"#([A-Z0-9]+)", str(e.get("source") or ""))] if m), None)
    media = home.get("media") or {}
    photos = []
    for photo in media.get("photos") or []:
        if isinstance(photo, dict):
            photo_url = (photo.get("url") or {}).get("large")
            if isinstance(photo_url, str) and photo_url.startswith(PHOTO_PREFIX) and photo_url not in photos:
                photos.append(photo_url)
    return {"url": url, "address": address, "zip": zip_code, "soldDate": sold_date, "soldPrice": sold_price,
            "listDate": list_date, "listPrice": list_price, "mls": mls, "photos": photos,
            "photoCount": media.get("totalPhotoCount") or len(photos),
            "type": (home.get("propertyType") or {}).get("value"),
            "description": (home.get("description") or {}).get("value")}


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
    if listed and (listed > sold or (sold - listed).days > LISTED_MAX_DAYS):
        return f"list date {listed} does not fit the sale"
    if len(listing.get("photos") or []) < MIN_PHOTOS:
        return f"only {len(listing.get('photos') or [])} photos"
    return None


class TruliaDownloader(Downloader):
    def __init__(self, root=TRAIN_DIR, store_root="store", **kwargs):
        super().__init__(root, **kwargs)
        self.store_root = store_root
        self.state_path = self.root / "state-trulia.json"
        self.state = read_json(self.state_path, None) or {"site": {}, "homes": {}, "bytes": 0}

    def site(self):
        return self.state["site"].setdefault(SITE, {"blocks": 0})

    def read_search(self, url):
        self.allowed(url)
        self.pause(REQUEST_INTERVAL)
        try:
            page = self.load_page(url)
        except Blocked as exc:
            self.refused(exc)
        except urllib.error.HTTPError as exc:
            raise Doubtful(f"HTTP {exc.code}")
        except ValueError as exc:
            raise Doubtful(str(exc)[:120])
        except TRANSIENT as exc:
            self.network_error(exc)
            return []
        try:
            data = page.payload("__NEXT_DATA__")["props"]["searchData"]
        except (KeyError, TypeError, ValueError) as exc:
            raise Doubtful(f"no sold search data ({exc})")
        return data.get("homes") or []

    def read_listing(self, sale, url):
        self.allowed(url)
        self.pause(REQUEST_INTERVAL)
        try:
            page = self.load_page(url)
        except Blocked as exc:
            self.refused(exc)
        except urllib.error.HTTPError as exc:
            raise Doubtful(f"HTTP {exc.code}")
        except ValueError as exc:
            raise Doubtful(str(exc)[:120])
        except TRANSIENT as exc:
            self.network_error(exc)
            return None
        return trulia_listing(page, url)

    def process(self, sale, listing):
        reason = check_match(sale, listing)
        if reason:
            return {"status": "skip", "reason": reason}
        try:
            photos = self.fetch_photos(sale, listing)
        except Doubtful as exc:
            return {"status": "skip", "reason": str(exc)}
        if photos is None:
            return None
        if len(photos) < MIN_PHOTOS:
            return {"status": "skip", "reason": f"only {len(photos)} photos downloaded"}
        record = {"parcel": sale["parcel"], "saleId": sale["id"], "address": sale["address"], "zip": sale["zip"],
                  "type": sale["type"], "saleDate": sale["date"], "salePrice": sale["price"], "publisher": "Trulia",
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
        return {"status": "done", "dir": d.name, "photos": len(photos),
                "bytes": sum(p["bytes"] for p in photos), "url": listing["url"]}

    def _sitemap(self, url, name):
        """A sitemap body, cached under index/ so later runs do not fetch it again."""
        path = self.root / "index" / name
        if path.exists():
            return path.read_bytes().decode("utf-8", "replace")
        self.allowed(url)
        self.pause(REQUEST_INTERVAL)
        body = self._get(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return body.decode("utf-8", "replace")

    def build_index(self, parts=SITEMAP_PARTS):
        """Match Trulia's off-market and recent-update sitemaps to recorded sales by address, without loading pages."""
        texts = [self._sitemap(SITEMAP_URL, "trulia-off-market.xml")]
        index = self._sitemap(SITEMAP_INDEX, "trulia-recent-index.xml")
        part_urls = re.findall(r"<loc>([^<]+)</loc>", index)
        if parts:
            part_urls = part_urls[:parts]
        for url in part_urls:
            texts.append(self._sitemap(url, "trulia-" + url.rsplit("/", 1)[-1].replace(".gz", "")))
        urls = [u for text in texts for u in re.findall(r"<loc>([^<]+)</loc>", text)]
        sales, _, _ = recorded_sales(self.store_root)
        by_key, by_core = {}, {}
        for sale in sales:
            key, core = keys_of(sale["address"], sale["zip"])
            if key:
                by_key.setdefault(key, []).append(sale)
            if core:
                by_core.setdefault(core, []).append(sale)
        matches = {}
        for url in urls:
            match = re.search(r"/home/(.+)-philadelphia-pa-(\d{5})-\d+", url)
            if not match:
                continue
            key, core = keys_of(match[1].replace("-", " "), match[2])
            for sale in (by_key.get(key) or []) + (by_core.get(core) or [] if core else []):
                matches.setdefault(sale["id"], (sale, url))
        log(f"index: {len(urls):,} off-market URLs, {len(matches):,} matched Philadelphia sales")
        return matches

    def run_sitemap(self, limit=None, parts=SITEMAP_PARTS):
        try:
            matches = self.build_index(parts)
        except Doubtful as exc:
            raise Stop(str(exc))
        self.check_cool_down()
        tried = 0
        for sale, url in matches.values():
            done, _ = self.counts()
            if done >= self.target:
                raise Stop(f"target reached: {done} homes")
            if self.state["bytes"] >= self.max_bytes:
                raise Stop(f"size cap reached: {self.state['bytes'] / 1e9:.2f} GB")
            if limit is not None and tried >= limit:
                raise Stop(f"--limit {limit} reached")
            if self.state["homes"].get(sale["id"], {}).get("status") == "done":
                continue
            if (self.home_dir(sale) / "home.json").exists():
                self.state["homes"][sale["id"]] = {"status": "done", "existing": True}
                self.save()
                continue
            try:
                listing = self.read_listing(sale, url)
            except Doubtful as exc:
                self.state["homes"][sale["id"]] = {"status": "skip", "reason": str(exc)[:300]}
                self.save()
                continue
            if listing is None:
                continue
            tried += 1
            result = self.process(sale, listing)
            if result is None:
                continue
            result.update(saleDate=sale["date"], price=sale["price"], zip=sale["zip"])
            self.state["homes"][sale["id"]] = result
            if result["status"] == "done":
                self.state["bytes"] += result["bytes"]
                self.site()["blocks"] = 0
                log(f"done {done + 1}: {sale['address']} {sale['zip']} sold {sale['date']} "
                    f"${sale['price']:,} ({result['photos']} photos, {result['bytes'] / 1e6:.1f} MB)")
            else:
                log(f"skip: {sale['address']} {sale['zip']} sold {sale['date']}: {result['reason']}")
            self.save()
        raise Stop("off-market index exhausted")

    def run(self, limit=None, pages=10, search=False, parts=SITEMAP_PARTS):
        if search:
            return self.run_search(limit, pages)
        return self.run_sitemap(limit, parts)

    def run_search(self, limit=None, pages=10):
        sales, _, _ = recorded_sales(self.store_root)
        by_key, by_core = {}, {}
        for sale in sales:
            key, core = keys_of(sale["address"], sale["zip"])
            if key:
                by_key.setdefault(key, []).append(sale)
            if core:
                by_core.setdefault(core, []).append(sale)
        self.check_cool_down()
        tried = 0
        for number in range(1, pages + 1):
            try:
                homes = self.read_search(search_page(number))
            except Doubtful as exc:
                log(f"search page {number}: {exc}")
                break
            if not homes:
                break
            for home in homes:
                done, _ = self.counts()
                if done >= self.target:
                    raise Stop(f"target reached: {done} homes")
                if self.state["bytes"] >= self.max_bytes:
                    raise Stop(f"size cap reached: {self.state['bytes'] / 1e9:.2f} GB")
                if limit is not None and tried >= limit:
                    raise Stop(f"--limit {limit} reached")
                location = home.get("location") or {}
                address = location.get("formattedLocation") or location.get("fullLocation")
                key, core = keys_of(address or "", location.get("zipCode"))
                candidates = {s["id"]: s for s in (by_key.get(key) or []) + (by_core.get(core) or [])} if core else \
                    {s["id"]: s for s in by_key.get(key) or []}
                if not candidates:
                    continue
                price = search_price(home)
                if price is not None:
                    # A cheap prefilter: the same address sold again usually has a different price.
                    candidates = {i: s for i, s in candidates.items()
                                  if abs(price - s["price"]) <= PRICE_SLACK * s["price"]}
                    if not candidates:
                        continue
                url = listing_url(home)
                try:
                    listing = self.read_listing(next(iter(candidates.values())), url)
                except Doubtful as exc:
                    for sale in candidates.values():
                        self.state["homes"][sale["id"]] = {"status": "skip", "reason": str(exc)[:300]}
                    self.save()
                    continue
                if listing is None:
                    continue
                tried += 1
                for sale in candidates.values():
                    if self.state["homes"].get(sale["id"], {}).get("status") == "done":
                        continue
                    if (self.home_dir(sale) / "home.json").exists():
                        self.state["homes"][sale["id"]] = {"status": "done", "existing": True}
                        self.save()
                        continue
                    result = self.process(sale, listing)
                    if result is None:
                        continue
                    result.update(saleDate=sale["date"], price=sale["price"], zip=sale["zip"])
                    self.state["homes"][sale["id"]] = result
                    if result["status"] == "done":
                        self.state["bytes"] += result["bytes"]
                        self.site()["blocks"] = 0
                        log(f"done {done + 1}: {sale['address']} {sale['zip']} sold {sale['date']} "
                            f"${sale['price']:,} ({result['photos']} photos, {result['bytes'] / 1e6:.1f} MB)")
                    else:
                        log(f"skip: {sale['address']} {sale['zip']} sold {sale['date']}: {result['reason']}")
                    self.save()
                    break
            self.pause(REQUEST_INTERVAL)
        raise Stop("sold search pages exhausted")


def status(root=TRAIN_DIR):
    state = read_json(Path(root) / "state-trulia.json", {}) or {}
    homes = state.get("homes") or {}
    print(json.dumps({"homes": len(homes), "done": sum(1 for h in homes.values() if h.get("status") == "done"),
                      "skipped": sum(1 for h in homes.values() if h.get("status") == "skip"),
                      "bytes": state.get("bytes", 0), "site": state.get("site", {})}, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", default=str(TRAIN_DIR), help="training data folder (outside the repository)")
    parser.add_argument("--store", default="store", help="harvest store folder (a checkout of the data branch)")
    parser.add_argument("--target", type=int, default=300, help="stop after this many Trulia homes")
    parser.add_argument("--max-gb", type=float, default=5, help="stop when Trulia photos reach this size")
    parser.add_argument("--limit", type=int, default=40, help="try at most this many homes this run")
    parser.add_argument("--pages", type=int, default=10, help="read at most this many sold search pages (--search)")
    parser.add_argument("--search", action="store_true", help="use the newest sold search pages instead of the sitemap")
    parser.add_argument("--parts", type=int, default=SITEMAP_PARTS,
                        help="recent-update sitemap parts to read (each ~314 Philadelphia URLs; 0 = all)")
    parser.add_argument("--watch", action="store_true", help="keep running until --target is reached")
    parser.add_argument("--sleep", type=int, default=120, help="seconds between --watch runs")
    parser.add_argument("--status", action="store_true", help="print progress and exit")
    args = parser.parse_args(argv)
    if args.status:
        status(args.dir)
        return 0
    while True:
        exhausted = False
        with browser_loader() as session:
            downloader = TruliaDownloader(args.dir, args.store, load_page=session, robots=Robots(),
                                          max_bytes=args.max_gb * 1e9, target=args.target)
            try:
                downloader.run(limit=args.limit, pages=args.pages, search=args.search, parts=args.parts)
            except Stop as exc:
                log(str(exc))
                exhausted = "exhausted" in str(exc) or "target reached" in str(exc)
            else:
                exhausted = False
            finally:
                downloader.save()
        if not args.watch or exhausted:
            return 0
        time.sleep(args.sleep)


if __name__ == "__main__":
    sys.exit(main())
