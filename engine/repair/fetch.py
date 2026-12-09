"""Reader repair: one read of the broken reader's first search page and at most one listing page, saved for the fix.

The read goes through the harvest's own code path (live_listings.read_source for for-sale and sold, listing_watch.
watch_source for rentals) with the engine's own transport (plain fetch for HTTP_ONLY readers, the browser otherwise;
the rental watch's Session for its plain sources), the engine's robots.txt check and pacing, and its honest
User-Agent. A `Recorder` around the transport lets through, once each: the first search page, one JSON answer (a
reader that calls its site's API), and one other page of the same host (a listing page); every other request is
answered "not saved" without touching the network, so the reader stops where it would stop on a missing page.

Refused means stop: HTTP 403/429, a bot check, an empty 202, robots.txt disallowing or unreadable, or a Crawl-delay
over the limit. Nothing else is requested after a refusal, and the job only reports it.

An empty or near-empty page (MIN_PAGE_BYTES, MIN_TEXT_CHARS), or a search address that redirects or is gone with
nothing saved, is investigated, never skipped (engine/repair/investigate.py): facts about the answer, one request to
the front page, and one load in the harvest's browser transport for an empty plain read. Its verdict: a break (the
draft goes on, with the page that has content saved), refused (the site rests), or unclear ("needs a person").

Pages go to a folder under $RUNNER_TEMP (never the checkout) with manifest.json (the URLs, kept there only). Logs
carry counts only.
"""
import json
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

MIN_PAGE_BYTES = 1500       # a page smaller than this is treated as a refusal, not as a broken reader
MIN_TEXT_CHARS = 200        # nor is one whose visible text is shorter than this


class Refused(Exception):
    """The site declined (or gave an empty page): stop and report."""


class NotSaved(ValueError):
    code = 404


class EmptyPage(Exception):
    """The search page came back empty or near-empty: the reader stops here and the page is investigated."""


def visible_text_length(html):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    return len(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip())


class Recorder:
    """Wraps a loader: lets through one search page, one JSON answer and one listing page, and saves them."""

    def __init__(self, inner, out_dir, first_url, has_json):
        self.inner, self.out = inner, Path(out_dir)
        self.host = urlsplit(first_url).netloc
        self.first_url = first_url
        self.entries, self.pages, self.payloads = [], {}, {}
        self.used = {"search": 0, "listing": 0, "json": 0}
        self.empty = None       # (url, html) of an empty or near-empty page, for the investigation
        if has_json:
            self.json = self._json

    def __getattr__(self, name):
        """The browser session's live page and its wait(), looked up when asked (the page changes as it reads)."""
        if name in ("page", "wait"):
            return getattr(self.inner, name)
        raise AttributeError(name)

    def _save(self, url, kind, content, method="GET"):
        n = len(self.entries) + 1
        name = f"{n:02d}-{kind}.{'json' if kind == 'json' else 'html'}"
        (self.out / name).write_text(content)
        self.entries.append({"url": url, "kind": "json" if kind == "json" else "page", "role": kind, "file": name,
                             "method": method})

    def __call__(self, url):
        if url in self.pages:
            return self._page(self.pages[url])
        if urlsplit(url).netloc != self.host:
            raise NotSaved("another host")
        role = "search" if not self.used["search"] else "listing"
        if self.used[role]:
            raise NotSaved("page budget used")
        self.used[role] += 1
        page = self.inner(url)
        html = getattr(page, "html", "") or ""
        if len(html) < MIN_PAGE_BYTES or visible_text_length(html) < MIN_TEXT_CHARS:
            if role != "search":   # an empty listing page after a good search page: stop and report, as a refusal
                raise Refused("an empty or near-empty listing page")
            self.empty = (url, html)
            raise EmptyPage("an empty or near-empty page")
        self.pages[url] = html
        self._save(url, role, html)
        return page

    @staticmethod
    def _page(html):
        from ..listing_sources.pages import Page
        return Page(html)

    def _json(self, url, page_url=None, method="GET", headers=None, body=None):
        key = (url, (method or "GET").upper())
        if key in self.payloads:
            return json.loads(self.payloads[key])
        if self.used["json"]:
            raise NotSaved("answer budget used")
        self.used["json"] += 1
        payload = self.inner.json(url, page_url=page_url, method=method, headers=headers, body=body)
        if payload in (None, "", {}, []):
            raise Refused("an empty answer")
        self.payloads[key] = json.dumps(payload)
        self._save(url, "json", self.payloads[key], (method or "GET").upper())
        return payload

    def counts(self):
        return {role: n for role, n in self.used.items() if n}


def is_refusal_exc(exc):
    """A refusal by the run log's one definition (engine/runlog.py classify), or our own Refused."""
    from .. import runlog
    return isinstance(exc, Refused) or runlog.is_refusal(exc)


def first_url(selection):
    from .. import listing_watch, live_listings
    site, city, kind = selection["site"], selection["city"], selection["kind"]
    if kind == "rent":
        return listing_watch.source_module(site).watch_url(city, "rent", 1)
    return live_listings.source_search_url(live_listings.PROVIDERS[site], city, 1, kind)


def needs_browser(selection):
    from .. import listing_watch, live_listings
    site, kind = selection["site"], selection["kind"]
    if kind == "rent":
        return site in listing_watch.BROWSER_SOURCES
    return not getattr(live_listings.PROVIDERS[site], "HTTP_ONLY", False)


def fetch(selection, out_dir, now=None, robots=None, transport=None, pause=time.sleep, log=print, name=None,
          probe=None, browser=None):
    """Read and save. Returns {"outcome": "saved"|"refused"|"unclear"|"error", "why", "counts"} (fixed words and
    counts), with "investigation" (verdict, kind, reason, why, facts) when an empty or moved page was investigated.
    `name`: the site's public name for the run-log line (a rental site's code); default its key. `probe` and
    `browser`: the investigation's plain request and browser context (tests pass fakes; default the engine's)."""
    from .. import listing_watch, live_listings
    from ..listing_sources.pages import Session, fetch as plain_fetch
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    site, city, kind = selection["site"], selection["city"], selection["kind"]
    url = first_url(selection)
    if robots is None:
        from ..photo_hold import Robots
        robots = Robots()
    # robots.txt first: disallowed, unreadable, or a Crawl-delay over the limit all mean the site is not read
    try:
        live_listings.gap(robots, url, 0)
        if not robots.allowed(url):
            unreadable = urlsplit(url).netloc in getattr(robots, "unreadable", set())
            return {"outcome": "refused", "why": "robots.txt unreadable" if unreadable else "robots.txt disallows"}
    except Exception as exc:
        if is_refusal_exc(exc):
            return {"outcome": "refused", "why": "robots.txt Crawl-delay too long"}
        return {"outcome": "error", "why": f"robots.txt check failed ({type(exc).__name__})"}

    def run(load):
        recorder = Recorder(load, out_dir, url, hasattr(load, "json"))
        try:
            if kind == "rent":
                with tempfile.TemporaryDirectory() as tmp:
                    watch = listing_watch.Watch(tmp, warn=lambda text: None)
                    read = listing_watch.watch_source(watch, site, city, "rent", load=recorder, pause=pause,
                                                      robots=robots, scope="incremental", log=lambda text: None,
                                                      max_pages=1)
                if read and read.get("refusal"):
                    raise Refused(f"refused ({read.get('refusal')})")
                result = {"error": None}
            else:
                source = live_listings.PROVIDERS[site]
                result = live_listings.read_source(source, city, now, recorder, pause, kind, robots)
        except Exception as exc:   # a parse fault is what the repair is for; a refusal stops it
            result = {"error": exc}
        error = result.get("error")
        # an empty page is investigated, whatever the reader made of it (a reader may call it a refusal); a refusal
        # with its own status (403/429, an empty 202) met after it still stops everything
        if recorder.empty is not None and getattr(error, "code", None) not in (202, 403, 429):
            return {"outcome": "empty", "why": "an empty or near-empty page", "counts": recorder.counts()}, recorder
        if isinstance(error, Exception) and is_refusal_exc(error):
            return {"outcome": "refused", "why": refusal_words(error), "counts": recorder.counts(),
                    "error": error}, recorder
        if not recorder.entries:
            from .. import runlog
            found = runlog.classify(error) if isinstance(error, Exception) else None
            if found in (("navigation", "redirect"), ("navigation", "gone")):
                return {"outcome": "moved", "why": runlog.words(found[1]), "counts": recorder.counts(),
                        "error": error}, recorder
            return {"outcome": "error", "why": "no page could be read", "counts": {}}, recorder
        return {"outcome": "saved", "why": "", "counts": recorder.counts()}, recorder

    read_by = "plain"
    if needs_browser(selection) and (transport or live_listings.transport_name()) == "patchright":
        from ..listing_sources.browser import browser_loader
        read_by = "browser"
        with browser_loader() as session:
            outcome, recorder = run(session)
    elif kind == "rent":
        outcome, recorder = run(Session(referer=url))
    else:
        outcome, recorder = run(plain_fetch)
    from .. import runlog
    if outcome["outcome"] in ("empty", "moved"):
        outcome = _investigate(outcome, recorder, selection, url, robots, pause, read_by, transport, probe, browser,
                               log, name or site)
    if recorder.entries:
        manifest = {"site": site, "city": city, "kind": kind, "mode": "rent" if kind == "rent" else kind,
                    "transport": "browser" if hasattr(recorder, "json") or outcome.get("transport") == "browser"
                    else "plain", "savedAt": now.isoformat(), "entries": recorder.entries}
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    error = outcome.pop("error", None)
    outcome.pop("transport", None)
    found = runlog.classify(error) if error is not None else None
    if outcome["outcome"] == "saved":
        word, (kind, reason) = "OK", (None, None)
    elif outcome["outcome"] == "refused":
        word, (kind, reason) = "REFUSED", found if found and found[0] == "refused" else (
            (outcome["investigation"]["kind"], outcome["investigation"]["reason"]) if outcome.get("investigation")
            else ("refused", "captcha"))
    elif outcome["outcome"] == "unclear":
        word, (kind, reason) = "SKIPPED", ("parse", "empty_page")
    else:
        word, (kind, reason) = "FAILED", found or ("server", "no_answer")
    log(runlog.text("repair", word, kind, reason, city, name or site, "fetch", **(outcome.get("counts") or {})))
    return outcome


def _investigate(outcome, recorder, selection, url, robots, pause, read_by, transport, probe, browser, log, name):
    """The empty or moved page's investigation (engine/repair/investigate.py), its run-log line, and the page worth
    saving for a break. Returns the fetch outcome."""
    from .. import listing_watch, live_listings, runlog
    from . import investigate as inv
    site, city, kind = selection["site"], selection["city"], selection["kind"]
    source = live_listings.PROVIDERS.get(site) if kind != "rent" else listing_watch.source_module(site)
    every = live_listings.interval(source) if source is not None else 1
    if browser is None and (transport or live_listings.transport_name()) == "patchright":
        from ..listing_sources.browser import browser_loader as browser   # the harvest's own transport, as it is
    if outcome["outcome"] == "empty":
        first = ("empty", recorder.empty[1], read_by)
    else:
        first = ("moved", outcome.get("error"))
    try:
        found = inv.investigate(url, first, robots=robots, pause=pause,
                                gap=lambda target: live_listings.gap(robots, target, every),
                                load_plain=probe or inv.probe, browser=browser, log=log)
    except Exception as exc:   # our own fault: no verdict, nothing drafted, a person looks
        found = {"facts": {"requests": 0}, "verdict": "unclear", "kind": "parse", "reason": "empty_page",
                 "why": f"the investigation failed ({type(exc).__name__})", "keep": None}
    word = {"break": "FAILED", "refused": "REFUSED", "unclear": "SKIPPED"}[found["verdict"]]
    log(runlog.text("repair", word, found["kind"], found["reason"], city, name, "investigate",
                    requests=found["facts"].get("requests", 0)))
    info = {k: found[k] for k in ("verdict", "kind", "reason", "why", "facts")}
    counts = outcome.get("counts") or {}
    if found["verdict"] == "refused":
        return {"outcome": "refused", "why": runlog.words(found["reason"]) + f" ({found['why']})", "counts": counts,
                "investigation": info}
    if found["verdict"] == "break" and found.get("keep"):
        role, page_url, html, how = found["keep"]
        recorder._save(page_url, role, html)
        return {"outcome": "saved", "why": "", "counts": {**counts, "investigated": 1}, "investigation": info,
                "transport": how}
    if found["verdict"] == "break":   # a break with nothing to draft from (the address is gone): a person looks
        info["why"] += "; no page with content to draft a fix from"
    return {"outcome": "unclear", "why": found["why"], "counts": counts, "investigation": info}


def refusal_words(exc):
    code = getattr(exc, "code", None)
    if code in (403, 429, 202):
        return f"HTTP {code}"
    text = str(exc).lower()
    if "robots" in text:
        return "robots.txt"
    if "crawl" in text or "between requests" in text:
        return "Crawl-delay too long"
    if "empty" in text:
        return "an empty or near-empty page"
    return "a bot check"
