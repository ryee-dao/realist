"""robots.txt read the way RFC 9309 (the Robots Exclusion Protocol) specifies. Standard library only.

Python's urllib.robotparser differs from the RFC in ways that matter for the listing readers:
  * it ends a group at a blank line, so "User-agent: *", a blank line, then "Disallow: /x" loses the rule;
  * it treats "*" and "$" in a path as literal characters, so "Disallow: */mls_" or "Disallow: /*?sort=" never match;
  * it applies the first matching rule rather than the most specific one, and it has no "allow wins a tie" rule.

Here, as in the RFC:
  * a group is one or more consecutive User-agent lines and the rules after them; blank lines, comments, Sitemap,
    Crawl-delay and unknown lines neither end a group nor end its run of User-agent lines (only a User-agent line
    after an Allow/Disallow rule starts a new group); a leading byte-order mark is ignored;
  * the crawler's product token ("Realist") is compared case-insensitively with each User-agent value (a value's
    "/version" and anything after a space are ignored); every group naming the token is combined, otherwise every
    "*" group is, otherwise nothing applies;
  * rules match the URL's path and query from the start; "*" matches any run of characters and a trailing "$"
    anchors the end (matched without regular expressions, so a hostile pattern cannot make matching slow); the
    longest matching pattern wins, and on equal length Allow wins; no match allows;
  * "/robots.txt" itself is always allowed.
Crawl-delay is not in the RFC; it is read from the applicable groups (the largest value) so readers can honour it.
A value that is not a plain number is read defensively: the largest number in it, "inf" as infinity; NaN and
negative values are ignored. Callers cap it (MAX_CRAWL_DELAY): a site asking for more is not read at all.
"""
import math
import re
from urllib.parse import quote, unquote, urlsplit

MAX_BYTES = 500_000   # the RFC's minimum a parser must read (500 KiB); anything after it is ignored
MAX_CRAWL_DELAY = 60  # seconds; a robots.txt asking for longer means the readers leave that host alone


class CrawlDelayTooLong(ValueError):
    """robots.txt asks for more than MAX_CRAWL_DELAY seconds between requests: do not read that host."""


def parse_delay(value):
    text = value.strip().lower()
    if "inf" in text:
        return math.inf
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?(?:e[+-]?\d+)?", text)]
    numbers = [n for n in numbers if not math.isnan(n) and n >= 0]
    return max(numbers) if numbers else None
_SAFE = "/?=&;:@!$'()*+,%-._~"


def _normalise(text):
    """Percent-encode so that "%7E" and "~", or "é" and "%C3%A9", compare equal (RFC 9309 section 2.2.2)."""
    return quote(unquote(text), safe=_SAFE)


def _token(value):
    return value.strip().split("/")[0].split()[0].lower() if value.strip() else ""


class _Rule:
    __slots__ = ("allow", "path", "length", "parts", "anchored")

    def __init__(self, allow, path):
        self.allow = allow
        self.path = _normalise(path)
        self.length = len(self.path)
        self.anchored = self.path.endswith("$")
        self.parts = (self.path[:-1] if self.anchored else self.path).split("*")

    def matches(self, target):
        """Glob match from the start: each literal piece found leftmost after the previous one (linear time)."""
        first, *rest = self.parts
        if not target.startswith(first):
            return False
        pos = len(first)
        if not rest:
            return pos == len(target) if self.anchored else True
        *middle, last = rest
        for piece in middle:
            found = target.find(piece, pos)
            if found < 0:
                return False
            pos = found + len(piece)
        if self.anchored:
            return target.endswith(last) and len(target) - len(last) >= pos
        return target.find(last, pos) >= 0


class RobotsFile:
    """One host's robots.txt. `allowed(agent, url_or_path)` and `crawl_delay(agent)`."""

    def __init__(self, text):
        self.groups = []   # [{"agents": [...], "rules": [_Rule], "delay": float|None}]
        current, in_agents = None, False
        for raw in (text or "")[:MAX_BYTES].lstrip("\ufeff").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue   # blank lines and junk do not end a group
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower().replace("_", "-")
            if key in ("user-agent", "useragent"):
                if not in_agents:
                    current = {"agents": [], "rules": [], "delay": None}
                    self.groups.append(current)
                current["agents"].append(_token(value))
                in_agents = True
                continue
            if current is None:
                continue   # rules before any User-agent line apply to nobody
            if key in ("allow", "disallow"):
                in_agents = False
                if value:   # an empty Disallow allows everything: no rule
                    current["rules"].append(_Rule(key == "allow", value))
            elif key in ("crawl-delay", "crawldelay"):
                delay = parse_delay(value)   # does not end the run of User-agent lines
                if delay is not None:
                    current["delay"] = max(delay, current["delay"] or 0)
            # Sitemap and unknown keys neither end the group nor start one.

    def _groups(self, agent):
        token = _token(agent)
        mine = [g for g in self.groups if token and token in g["agents"]]
        return mine or [g for g in self.groups if "*" in g["agents"]]

    def verdict(self, agent, target):
        """(allowed, the deciding rule's normalised pattern or None)."""
        parts = urlsplit(target)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        path = _normalise(path)
        if path == "/robots.txt":
            return True, None
        best = None
        for group in self._groups(agent):
            for rule in group["rules"]:
                if rule.matches(path) and (best is None or rule.length > best.length
                                           or (rule.length == best.length and rule.allow and not best.allow)):
                    best = rule
        return (True, None) if best is None else (best.allow, ("Allow: " if best.allow else "Disallow: ") + best.path)

    def allowed(self, agent, target):
        return self.verdict(agent, target)[0]

    def crawl_delay(self, agent):
        delays = [g["delay"] for g in self._groups(agent) if g["delay"] is not None]
        return max(delays) if delays else None


# ---- the one exception to "an unreadable robots.txt means stay away" ---------------------------------------------
# Owner's rule, 2026-12-03: when a host will not serve its robots.txt (it answers 4xx, e.g. 403), the engine may still
# read PUBLIC GOVERNMENT DATA that an agency published for download there, and only in the folders listed here. Reason:
# these hosts are shared file or map servers that answer every path outside the agency's own folder with 403,
# robots.txt included; the agency links the data from its own site for anyone to download, and nothing tells crawlers
# to stay away. Listing sites, brokerages and any other non-government host never get this exception: for them an
# unreadable robots.txt means the engine does not read the host at all (engine/photo_hold.py and the listing readers
# keep their own strict checks). A robots.txt that CAN be read is always obeyed, Crawl-delay included, on these hosts
# too; a refusal of the data itself (401/403 on the data, an ArcGIS "not allowed") still stops the source.
# Keyed on host, then on path prefix: ArcGIS Online (services*.arcgis.com) is shared by thousands of organisations,
# each under its own first path segment (the organisation id), so the exception covers only the listed organisations'
# folders; every path a source will request must fall under a listed prefix, or the host is treated as unlisted.
# Organisation owners checked against ArcGIS Online's own metadata (item owners, portal records), 2026-12-03.
GOVERNMENT_DATA_HOSTS = {
    # Alameda County's ArcGIS Online organisation (items owned by AlamedaCounty.CA.US): the Assessor's transfer list,
    # tax rolls and parcels; linked from the county's open-data portal data.acgov.org, whose own robots.txt is readable
    # (and obeyed: 60-second Crawl-delay)
    "services5.arcgis.com": {"/ROBnTHSNjoZ2Wm1P/": "Alameda County Assessor data (ArcGIS Online)"},
    # the Berkeley Police Department's organisation (items owned by *_berkeleypd accounts): its case file with
    # locations, item 9e26f43ad0474496bf3d1828a3d363b8 (engine/sources/alameda_incidents.py)
    "services7.arcgis.com": {"/vIHhVXjE1ToSg0Fz/": "City of Berkeley Police data (ArcGIS Online)"},
    # the San Francisco Assessor's roll spreadsheets, linked from www.sf.gov/resource--secured-property-tax-data
    "media.api.sf.gov": {"/documents/": "San Francisco Assessor roll files (sf.gov media)"},
    # the City of Norfolk's public GIS server: it serves no robots.txt at all (404 when checked, 2026-12-10, so no rules
    # are published); only its OpenData folder (the Planning District outlines, engine/sources/norfolk.py), which the
    # city lists on its open-data portal
    "gisshare.norfolk.gov": {"/pubserver/rest/services/OpenData/": "City of Norfolk open GIS data",
                             # the Real Estate Assessor's public property table behind the city's property search
                             # (engine/sources/norfolk.py RECORDS), answered without sign-in; read at 2.5 s a request
                             "/server/rest/services/NORFOLKAIR/": "City of Norfolk Real Estate Assessor property table"},
}


def _listed_as(exceptions, host, paths):
    """The description of the listed folder every path falls under, or None (unlisted host, no paths, a path outside
    the listed prefixes, or a path naming another host or climbing out with "..")."""
    prefixes = exceptions.get(host)
    if not prefixes or not paths:
        return None
    found = set()
    for target in paths:
        parts = urlsplit(target)
        if parts.netloc and parts.netloc.lower() != host:
            return None
        path = unquote(parts.path or "/")
        if ".." in path.split("/"):
            return None
        match = next((p for p in prefixes if path.startswith(p)), None)
        if match is None:
            return None
        found.add(prefixes[match])
    return "; ".join(sorted(found))


def obey_robots(client, host, paths, agent, pace, log=None, exceptions=None):
    """Read `host`'s robots.txt through the engine's client and apply it to `paths` before a source reads them.

    Readable file: every path must be allowed for `agent`, and its Crawl-delay (if any) is honoured; one over
    MAX_CRAWL_DELAY stops the source. Requests are spaced at least `pace` seconds apart either way.
    Unreadable file: stops the source (FetchError), except when the answer is a 4xx other than 429 (the host will not
    serve the file) and EVERY path is under a prefix listed for `host` in `exceptions` (default GOVERNMENT_DATA_HOSTS);
    then the source goes ahead at `pace`. Pass the paths the source will really request. A 429, a 5xx or no answer
    stops every source, listed or not."""
    from .http import FetchError     # imported here: this module stays usable without the HTTP client
    exceptions = GOVERNMENT_DATA_HOSTS if exceptions is None else exceptions
    try:
        text = client.get_bytes(f"https://{host}/robots.txt").decode("utf-8", "replace")
    except FetchError as e:
        code = re.search(r" returned (\d{3})", str(e))
        status = int(code.group(1)) if code else None
        listed = _listed_as(exceptions, host, paths)
        if listed is None or status is None or not 400 <= status < 500 or status == 429:
            raise
        if log:
            log(f"  robots.txt on {host}: HTTP {status}; public government data ({listed}), read at {pace:g}s a request")
        client.slow_host(host, pace)
        return None
    robots = RobotsFile(text)
    for path in paths:
        if not robots.allowed(agent, path):
            raise FetchError(f"robots.txt on {host} disallows {path}")
    delay = robots.crawl_delay(agent)
    if delay is not None and delay > MAX_CRAWL_DELAY:
        raise FetchError(f"robots.txt on {host} asks for {delay}s between requests")
    client.slow_host(host, max(pace, delay or 0))
    return robots
