import hashlib
import http.cookiejar
import json
import math
import os
import re
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request

from ..netguard import check_url, opener, urlopen_public as urlopen   # https, public hosts, redirects re-checked

CITIES = {
    "philadelphia": ("Philadelphia", "PA", "America/New_York"),
    "nyc": ("New_York", "NY", "America/New_York"),
    "chicago": ("Chicago", "IL", "America/Chicago"),
    # Read only by the local-site readers that name them in PATHS (MLSListings and the Luxury Presence brokerages):
    # every reader declares its cities, so no national site is pointed at these places.
    "san-francisco": ("San Francisco", "CA", "America/Los_Angeles"),
    "alameda": ("Alameda County", "CA", "America/Los_Angeles"),
    # Read only by the two Norfolk brokerage sites (engine/listing_sources/sierra), which name it in PATHS.
    "norfolk": ("Norfolk", "VA", "America/New_York"),
}
USER_AGENT = "Realist/2.0 (public housing data research)"
# A browser-like identity pool for the rental watch's plain sources, used only when REALIST_RENT_HTTP_UA=rotate opts in
# (rent_user_agent); the default is the honest USER_AGENT. One identity per source and day.
STEALTH_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)
STEALTH_USER_AGENT = STEALTH_USER_AGENTS[0]


def rent_user_agent(key=""):
    """The honest UA by default. `REALIST_RENT_HTTP_UA=rotate` opts into the browser-like pool (one per source and
    day); any other non-empty value is used verbatim."""
    value = os.environ.get("REALIST_RENT_HTTP_UA", "").strip()
    if value.lower() in ("honest", "realist", ""):
        return USER_AGENT
    if value.lower() in ("rotate", "stealth"):
        digest = hashlib.sha256(f"{key}:{date.today().isoformat()}".encode()).digest()
        return STEALTH_USER_AGENTS[int.from_bytes(digest[:4], "big") % len(STEALTH_USER_AGENTS)]
    return value
# Titles of interstitial bot-check pages. Such a page means the publisher is declining automated reads.
CHALLENGE_TITLES = re.compile(r"<title[^>]*>\s*(Just a moment|Attention Required|Access denied|Access to this page has been denied|Connection Verification"
                              r"|Pardon Our Interruption|Are you a robot)", re.I)


class InactiveListing(ValueError):
    """The property page explicitly reports that a search result is no longer active."""


class Blocked(OSError):
    """The publisher refused the request (HTTP 403/429 or a bot-check page). Back off; never work around it."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.html = html
        self.links = set()
        self.metadata = {}
        self.schema_scripts = []
        self.scripts = {}
        self.capture = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.capture = None
            if attrs.get("type") == "application/ld+json":
                self.capture = "schema"
            elif attrs.get("type") == "application/json":
                self.capture = attrs.get("id")
        elif tag == "meta" and attrs.get("property"):
            self.metadata[attrs["property"]] = attrs.get("content")
        elif tag == "a":
            self.links.add(attrs.get("href"))

    def handle_endtag(self, tag):
        if tag == "script":
            self.capture = None

    def handle_data(self, data):
        if self.capture == "schema":
            self.schema_scripts.append(data)
        elif self.capture:
            self.scripts[self.capture] = data

    def schema(self):
        for raw in self.schema_scripts:
            obj = json.loads(raw)
            if isinstance(obj, list):
                yield from obj
            elif isinstance(obj, dict):
                yield from obj.get("@graph", [obj])

    def payload(self, name):
        if name not in self.scripts:
            raise ValueError(f"Missing published page data ({name})")
        return json.loads(self.scripts[name])

    def flight(self):
        """The text a Next.js app-router page streams in its self.__next_f.push([1, "..."]) scripts."""
        chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', self.html)
        return "".join(json.loads(chunk) for chunk in chunks)


def _read(url, request, open_url):
    try:
        response = open_url(request, timeout=12)
    except HTTPError as exc:
        if exc.code in (403, 429):
            raise Blocked(f"HTTP {exc.code} from {url}", exc.code) from exc
        raise
    with response:
        if response.url != url:
            raise ValueError("Listing page redirected")
        body = response.read(8_000_001)
        if len(body) > 8_000_000:
            raise ValueError("Listing page exceeds size limit")
        if response.status == 202 and not body:
            raise Blocked(f"Empty HTTP 202 (bot check) from {url}", 202)
    html = body.decode("utf-8")
    if CHALLENGE_TITLES.search(html[:20_000]):
        raise Blocked(f"Bot-check page from {url}", response.status)
    return Page(html)


def fetch(url):
    request = Request(url, headers={"User-Agent": USER_AGENT})
    return _read(url, request, urlopen)


class Session:
    """A small per-source HTTP session: cookies from the first page are sent back, and a referer is supplied.

    The default is the honest UA. `REALIST_RENT_HTTP_UA=rotate` opts into a browser-like identity, or a specific
    string can be supplied. This is a session, not a browser fingerprint: the TLS and HTTP stack are still Python's.
    """

    def __init__(self, referer=None, user_agent=None):
        self.jar = http.cookiejar.CookieJar()
        self.open = opener(self.jar).open
        self.user_agent = user_agent or USER_AGENT
        self.headers = {"User-Agent": self.user_agent,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "en-US,en;q=0.9", "Cache-Control": "no-cache"}
        if self.user_agent != USER_AGENT:
            self.headers.update({"Upgrade-Insecure-Requests": "1", "Sec-Fetch-Dest": "document",
                                 "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin",
                                 "Sec-Fetch-User": "?1"})
        if referer:
            self.headers["Referer"] = referer

    def __call__(self, url):
        check_url(url)
        request = Request(url, headers=self.headers)
        return _read(url, request, self.open)


# One fixed, internally consistent identity per TLS profile. The UA and Client Hints must match the TLS/HTTP2
# fingerprint; rotating either would make the mismatch obvious again.
TLS_IDENTITIES = {
    "chrome": {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36",
        "hints": {'sec-ch-ua': '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
                  "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"'},
    },
    "edge": {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
        "hints": {'sec-ch-ua': '"Microsoft Edge";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
                  "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"'},
    },
    "safari": {
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.1 Safari/605.1.15",
        "hints": {},
    },
}


class TlsSession:
    """Optional curl_cffi transport with a browser TLS/HTTP2 fingerprint and a matching fixed identity.

    Opt-in only (`REALIST_RENT_HTTP_TLS=chrome`, `edge`, or `safari`). Unlike the rotating UA pool, this keeps one
    identity for the whole run: the UA and Client Hints match the impersonated TLS profile. It still cannot run the
    page's JavaScript, so a stricter bot check will challenge it. The plain `Session` remains the safer default.
    """

    def __init__(self, referer=None, impersonate="chrome", user_agent=None):
        if impersonate not in TLS_IDENTITIES:
            raise ValueError(f"unknown TLS identity {impersonate!r}")
        from curl_cffi import requests as curl_requests   # optional dependency
        identity = TLS_IDENTITIES[impersonate]
        self.session = curl_requests.Session(impersonate=impersonate)
        self.headers = {"User-Agent": user_agent or identity["ua"],
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "en-US,en;q=0.9", "Cache-Control": "no-cache",
                        "Upgrade-Insecure-Requests": "1", "Sec-Fetch-Dest": "document",
                        "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin",
                        "Sec-Fetch-User": "?1"}
        if user_agent is None:
            self.headers.update(identity["hints"])
        if referer:
            self.headers["Referer"] = referer

    def __call__(self, url):
        check_url(url)
        current = url
        for _ in range(5):
            response = self.session.get(current, headers=self.headers, timeout=12, allow_redirects=False)
            status = response.status_code
            if status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise ValueError("Listing page redirected without a location")
                current = urljoin(current, location)
                check_url(current)
                continue
            if status in (403, 429):
                raise Blocked(f"HTTP {status} from {current}", status)
            if status >= 400:
                raise HTTPError(current, status, getattr(response, "reason", ""), response.headers, None)
            text = response.text
            if len(text) > 8_000_000:
                raise ValueError("Listing page exceeds size limit")
            if status == 202 and not text:
                raise Blocked(f"Empty HTTP 202 (bot check) from {current}", 202)
            if CHALLENGE_TITLES.search(text[:20_000]):
                raise Blocked(f"Bot-check page from {current}", status)
            return Page(text)
        raise ValueError("Listing page redirected too many times")


def script_value(text, key, start=0):
    """Decode the JSON value written on its own line as `key: <json>` in an inline page-state script, after `start`."""
    match = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*:[ \t]*", re.M).search(text, start)
    if not match:
        raise ValueError(f"Missing published page data ({key})")
    return json.JSONDecoder().raw_decode(text, match.end())[0]


def day_at(value, zone):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(zone).date() if stamp.tzinfo else None
    except ValueError:
        return None


def valid_price(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def photo_urls(urls, prefix):
    return list(dict.fromkeys(url for url in urls if isinstance(url, str) and url.startswith(prefix)))


def number(value, minimum=0):
    """A published count or area ("1,667", "3.0", 4) as a number, or None when absent or below `minimum`."""
    if isinstance(value, str):
        value = value.replace(",", "").strip()
        try:
            value = float(value)
        except ValueError:
            return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
        return None
    return int(value) if value == int(value) else value


def facts(beds=None, baths=None, sqft=None, kind=None, lat=None, lon=None, zip_code=None):
    """Optional home facts in the shared row field names, leaving out whatever the page does not publish."""
    lat, lon = number(lat, -90), number(lon, -180)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        lat = lon = None
    zip_code = zip_code.strip()[:5] if isinstance(zip_code, str) and re.match(r"\s*\d{5}", zip_code) else None
    values = {"beds": number(beds), "baths": number(baths, 0.5), "sqft": number(sqft, 1),
              "type": kind.strip() if isinstance(kind, str) and kind.strip() else None,
              "lat": lat, "lon": lon, "zip": zip_code}
    return {k: v for k, v in values.items() if v is not None}


def zip_of(address):
    match = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", address or "")
    return match[1] if match else None
