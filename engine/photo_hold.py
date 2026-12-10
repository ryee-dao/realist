"""A private, short-term holding area for listing photos queued for tagging. Standard library only.

    python3 -m engine.photo_hold --status                       sizes and listings held
    python3 -m engine.photo_hold --purge-all                    delete everything held
    python3 -m engine.photo_hold --check web/public/data store/listing-analysis   publish guard (exit 1 on a problem)

Why: photo tagging should not depend on the publisher being reachable at tagging time, and a gallery that only
partly downloads should resume on the next run instead of starting again.

What is held, and for how long
  - Only photos of Philadelphia listings in the tagger's queue (same order: distressed / asking well under the
    estimate first), never from PHOTO_DISABLED_SOURCES, at most ``listing_limit`` listings and ``byte_budget`` bytes
    a run, and only the photos the tagger will look at (``choose_photos`` with the same photos-per-listing).
  - Each photo is shrunk on save to a JPEG of at most HOLD_MAX_SIDE (1024) px on the longest side at quality 80,
    with no metadata (Pillow, else ImageMagick). With neither, the original is kept and counts against the budgets.
  - A listing's photos are deleted as soon as it has been tagged; also when it leaves the listings, is more than
    RETENTION_DAYS (30) past its list date, or has been held MAX_HOLD_DAYS (14) without being tagged. The whole
    hold is capped at ``max_bytes`` (2 GB), oldest listing first. Takedowns (--remove-crops-source/--remove-crops-url
    in engine.listing_analysis) purge held photos too.
  - The hold lives outside web/public and outside anything committed or deployed (default ``photo-hold/``, in
    .gitignore). In GitHub it is carried only in the Actions cache (``photo-hold-v1-``), never on the data branch, in
    an artifact or in the Pages artifact; ``check_published`` fails the build if held photos show up there.

How it fetches
  The tagger's own downloader (honest User-Agent, 1 s pacing, 5 MB cap, image types checked by magic bytes), after
  the image host's robots.txt allows it. Places with capped photo reads (listing_analysis.CAPPED_CITIES: San
  Francisco, Alameda County, Norfolk) fetch with ``strict_robots``, the owner's rule of 2026-12-03 ("no robots = no rules"):
    - no robots file (404 or 410) means no rules, exactly as for every other place (RFC 9309);
    - a file that can be read is obeyed, Crawl-delay included (one over robots.MAX_CRAWL_DELAY: the host is not read);
    - any other answer to robots.txt (400, 401, 403, 429, 5xx, no answer, a web page such as a bot check instead of
      a text file) means the host is not read; that verdict is kept ROBOTS_RECHECK_DAYS before robots.txt is asked
      again. This is stricter than the other places, which ask again every run and read a bot-check page as rules;
    - at least ``host_gap`` seconds plus up to ``host_jitter`` between requests to one host (or its Crawl-delay when
      longer), one host at a time, at most ``host_cap`` photos per host per run (None: no cap);
    - any failure on a photo itself but "gone" (404/410) stops that host: a refusal (401, 403, 429), a bot-check or
      other non-image answer, a server error or no answer. It starts the cool-down below at once; no retries.
  Elsewhere a 403 or 429 stops fetching from that host for the run. Either way a refusal starts a
  cool-down of 1, 3, then 7 days for consecutive refusals (the same steps as engine.live_listings); there are no
  retries around a refusal. Each listing keeps a manifest (photo URL -> file, bytes, fetched time, failures), so a
  run fetches only what is still missing, and a listing is ready when every wanted photo is held. A photo the host
  called gone (404/410) is never asked for again, in every place. A listing takes one of the run's places only when
  something of it can be asked for now: one already held, or whose missing photos are all gone or on hosts that are
  stopped, cooling down, at their per-run cap or refused by robots.txt, is passed over and counted with its reason.

The run's audit (``log_report``, run-log lines of engine/runlog.py, component photos.fetch): per image host the photos
wanted, fetched and the reasons the rest were not; per listing completed, partly held or nothing held, with the main
reason. Reasons are the run log's "kind/reason" codes (refused/http_403, navigation/gone, limit/cap, ...). The log is
public, so these carry counts, image host names and codes only, never a URL, an address or anything a publisher
served.

Crops stay consistent: the tagger copies the held (shrunk) file into its working folder, the model sees exactly that
image, and defect crops are cut from the same file, so the normalised boxes and the crop source agree.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import random
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import runlog
from .netguard import urlopen_public
from .robots import MAX_CRAWL_DELAY, RobotsFile

HOLD_DIR = Path("photo-hold")
MAX_BYTES = 2_000_000_000
MAX_HOLD_DAYS = 14
RETENTION_DAYS = 30
COOL_DOWN_DAYS = (1, 3, 7)        # same steps as engine.live_listings
MANIFEST = "hold-manifest.json"   # marker file name the publish guard looks for
USER_AGENT = "Realist/2.0 (public housing data research)"
ROBOTS_AGENT = "Realist"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
HELD_NAME = re.compile(r"p\d{2,4}\.(?:jpg|jpeg|png|gif|webp)")
CROP_MAX_BYTES = 200_000          # a published crop is a <= 320 px JPEG; anything bigger is not a crop
ROBOTS_RECHECK_DAYS = 7           # strict mode: a host that would not serve robots.txt is asked again after this


def _key(url):
    return hashlib.sha256(url.encode()).hexdigest()[:20]


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, separators=(",", ":"))
    os.replace(tmp.name, path)


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class Robots:
    """robots.txt per host, read once per run and applied as RFC 9309 specifies (engine/robots.py). A missing file
    (404/410) allows; an unreadable one disallows. `crawl_delay(url)` is the host's Crawl-delay for our agent."""

    def __init__(self, read=None, strict=False):
        """Both modes: no robots file (404/410) means no rules (RFC 9309), and any other HTTP error or no answer means
        the host is not read. ``strict`` (the capped places' image hosts) adds: an answer that is a web page rather
        than a text file (a bot check, a login or error page served with 200) also means the host is not read, and
        ``reasons`` keeps why, so the hold can remember the verdict."""
        self.read = read or (self._read_strict if strict else self._read)
        self.strict = strict
        self.parsers = {}
        self.asked = []          # robots.txt URLs requested this run (for the request count)
        self.unreadable = set()  # hosts whose robots.txt could not be read this run
        self.reasons = {}        # host -> why its robots.txt was not usable ("HTTP 400", "a web page", ...)

    @staticmethod
    def _read_strict(url):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urlopen_public(request, timeout=12) as resp:
                status = getattr(resp, "status", 200)
                media = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                body = resp.read(500_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                return ""            # no robots file: no rules
            raise                    # 400, 401, 403, 429, 5xx: not read
        if status != 200:
            raise ValueError(f"robots.txt answered HTTP {status}")
        if not robots_text(body, media):
            raise ValueError("robots.txt answered with a web page (a bot check or error page), not a text file")
        return body

    @staticmethod
    def _read(url):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urlopen_public(request, timeout=12) as resp:   # the host comes from a publisher's photo URL
                return resp.read(500_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 404 or exc.code == 410:
                return ""
            raise

    def _parser(self, url):
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self.parsers:
            self.asked.append(host + "/robots.txt")
            try:
                try:
                    text = self.read(host + "/robots.txt")
                except urllib.error.HTTPError as exc:
                    if exc.code not in (404, 410):
                        raise
                    text = ""            # no robots file: no rules (RFC 9309), in every place
                if self.strict and (text is None or not robots_text(text)):
                    raise ValueError("robots.txt answered with a web page, not a text file")
                parser = RobotsFile(text or "")
            except (OSError, ValueError) as exc:
                parser = None
                self.unreadable.add(parts.netloc)
                code = getattr(exc, "code", None)
                self.reasons[parts.netloc] = f"HTTP {code}" if code else (str(exc)[:120] or type(exc).__name__)
            self.parsers[host] = parser
        return self.parsers[host]

    def allowed(self, url):
        parser = self._parser(url)
        return parser is not None and parser.allowed(ROBOTS_AGENT, url)

    def crawl_delay(self, url):
        """Seconds the host asks between requests (None when it says nothing or its robots.txt is unreadable)."""
        parser = self._parser(url)
        return parser.crawl_delay(ROBOTS_AGENT) if parser is not None else None


_WEB_PAGE = re.compile(r"^\s*(?:<!doctype|<html|<head|<body|<\?xml|<script|<meta|<title|<div)", re.I)
_CHALLENGE = re.compile(r"captcha|just a moment|attention required|access denied|are you a robot|verify you are human"
                        r"|pardon our interruption|connection verification|cf-chl|challenge-platform", re.I)


def robots_text(body, media=None):
    """True when an answer to /robots.txt is a text file, not a web page (a bot check, a login or error page)."""
    if media and media not in ("text/plain", "application/octet-stream", "text/x-robots", "application/text"):
        if media.startswith("text/html") or "xml" in media or "json" in media:
            return False
    head = (body or "")[:4096]
    return not (_WEB_PAGE.search(head) or (_CHALLENGE.search(head) and "user-agent" not in head.lower()))


def _no_rules(robots, url):
    parser = robots.parsers.get("{0.scheme}://{0.netloc}".format(urlsplit(url))) if hasattr(robots, "parsers") else None
    return parser is not None and not parser.groups


def _code(error, ai=False):
    """A photo request's failure as the run log's "kind/reason" (engine/runlog.py): never the exception's text (it
    can carry a URL)."""
    return runlog.code(*runlog.classify(error, ai))


def _split(code):
    kind, _, reason = code.partition("/")
    return kind, reason


def log_report(city, report, closed_hosts=None):
    """The fetch report as run-log lines (engine/runlog.py, component photos.fetch), for a public log: counts, image
    host names and reason codes only (never a photo or listing URL, an address, or anything a publisher served).
    One line for the listings; one per listing reason; one per image host with its counts and one per host and
    reason for the photos not fetched (photos=N); one per host not read now (`closed_host_codes`)."""
    out = report.get("outcomes") or {}
    runlog.event("photos.fetch", "OK", place=city, stage="listings", queued=report["listings"],
                 completed=out.get("completed", 0), partly=out.get("partly", 0), nothing=out.get("nothing", 0),
                 held=report.get("alreadyHeld", 0), passedOver=report.get("unreachable", 0),
                 switchedOff=report.get("skipped", 0), later=report.get("notReached", 0), photos=report["photos"],
                 mb=round(report["bytes"] / 1e6, 1), robotsRequests=report.get("robotsRequests") or 0,
                 budgetReached=1 if report.get("budgetReached") else None)
    for outcome, field in (("PARTIAL", "partlyWhy"), (None, "nothingWhy")):
        for code, n in sorted((out.get(field) or {}).items()):
            runlog.event("photos.fetch", outcome, *_split(code), city, None, "listing", listings=n)
    for code, n in sorted((report.get("passedOver") or {}).items()):
        runlog.event("photos.fetch", "SKIPPED", *_split(code), city, None, "listing", listings=n)
    for host, h in sorted((report.get("hosts") or {}).items()):
        runlog.event("photos.fetch", "OK", place=city, site=host, stage="photo", wanted=h["wanted"],
                     fetched=h["fetched"], requests=(report.get("hostRequests") or {}).get(host, 0))
        for code, n in sorted(h["notFetched"].items()):
            kind, reason = _split(code)
            runlog.event("photos.fetch", "SKIPPED" if reason == "cooling_down" else None, kind, reason, city, host,
                         "photo", photos=n)
    for host, (code, until) in sorted((closed_hosts or {}).items()):
        runlog.event("photos.fetch", "SKIPPED", *_split(code), city, host, "host", until=until)
    runlog.flush()


class PhotoHold:
    def __init__(self, root=HOLD_DIR, max_bytes=MAX_BYTES):
        self.root = Path(root)
        self.max_bytes = max_bytes

    # ---- layout --------------------------------------------------------------------------------------------
    def _dir(self, city, listing_url):
        return self.root / city / _key(listing_url)

    def manifest(self, city, listing_url):
        return _read_json(self._dir(city, listing_url) / MANIFEST) or {
            "url": listing_url, "photos": {}, "createdAt": None}

    def _save(self, city, listing_url, m):
        _write_json(self._dir(city, listing_url) / MANIFEST, m)

    def listings(self, city=None):
        cities = [city] if city else [p.name for p in self.root.iterdir() if p.is_dir()] if self.root.is_dir() else []
        for c in cities:
            base = self.root / c
            if base.is_dir():
                for d in base.iterdir():
                    m = _read_json(d / MANIFEST)
                    if m:
                        yield c, d, m

    def size(self):
        return sum(f.stat().st_size for f in self.root.rglob("*") if f.is_file()) if self.root.is_dir() else 0

    def _hosts_path(self):
        return self.root / "hosts.json"

    # ---- reading -------------------------------------------------------------------------------------------
    def held(self, city, listing_url, photo_url):
        entry = self.manifest(city, listing_url)["photos"].get(photo_url) or {}
        name = entry.get("file")
        # the manifest names a file in this listing's folder, as fetch writes it (p00.jpg); never a path
        path = self._dir(city, listing_url) / name if isinstance(name, str) and HELD_NAME.fullmatch(name) else None
        return path if path and path.is_file() else None

    def ready(self, city, listing_url, photo_urls):
        return all(self.held(city, listing_url, u) for u in photo_urls)

    def settled(self, city, listing_url, photo_urls):
        """How many of ``photo_urls`` are held, and whether every other one is gone at its host (404/410, never asked
        again): nothing more can come for this listing."""
        photos = self.manifest(city, listing_url)["photos"]
        held = sum(1 for u in photo_urls if self.held(city, listing_url, u))
        return held, all(self.held(city, listing_url, u) or (photos.get(u) or {}).get("gone") for u in photo_urls)

    def closed(self, city, listing_url, photo_urls, now=None):
        """Why the photos of ``photo_urls`` not held yet cannot be asked for now, from the hosts' remembered verdicts:
        "robots" when every such photo is on a host remembered as serving no usable robots.txt (strict mode, asked again
        after ROBOTS_RECHECK_DAYS), "cooling" when each is on such a host or one in a refusal cool-down, else None
        (something can still be fetched, or nothing is missing)."""
        now = (now or datetime.now(timezone.utc)).isoformat()
        hosts = _read_json(self._hosts_path()) or {}
        missing = [u for u in photo_urls if not self.held(city, listing_url, u)]
        if not missing:
            return None
        verdicts = set()
        for u in missing:
            record = hosts.get(urlsplit(u).netloc) or {}
            if (record.get("robotsUnreadableUntil") or "") > now:
                verdicts.add("robots")
            elif (record.get("coolUntil") or "") > now:
                verdicts.add("cooling")
            else:
                return None
        return "robots" if verdicts == {"robots"} else "cooling"

    def closed_host_codes(self, now=None):
        """{host: (run-log code, until)} for hosts not asked now (robots.txt not usable, or cooling down)."""
        now = (now or datetime.now(timezone.utc)).isoformat()
        out = {}
        for host, record in sorted((_read_json(self._hosts_path()) or {}).items()):
            if (record.get("robotsUnreadableUntil") or "") > now:
                out[host] = ("refused/robots_unreadable", record["robotsUnreadableUntil"])
            elif (record.get("coolUntil") or "") > now:
                out[host] = ("refused/cooling_down", record["coolUntil"])
        return out

    def closed_hosts(self, now=None):
        """{host: "robots.txt not usable until <date>" or "cooling down until <date>"} for hosts not asked now."""
        now = (now or datetime.now(timezone.utc)).isoformat()
        out = {}
        for host, record in sorted((_read_json(self._hosts_path()) or {}).items()):
            if (record.get("robotsUnreadableUntil") or "") > now:
                out[host] = f"robots.txt not usable until {record['robotsUnreadableUntil'][:10]}"
            elif (record.get("coolUntil") or "") > now:
                out[host] = f"cooling down until {record['coolUntil'][:10]}"
        return out

    def loader(self, city, listing_url, fallback):
        """A tagger loader: the held file when there is one, else ``fallback`` (the publisher)."""
        def load(photo_url):
            path = self.held(city, listing_url, photo_url)
            if path:
                return path.read_bytes(), path.suffix.lstrip(".")
            if (self.manifest(city, listing_url)["photos"].get(photo_url) or {}).get("gone"):
                # the host said this photo is gone (404/410): never asked again, the publisher fallback included
                raise urllib.error.HTTPError(photo_url, 410, "gone at its host (remembered)", {}, None)
            return fallback(photo_url)
        return load

    # ---- fetching ------------------------------------------------------------------------------------------
    def fetch(self, city, items, *, loader, shrink=None, robots=None, listing_limit=40, byte_budget=300_000_000,
              now=None, log=print, strict_robots=False, host_gap=None, host_jitter=0.0, host_cap=None,
              sleep=time.sleep, clock=time.monotonic):
        """Fetch the missing photos of ``items`` (tagger queue order): dicts with url, photoUrls, source, date.

        ``loader(url) -> (bytes, ext)`` is the tagger's downloader; ``shrink(path) -> jpeg bytes`` is optional.
        ``strict_robots``, ``host_gap``/``host_jitter`` (seconds) and ``host_cap`` (photos per host this run) are the
        capped places' rules (module docstring). A listing takes one of the run's ``listing_limit`` places only when
        something of it can be asked for now: one already fully held, or whose missing photos are all on hosts that
        are stopped, cooling down, at their cap, refused by robots.txt or gone (404/410, never asked again), is
        passed over with its reason. Returns a report: listings, photos and bytes fetched, ready listings, hosts stopped, failures,
        per host the photo requests made (``hostRequests``), robots.txt requests (``robotsRequests``), hosts left
        alone for their robots.txt (``robotsRefused``), and for the run's audit (``log_report``):
        ``hosts`` (per image host: photos wanted, fetched, and the reasons the rest were not), ``outcomes`` (per
        listing taken: completed, partly held, nothing held, with the main reason) and ``passedOver`` (reasons).
        Reasons are run-log codes ("kind/reason", engine/runlog.py): never a URL, an address or anything a
        publisher served. ``log`` gets the run-log lines of refusals as they happen.
        """
        from .listing_analysis import photos_disabled, sniff_image   # late import: listing_analysis imports this module

        now = now or datetime.now(timezone.utc)
        robots = robots or Robots(strict=strict_robots)
        hosts = _read_json(self._hosts_path()) or {}
        stopped, spent = set(), 0
        last, made = {}, {}
        report = {"listings": 0, "photos": 0, "bytes": 0, "ready": 0, "stoppedHosts": [], "failures": 0,
                  "skipped": 0, "budgetReached": False, "hostRequests": made, "robotsRefused": [], "capReached": [],
                  "unreachable": 0, "alreadyHeld": 0, "notReached": 0, "hosts": {}, "passedOver": {},
                  "outcomes": {"completed": 0, "partly": 0, "nothing": 0, "partlyWhy": {}, "nothingWhy": {}}}
        stop_why = {}   # host -> why it was stopped this run (for photos of later listings): a run-log code

        def say(outcome, code, host, stage, **counts):
            """A run-log line through ``log`` at once (a refusal or a host stopped). Not counted here: the photos it
            leaves unfetched are counted in ``hosts`` (log_report's per-host lines) and the host's date is in
            ``closed_host_codes``, so counting it too would add each refusal to the run report twice."""
            kind, reason = _split(code)
            log(runlog.text("photos.fetch", outcome, kind, reason, city, host, stage, **counts))

        def tally(host, why=None):
            """One wanted photo's outcome on ``host``: fetched (``why`` None) or not, and why."""
            h = report["hosts"].setdefault(host, {"wanted": 0, "fetched": 0, "notFetched": {}})
            h["wanted"] += 1
            if why is None:
                h["fetched"] += 1
            else:
                h["notFetched"][why] = h["notFetched"].get(why, 0) + 1
            return why

        def robots_ok(host, photo_url, record):
            """Strict mode: the host's robots.txt verdict, remembered ROBOTS_RECHECK_DAYS when it was unreadable."""
            if not strict_robots:
                return robots.allowed(photo_url)
            if (record.get("robotsUnreadableUntil") or "") > now.isoformat():
                return False
            ok = robots.allowed(photo_url)
            if host in robots.unreadable:
                why = (getattr(robots, "reasons", None) or {}).get(host) or "not served"
                record.update(robotsUnreadableUntil=(now + timedelta(days=ROBOTS_RECHECK_DAYS)).isoformat(),
                              lastError=f"robots.txt not usable: {why}")
                say("REFUSED", "refused/robots_unreadable", host, "robots", until=record["robotsUnreadableUntil"])
            else:
                record.pop("robotsUnreadableUntil", None)
                record["robots"] = "no rules (no file, or none for us)" if _no_rules(robots, photo_url) else "obeyed"
            return ok

        def robots_refusal(host, photo_url, record):
            """None when robots.txt lets this photo be read, else the reason in words."""
            if robots_ok(host, photo_url, record):
                return None
            if host not in report["robotsRefused"]:
                report["robotsRefused"].append(host)
            until = record.get("robotsUnreadableUntil") or ""
            if host in (getattr(robots, "unreadable", None) or ()) or until > now.isoformat():
                return "refused/robots_unreadable"
            return "refused/robots_disallow"

        def closed_why(host, record):
            """Why nothing may be asked of ``host`` now, before robots.txt (None: it may be asked)."""
            if host in stopped:
                return stop_why.get(host, "refused/cooling_down")
            if (record.get("coolUntil") or "") > now.isoformat():
                return "refused/cooling_down"
            return None

        def gone(photos, u):
            return bool((photos.get(u) or {}).get("gone"))

        def at_cap(host):
            """"limit/cap" when ``host`` has had its ``host_cap`` photos this run, else None."""
            if host_cap is None or made.get(host, 0) < host_cap:
                return None
            if host not in report["capReached"]:
                report["capReached"].append(host)
            return "limit/cap"

        def pass_over_why(item):
            """None when something of this listing can be asked for now, else why not: every wanted photo is held,
            or every one still missing is gone (404/410), on a host stopped, cooling down or at its per-run cap, or
            refused by its robots.txt (read once a run, as fetching would; strict mode remembers an unusable one for
            a week)."""
            photos = self.manifest(city, item["url"])["photos"]
            missing = [u for u in item["photoUrls"] if not self.held(city, item["url"], u)]
            if not missing:
                return "already held"
            open_ = [u for u in missing if not gone(photos, u)]
            if not open_:
                return "navigation/gone"   # only photos the host called gone (404/410) are missing
            whys = []
            for u in open_:
                host = urlsplit(u).netloc
                record = hosts.setdefault(host, {})
                why = closed_why(host, record) or at_cap(host) or robots_refusal(host, u, record)
                if why is None:
                    return None
                whys.append(why)
            return max(sorted(set(whys)), key=whys.count)

        def wait_for(host, photo_url):
            """Sleep until this host may be asked again; False when its Crawl-delay is too long to honour."""
            if host_gap is None:
                return True
            delay = robots.crawl_delay(photo_url)
            if delay is not None and not delay <= MAX_CRAWL_DELAY:
                return False
            gap = max(host_gap + random.uniform(0, host_jitter or 0), delay or 0)
            since = clock() - last.get(host, -1e18)
            if since < gap:
                sleep(gap - since)
            return True

        taken = 0
        for index, item in enumerate(items):
            if taken >= listing_limit:
                report["notReached"] = len(items) - index
                break
            if photos_disabled(item.get("source")):
                report["skipped"] += 1
                continue
            why = pass_over_why(item)
            if why == "already held":
                report["alreadyHeld"] += 1
                continue
            if why is not None:
                report["unreachable"] += 1
                report["passedOver"][why] = report["passedOver"].get(why, 0) + 1
                continue
            taken += 1
            m = self.manifest(city, item["url"])
            m.update(url=item["url"], source=item.get("source"), date=item.get("date"), address=item.get("address"))
            m["createdAt"] = m.get("createdAt") or now.isoformat()
            m["wanted"] = list(item["photoUrls"])
            report["listings"] += 1
            missed = []   # this listing's reasons for photos not fetched this run
            for n, photo_url in enumerate(item["photoUrls"]):
                if self.held(city, item["url"], photo_url):
                    continue
                host = urlsplit(photo_url).netloc
                record = hosts.setdefault(host, {})
                entry = m["photos"].setdefault(photo_url, {"failures": 0})
                if entry.get("gone"):
                    # the host said this photo is gone (404/410): never asked again, in every place
                    missed.append(tally(host, "navigation/gone"))
                    continue
                closed = closed_why(host, record)
                if closed:
                    missed.append(tally(host, closed))
                    continue
                if at_cap(host):
                    missed.append(tally(host, "limit/cap"))
                    continue
                refused = robots_refusal(host, photo_url, record)
                if refused:
                    entry.update(lastError="robots.txt disallows or is not served", failures=entry["failures"] + 1)
                    report["failures"] += 1
                    missed.append(tally(host, refused))
                    continue
                if not wait_for(host, photo_url):   # a Crawl-delay over MAX_CRAWL_DELAY: not read
                    stopped.add(host)
                    stop_why[host] = "refused/crawl_delay"
                    say("REFUSED", stop_why[host], host, "robots")
                    missed.append(tally(host, stop_why[host]))
                    continue
                made[host] = made.get(host, 0) + 1
                last[host] = clock()
                def refuse(why, code):
                    record["blocks"] = record.get("blocks", 0) + 1
                    days = COOL_DOWN_DAYS[min(record["blocks"], len(COOL_DOWN_DAYS)) - 1]
                    record.update(coolUntil=(now + timedelta(days=days)).isoformat(), lastError=why)
                    stopped.add(host)
                    stop_why[host] = "refused/cooling_down"   # its later photos this run: the host rests
                    report.setdefault("refusals", {})[host] = code
                    say(None, code, host, "photo", until=record["coolUntil"])
                try:
                    body, ext = loader(photo_url)
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 429) or (strict_robots and exc.code not in (404, 410)):
                        refuse(f"HTTP {exc.code}", _code(exc))
                    elif exc.code in (404, 410):
                        entry["gone"] = True
                    entry.update(lastError=f"HTTP {exc.code}", failures=entry["failures"] + 1)
                    report["failures"] += 1
                    missed.append(tally(host, _code(exc)))
                    continue
                except (OSError, ValueError) as exc:
                    if strict_robots:   # a bot check or other non-image answer, a server fault, no answer: stop
                        refuse(str(exc)[:200] or type(exc).__name__, _code(exc))
                    entry.update(lastError=str(exc)[:200], failures=entry["failures"] + 1)
                    report["failures"] += 1
                    missed.append(tally(host, _code(exc)))
                    continue
                record["blocks"] = 0
                data, suffix = body, ext
                if shrink is not None:
                    with tempfile.TemporaryDirectory(prefix="realist-hold-") as tmp:
                        src = Path(tmp, f"in.{ext}")
                        src.write_bytes(body)
                        try:
                            data, suffix = shrink(src), "jpg"
                        except (OSError, ValueError) as exc:   # the original is kept
                            runlog.event("photos.fetch", "FAILED", "internal", type(exc).__name__, city, host, "shrink",
                                         error=exc)
                if not sniff_image(data):
                    entry.update(lastError="not an image after shrinking", failures=entry["failures"] + 1)
                    report["failures"] += 1
                    missed.append(tally(host, "parse/not_image"))
                    continue
                if spent + len(data) > byte_budget:
                    report["budgetReached"] = True
                    missed.append(tally(host, "limit/budget"))
                    break
                d = self._dir(city, item["url"])
                d.mkdir(parents=True, exist_ok=True)
                # numbered by position in this run's wanted list, never over a file another held photo still uses
                # (a listing's wanted list can change, e.g. more photos a listing, while earlier photos stay held)
                used = {Path(e["file"]).stem for u, e in m["photos"].items() if u != photo_url and e.get("file")}
                i = n
                while f"p{i:02d}" in used:
                    i += 1
                name = f"p{i:02d}.{suffix}"
                (d / name).write_bytes(data)
                entry.update(file=name, bytes=len(data), fetchedAt=now.isoformat(), lastError=None)
                spent += len(data)
                report["photos"] += 1
                tally(host)
            self._save(city, item["url"], m)
            out = report["outcomes"]
            if self.ready(city, item["url"], item["photoUrls"]):
                report["ready"] += 1
                out["completed"] += 1
            else:
                kind = "partly" if any(self.held(city, item["url"], u) for u in item["photoUrls"]) else "nothing"
                out[kind] += 1
                main = max(sorted(set(missed)), key=missed.count) if missed else "limit/not_reached"
                out[kind + "Why"][main] = out[kind + "Why"].get(main, 0) + 1
            if report["budgetReached"]:
                report["notReached"] = len(items) - index - 1
                break
        report["bytes"] = spent
        report["stoppedHosts"] = sorted(stopped)
        report["robotsRequests"] = len(robots.asked) if hasattr(robots, "asked") else None
        _write_json(self._hosts_path(), hosts)
        self.enforce_cap(log=log)
        return report

    # ---- deleting ------------------------------------------------------------------------------------------
    def purge(self, city, listing_url):
        d = self._dir(city, listing_url)
        if d.is_dir():
            shutil.rmtree(d)
            return True
        return False

    def purge_where(self, city=None, source=None, url=None):
        """Delete held listings by publisher and/or listing URL (takedowns). Returns how many were removed."""
        from .listing_analysis import _source_key
        gone = 0
        for c, d, m in list(self.listings(city)):
            if (source and _source_key(m.get("source")) == _source_key(source)) or (url and m.get("url") == url):
                shutil.rmtree(d)
                gone += 1
        return gone

    def purge_all(self):
        if self.root.is_dir():
            shutil.rmtree(self.root)

    def expire(self, city, active, now=None, log=print):
        """Delete listings no longer in ``active`` (url -> list date), more than RETENTION_DAYS past their list
        date, or held more than MAX_HOLD_DAYS untagged; then enforce the size cap. Returns how many went."""
        now = now or datetime.now(timezone.utc)
        gone = 0
        for c, d, m in list(self.listings(city)):
            listed = active.get(m.get("url"), m.get("date"))
            try:
                too_old = listed and date.fromisoformat(str(listed)[:10]) < now.date() - timedelta(days=RETENTION_DAYS)
            except ValueError:
                too_old = False
            created = m.get("createdAt") or ""
            stale = created and created < (now - timedelta(days=MAX_HOLD_DAYS)).isoformat()
            if m.get("url") not in active or too_old or stale:
                shutil.rmtree(d)
                gone += 1
        self.enforce_cap(log=log)
        return gone

    def enforce_cap(self, log=print):
        """Evict whole listings, oldest first, until the hold is under ``max_bytes``."""
        total = self.size()
        if total <= self.max_bytes:
            return 0
        held = sorted(self.listings(), key=lambda t: t[2].get("createdAt") or "")
        gone = 0
        for _, d, _ in held:
            if total <= self.max_bytes:
                break
            total -= sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d)
            gone += 1
        if gone:   # over max_bytes: whole listings evicted, oldest first
            runlog.event("photos.fetch", "OK", stage="evict", evicted=gone, capGb=round(self.max_bytes / 1e9, 1))
        return gone

    def status(self):
        out = {"bytes": self.size(), "listings": 0, "photos": 0, "byCity": {}}
        for c, d, m in self.listings():
            n = sum(1 for e in m.get("photos", {}).values() if e.get("file"))
            out["listings"] += 1
            out["photos"] += n
            out["byCity"][c] = out["byCity"].get(c, 0) + 1
        return out


def check_published(*roots, stores=(), hold_root=HOLD_DIR):
    """Problems if held photos (or anything else that is not a defect crop) could be published or committed.

    For every folder in ``roots`` (published or committed, e.g. web/public/data) and ``stores`` (analysis stores,
    e.g. store/listing-analysis):
    - no hold manifest anywhere;
    - image files only inside a ``crops`` folder, and no bigger than a crop (CROP_MAX_BYTES);
    - no file byte-identical to a held photo.
    For ``stores`` also: no JSON mentions a publisher photo URL ("photoUrls" or an http(s) image link). The
    harvester's own listing snapshots carry photo URLs by design and are not checked for them.
    Descriptions: a publisher's description text (a string-valued "description" field) must not appear in any file of
    ``roots`` or ``stores``, listing-detail files included (only the harvester's raw snapshots, which the pipeline
    deletes before publishing, are exempt). Nor may any JSON carry a "quote" field (the words of a description that
    back a fact are for the summariser's checks only), or a listing fact ([{"text", "kind"}] under "facts", engine/
    listing_summary.py) longer than the summariser's limits. A text "summary" (the card summary) may appear only on the
    cards of a ``<city>/listing-cards.json`` and in a store's ``summaries/`` folder, within the summariser's limits.
    A listing-detail file must not carry a photo URL either.
    A published file (``roots``; a local run's own analysis store at analysis/<city>.json excepted) must not carry a
    suspected photo edit: an edit-suspicion kind (heavily_edited, ai_generated, sky_replaced, virtually_staged) or a
    "suspected" list of entries, nor a photo inconsistency without its two crops. A store (``stores``, .json and
    .jsonl) must not keep one either: no edit-suspicion kind and no "edit_suspicions" list with entries (the store is
    committed to the public data branch; listing_analysis.scrub_record drops the retired answers on every write).
    """
    held = set()
    hold_root = Path(hold_root)
    if hold_root.is_dir():
        for f in hold_root.rglob("*"):
            if f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES:
                held.add(hashlib.sha256(f.read_bytes()).hexdigest())
    problems = []
    store_roots = {Path(p) for p in stores}
    for root in [Path(p) for p in roots] + sorted(store_roots):
        if not root.exists():
            continue
        for f in root.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(root).as_posix()
            if f.name == MANIFEST:
                problems.append(f"{root}/{rel}: photo-hold manifest")
            if f.suffix.lower() in IMAGE_SUFFIXES:
                if "crops" not in rel.split("/")[:-1]:
                    problems.append(f"{root}/{rel}: image outside a crops folder")
                elif f.stat().st_size > CROP_MAX_BYTES:
                    problems.append(f"{root}/{rel}: larger than a defect crop")
                if held and hashlib.sha256(f.read_bytes()).hexdigest() in held:
                    problems.append(f"{root}/{rel}: identical to a held photo")
            if f.suffix == ".json" and f.stat().st_size < 50_000_000:
                text = f.read_text(errors="replace")
                detail = root not in store_roots and _is_detail(rel)
                if (root in store_roots or detail) and ('"photoUrls"' in text or _has_image_url(text)):
                    problems.append(f"{root}/{rel}: contains publisher photo URLs")
                snapshot = _is_snapshot(rel, root in store_roots)
                if _DESCRIPTION.search(text) and not snapshot:
                    problems.append(f"{root}/{rel}: publisher description")
                if not snapshot and _QUOTE.search(text):
                    problems.append(f"{root}/{rel}: a quote field (description words)")
                if root not in store_roots and not _is_local_store(rel) and (_EDIT_KIND.search(text)
                                                                         or _SUSPECTED.search(text)):
                    problems.append(f"{root}/{rel}: a suspected photo edit (its kind or wording) in a published file")
                if root not in store_roots and ('"inconsistencies"' in text or '"differences"' in text):
                    bare = _unpaired(text)
                    if bare:
                        problems.append(f"{root}/{rel}: {bare} photo inconsistencies without their crop pair")
                if '"shares"' in text or '"share"' in text:
                    big = _oversize_pairs(text)
                    if big:
                        problems.append(f"{root}/{rel}: {big} photo-difference crops over the size limit")
                if not snapshot and ('"facts"' in text or '"summary"' in text):
                    long_, summaries = _ai_text(text)
                    if long_:
                        problems.append(f"{root}/{rel}: {long_} listing facts longer than the summariser allows")
                    allowed = (rel.split("/")[0] == "summaries" if root in store_roots
                               else len(rel.split("/")) == 2 and rel.endswith("/listing-cards.json"))
                    if summaries and not allowed:
                        problems.append(f"{root}/{rel}: a text summary outside the listing cards")
                    elif summaries:
                        from .listing_summary import SUMMARY_CHARS, SUMMARY_WORDS
                        n = sum(len(x) > SUMMARY_CHARS or len(x.split()) > SUMMARY_WORDS for x in summaries)
                        if n:
                            problems.append(f"{root}/{rel}: {n} card summaries longer than the summariser allows")
            if root in store_roots and f.suffix in (".json", ".jsonl") and f.stat().st_size < 50_000_000:
                text = f.read_text(errors="replace")
                if _EDIT_KIND.search(text) or _EDIT_ANSWER.search(text):
                    # the store goes to the public data branch: the model's retired edit answers are never kept
                    problems.append(f"{root}/{rel}: a suspected photo edit (the model's retired answer) in the store")
    return problems


_DESCRIPTION = re.compile(r'"description"\s*:\s*"')
_QUOTE = re.compile(r'"quote"\s*:')
# The model's suspicion that a photo was edited, staged, generated or had its sky replaced is never published (owner's
# rule): a published file carries only checked crop pairs from the compare pass (listing_analysis._compact_photo).
# The seller's own label ("editing.labelled") is a statement of the listing and may be repeated.
_EDIT_KIND = re.compile(r'"kind"\s*:\s*"(?:heavily_edited|ai_generated|sky_replaced|virtually_staged)"')
_SUSPECTED = re.compile(r'"suspected"\s*:\s*\[\s*\{')
# in a store (listing_analysis.RETIRED_TAG_FIELDS): an edit-suspicion answer with entries
_EDIT_ANSWER = re.compile(r'"edit_suspicions"\s*:\s*\[\s*\{')


def _unpaired(text):
    """How many published photo inconsistencies lack their two crops: a detail file's "inconsistencies" items and a
    listing-tags file's "differences" items. Owner's rule (2026-12-07): never a line the reader has to go and find."""
    try:
        data = json.loads(text)
    except ValueError:
        return 0
    n, stack = 0, [data]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("inconsistencies", "differences") and isinstance(v, list):
                    n += sum(1 for d in v if isinstance(d, dict) and "text" in d
                             and not (isinstance(d.get("crops"), list) and len(d["crops"]) == 2))
                stack.append(v)
        elif isinstance(x, list):
            stack.extend(x)
    return n


def _is_local_store(rel):
    """``analysis/<city>.json`` under a published root: the analysis store a local run keeps there by default
    (``--cache-dir`` unset). Not part of the published output: CI keeps the store in store/listing-analysis and
    writes only analysis/crops/ under the site's data folder."""
    parts = rel.split("/")
    return len(parts) == 2 and parts[0] == "analysis" and parts[1].endswith(".json")


def _oversize_pairs(text):
    """How many photo-difference crops in a JSON text are over listing_analysis.DIFF_CROP_MAX_SHARE of their photo,
    or carry no share at all: a difference's "crops" with "shares" (the analysis store, listing-tags.json), and a
    detail file's inconsistency crops ({"src", "share"}). The site never reproduces a photo; each crop is a small part."""
    from .listing_analysis import DIFF_CROP_MAX_SHARE, DIFF_SHARE_SLACK
    try:
        doc = json.loads(text)
    except ValueError:
        return 0
    ok = lambda v: type(v) in (int, float) and 0 < v <= DIFF_CROP_MAX_SHARE + DIFF_SHARE_SLACK
    n, todo = 0, [doc]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            crops = x.get("crops")
            if "shares" in x and isinstance(crops, list):
                shares = x.get("shares") if isinstance(x.get("shares"), list) else []
                n += sum(1 for i in range(len(crops)) if i >= len(shares) or not ok(shares[i]))
            elif isinstance(crops, list) and any(isinstance(c, dict) and "share" in c for c in crops):
                n += sum(1 for c in crops if isinstance(c, dict) and not ok(c.get("share")))
            todo.extend(x.values())
        elif isinstance(x, list):
            todo.extend(x)
    return n


def _ai_text(text):
    """(how many listing facts break listing_summary's FACT_CHARS / FACT_WORDS limits, every text-valued "summary")
    in a JSON text. Facts are the items of a "facts" list that are objects with a "text" and a "kind" (a card's "facts"
    object of beds and baths is not one); a listing-cards file's own "summary" counts object is not text."""
    from .listing_summary import FACT_CHARS, FACT_WORDS
    try:
        doc = json.loads(text)
    except ValueError:
        return 0, []
    n, todo, summaries = 0, [doc], []
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            facts = x.get("facts")
            if isinstance(facts, list):
                for f in facts:
                    if isinstance(f, dict) and "text" in f and "kind" in f:
                        t = str(f.get("text") or "")
                        n += len(t) > FACT_CHARS or len(t.split()) > FACT_WORDS
            if isinstance(x.get("summary"), str):
                summaries.append(x["summary"])
            todo.extend(x.values())
        elif isinstance(x, list):
            todo.extend(x)
    return n, summaries


def _is_detail(rel):
    parts = rel.split("/")
    return len(parts) == 3 and parts[1] == "listing-detail" and parts[2].endswith(".json")


def _is_snapshot(rel, in_store):
    """The harvester's own raw snapshots (never published: the pipeline deletes them from the site folder first)."""
    return not in_store and rel.split("/")[-1] in ("listings.json", "new-listings.json")


def _has_image_url(text):
    return bool(re.search(r"https?://[^\"\s]+\.(?:jpe?g|png|gif|webp)\b", text, re.I))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--hold", type=Path, default=HOLD_DIR)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--purge-all", action="store_true", help="delete every held photo")
    parser.add_argument("--check", nargs="+", metavar="DIR", help="publish guard: exit 1 if held photos could leak")
    parser.add_argument("--check-store", nargs="+", default=[], metavar="DIR",
                        help="analysis stores to check too (also for publisher photo URLs)")
    args = parser.parse_args(argv)
    hold = PhotoHold(args.hold)
    if args.purge_all:
        hold.purge_all()
        print(f"photo hold {args.hold} purged")
    if args.check:
        problems = check_published(*args.check, stores=args.check_store, hold_root=args.hold)
        for p in problems:
            runlog.say(f"::error::{p}" if os.environ.get("GITHUB_ACTIONS") else p)
        runlog.event("publish", None, *(("data", "guard") if problems else (None, None)), stage="photos",
                     problems=len(problems), folders=len(args.check + args.check_store))
        runlog.summary()
        if problems:
            return 1
    if args.status or not (args.purge_all or args.check):
        s = hold.status()
        print(f"photo hold {args.hold}: {s['listings']} listings, {s['photos']} photos, {s['bytes'] / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    runlog.begin()
    sys.exit(main())
