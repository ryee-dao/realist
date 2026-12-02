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
