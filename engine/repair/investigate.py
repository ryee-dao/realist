"""Reader repair: a short, polite look at an empty page before anything is decided (never skipped, never worked around).

When the reader's first search page comes back empty or near-empty (fetch.Recorder: under MIN_PAGE_BYTES, or under
MIN_TEXT_CHARS of visible text), or the search address redirects or is gone (404/410) and nothing was saved, the job
does not stop at "refused" any more. It records facts and asks at most two more questions, through the engine's own
fetch (urllib through engine/netguard.py, the honest User-Agent), robots.txt check and pacing:

  1. facts about the answer it already has (no new request for an empty page): size, visible text, inline data,
     bot-check markers, a script-only shell (no content, only script bundles or a framework root element). For a
     moved or gone page: ONE request to the search address (redirects followed and re-checked as the engine does),
     whose destination is classified (same host, other host, a login or challenge path), never logged.
  2. ONE request to the site's front page, when robots.txt allows it: does the site answer us normally at all?
  3. ONE load of the search page in the browser transport the harvest already uses in the cloud
     (engine/listing_sources/browser.py, patchright), only when the plain read was empty and was not already the
     browser, and only when that transport is the engine's (REALIST_LISTING_TRANSPORT=patchright). Nothing beyond
     what the harvest does: no header or identity change, no retry around a refusal, no captcha handling.

So an investigation makes at most 2 requests besides the reader's own first read (front page + browser for an empty
page; search probe + front page for a moved one), plus robots.txt (cached per host). Any refusal on the way stops it.

The verdict (`verdict`, plain code):
  break     the search address is gone or redirects within the site while the front page is fine
            (navigation/gone, navigation/redirect); or the browser gets content the plain fetch does not
            (navigation/script_only); or content is present but not where the reader looks (parse/missing_payload).
            The repair draft goes on, with the page that has content saved for it.
  refused   a bot-check marker, an empty 202, a 401/403/429, a redirect to a login or challenge path, or the front page
            empty or refused too (refused/soft_block): the site rests under the normal rules, with the evidence codes.
  unclear   anything else (parse/empty_page): "needs a person", the facts in the step summary; it counts as an attempt
            for the 24 h limit and never drafts a patch.
Every verdict is one run-log line (component "repair", stage "investigate") with its reason code. Facts are counts and
fixed words only: never a URL, a path, page text or an exception's message.
"""
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit

MIN_PAGE_BYTES = 1500       # the same thresholds as fetch.py: under these a page is "empty"
MIN_TEXT_CHARS = 200
DATA_MIN_BYTES = 2000       # inline data (JSON in a script) at least this large: the page has content
MAX_BODY = 8_000_000

# A login or challenge destination: a redirect there is the site declining, not a moved page.
CHALLENGE_PATH = re.compile(r"(?:^|[/_.?&=-])(?:log-?in|sign-?in|signon|auth|account/verify|captcha|challenge|"
                            r"cdn-cgi|_incapsula_|incap_ses|blocked|denied|access-denied|verify|validate|distil|"
                            r"px-captcha|perimeterx|datadome|sorry|robot|bot-?check)(?:$|[/_.?&=-])", re.I)
# Bot-check and challenge words inside a near-empty page (a full page may mention a captcha in a form: not checked).
BOT_MARKERS = re.compile(r"captcha|cf-chl|challenge-platform|cf_chl_opt|_incapsula_resource|datadome|perimeterx|"
                         r"px-captcha|verify you are (?:a )?human|are you a robot|access denied|pardon our interruption|"
                         r"just a moment|request unsuccessful|attention required|enable javascript and cookies", re.I)
ROOT_ELEMENT = re.compile(r"<(?:div|main|body)[^>]+id=[\"'](?:root|app|__next|__nuxt|___gatsby|svelte|main-app)[\"']|"
                          r"\bng-version=|\bng-app\b|<app-root\b|data-reactroot|data-server-rendered", re.I)
SCRIPT_SRC = re.compile(r"<script\b[^>]*\bsrc=", re.I)
INLINE_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.I | re.S)
DATA_SCRIPT = re.compile(r"__[A-Z][A-Z0-9_]*__\s*=|self\.__next_f\.push|window\.[A-Za-z_$][\w$]*\s*=\s*[\[{]", re.S)


def visible_text_length(html):
    text = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    return len(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip())


def inline_data_bytes(html):
    """Bytes of inline data the page carries in scripts: JSON blocks and window.__STATE__-style assignments."""
    total = 0
    for attrs, body in INLINE_SCRIPT.findall(html):
        if re.search(r"\bsrc=", attrs, re.I):
            continue
        if re.search(r"application/(?:ld\+)?json", attrs, re.I) or DATA_SCRIPT.search(body):
            total += len(body.strip())
    return total


def host_of(url):
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def redirect_class(asked, final):
    """'none', 'same_host', 'other_host' or 'challenge' (a login or challenge path): never the URL itself."""
    if not final or final == asked:
        return "none"
    parts = urlsplit(final)
    if CHALLENGE_PATH.search(f"{parts.path}?{parts.query}"):
        return "challenge"
    return "same_host" if host_of(final) == host_of(asked) else "other_host"


def page_facts(html, status=None, redirect="none", source="reader"):
    """Facts about one answer: counts and fixed words only."""
    html = html or ""
    size = len(html.encode("utf-8", "replace"))
    text = visible_text_length(html)
    data = inline_data_bytes(html)
    empty = size < MIN_PAGE_BYTES or text < MIN_TEXT_CHARS
    from ..listing_sources.pages import CHALLENGE_TITLES
    marker = bool(CHALLENGE_TITLES.search(html[:20_000]) or (empty and BOT_MARKERS.search(html[:200_000])))
    shell = empty and data < DATA_MIN_BYTES and bool(SCRIPT_SRC.search(html) or ROOT_ELEMENT.search(html))
    return {"source": source, "status": status, "bytes": size, "text": text, "dataBytes": data,
            "redirect": redirect, "botCheck": marker, "scriptOnly": shell, "empty": empty}


def probe(url, open_url=None):
    """ONE plain request with the engine's own fetch: urllib through netguard (https, public hosts, every redirect
    re-checked), the honest User-Agent, the harvest's 12 s timeout and size cap. Returns (facts, html, final URL);
    a refusal is a fact here, never an exception, and nothing is retried."""
    from urllib.request import Request
    from ..listing_sources.pages import USER_AGENT
    if open_url is None:
        from ..netguard import urlopen_public as open_url
    try:
        response = open_url(Request(url, headers={"User-Agent": USER_AGENT}), timeout=12)
    except HTTPError as exc:
        return {"source": "probe", "status": exc.code, "bytes": 0, "text": 0, "dataBytes": 0, "redirect": "none",
                "botCheck": False, "scriptOnly": False, "empty": True}, "", None
    except (OSError, ValueError) as exc:
        from .. import runlog
        kind, reason = runlog.classify(exc)
        return {"source": "probe", "status": None, "error": f"{kind}/{reason}", "bytes": 0, "text": 0,
                "dataBytes": 0, "redirect": "none", "botCheck": False, "scriptOnly": False, "empty": True}, "", None
    with response:
        final = getattr(response, "url", None) or url
        status = getattr(response, "status", None)
        body = response.read(MAX_BODY + 1)[:MAX_BODY]
    html = body.decode("utf-8", "replace")
    return page_facts(html, status, redirect_class(url, final), "probe"), html, final


def front_state(facts):
    """'ok', 'empty', 'refused', 'error' or 'not_asked' for the front page."""
    if facts is None or facts.get("asked") is False:
        return "not_asked"
    status = facts.get("status")
    if facts.get("botCheck") or status in (401, 403, 429) or facts.get("redirect") == "challenge" or (
            status == 202 and not facts.get("bytes")):
        return "refused"
    if facts.get("error") or (isinstance(status, int) and status >= 400):
        return "error"
    if facts.get("redirect") == "other_host":
        return "error"
    if facts.get("empty") and not facts.get("scriptOnly") and facts.get("dataBytes", 0) < DATA_MIN_BYTES:
        return "empty"
    return "ok"


def _refusal(facts):
    if not facts:
        return False
    status = facts.get("status")
    return bool(facts.get("botCheck") or facts.get("redirect") == "challenge" or status in (401, 403, 429)
                or (status == 202 and not facts.get("bytes")))


def verdict(facts):
    """(verdict, kind, reason, why) from an investigation's facts: 'break', 'refused' or 'unclear'."""
    search, front, browser = facts.get("search") or {}, facts.get("front"), facts.get("browser") or {}
    fstate = front_state(front)
    if _refusal(search):
        return "refused", "refused", "soft_block", "the search page is a bot check, a challenge or a refusal"
    if browser.get("state") == "refused":
        return "refused", "refused", "soft_block", "the browser was refused too"
    if fstate == "refused":
        return "refused", "refused", "soft_block", "the front page refuses us too"
    if fstate == "empty":
        return "refused", "refused", "soft_block", "the front page is empty too"
    if search.get("dataBytes", 0) >= DATA_MIN_BYTES and not search.get("status") in (404, 410):
        return "break", "parse", "missing_payload", "the page has content, but not where the reader looks"
    if browser.get("state") == "content" and (search.get("empty") or search.get("scriptOnly")):
        return "break", "navigation", "script_only", "the browser gets content the plain fetch does not"
    if fstate == "ok" and search.get("status") in (404, 410) and search.get("redirect") in ("none", "same_host"):
        return "break", "navigation", "gone", "the search address is gone; the front page is fine"
    if fstate == "ok" and search.get("redirect") == "same_host" and not search.get("empty"):
        return "break", "navigation", "redirect", "the search address moved within the site; the front page is fine"
    return "unclear", "parse", "empty_page", "the facts do not say why the page is empty"


def summary_words(facts):
    """One line of fixed words and counts for the step summary (never a URL or page text)."""
    def one(name, f):
        if not f:
            return f"{name}: -"
        if f.get("asked") is False:
            return f"{name}: not asked ({f.get('why') or 'robots.txt'})"
        if name == "browser" and f.get("state") in ("not_tried", None):
            return f"{name}: not tried ({f.get('why') or '-'})"
        parts = [f"status {f.get('status') if f.get('status') is not None else '2xx' if f.get('source') == 'reader' else '-'}",
                 f"{f.get('bytes', 0)} bytes", f"{f.get('text', 0)} text chars", f"{f.get('dataBytes', 0)} data bytes",
                 f"redirect {f.get('redirect', 'none')}"]
        if f.get("botCheck"):
            parts.append("bot-check marker")
        if f.get("scriptOnly"):
            parts.append("script-only shell")
        if f.get("error"):
            parts.append(f"error {f['error']}")
        if f.get("state"):
            parts.append(f"state {f['state']}")
        return f"{name}: " + ", ".join(parts)
    return "; ".join([one("search", facts.get("search")), one("front page", facts.get("front")),
                      one("browser", facts.get("browser")), f"{facts.get('requests', 0)} extra requests"])


def investigate(url, first, *, robots, pause, gap, load_plain=probe, browser=None, log=print):
    """Run the investigation. `first`: ("empty", html, transport) for an empty page the reader's read got, or
    ("moved", error) for a redirect or a 404/410 with nothing saved. `robots`: the engine's Robots; `pause(seconds)`
    and `gap(url)` (seconds before a request: the reader's own interval or the host's Crawl-delay; raises when too
    long) are the engine's pacing; `browser`: a context manager giving the browser loader, or None when the engine
    does not use the browser here. Returns {"facts", "verdict", "kind", "reason", "why", "keep"}: `keep` is
    (role, url, html, transport) of a page worth saving for the draft, or None."""
    facts, keep = {"requests": 0}, None

    def ask(target):
        pause(gap(target))
        facts["requests"] += 1
        return load_plain(target)

    if first[0] == "empty":
        _, html, transport = first
        facts["search"] = page_facts(html, None, "none", "reader")
        if facts["search"]["dataBytes"] >= DATA_MIN_BYTES:
            keep = ("search", url, html, transport)
    else:   # moved or gone: one look at where the search address leads now
        try:
            f, html, final = ask(url)
        except Exception as exc:   # pacing said no (Crawl-delay too long) or our own fault: stop here
            return _done(facts, ("refused", "refused", "crawl_delay", "robots.txt asks for too long a delay")
                         if "crawl" in type(exc).__name__.lower() else
                         ("unclear", "parse", "empty_page", f"the search probe failed ({type(exc).__name__})"), None)
        facts["search"] = f
        if html and f.get("redirect") in ("none", "same_host") and (
                not f.get("empty") or f.get("dataBytes", 0) >= DATA_MIN_BYTES):
            keep = ("search", final, html, "plain")   # saved under the address it now has
    if _refusal(facts["search"]):
        return _done(facts, verdict(facts), None)

    # 2. the front page, when robots.txt allows it
    parts = urlsplit(url)
    front = f"{parts.scheme}://{parts.netloc}/"
    try:
        allowed = robots.allowed(front)
    except Exception:
        allowed = False
    if not allowed:
        facts["front"] = {"asked": False, "why": "robots.txt"}
    else:
        try:
            facts["front"], _, _ = ask(front)
        except Exception as exc:
            facts["front"] = {"asked": False, "why": "pacing" if "crawl" in type(exc).__name__.lower() else "error"}
    if front_state(facts["front"]) in ("refused", "empty"):
        return _done(facts, verdict(facts), None)

    # 3. the browser, for an empty plain read, when the engine uses it here
    if first[0] == "empty" and facts["search"].get("dataBytes", 0) < DATA_MIN_BYTES:
        if first[2] == "browser":
            facts["browser"] = {"state": "not_tried", "why": "the read was already the browser"}
        elif browser is None:
            facts["browser"] = {"state": "not_tried", "why": "the engine does not use the browser here"}
        else:
            try:
                pause(gap(url))
                facts["requests"] += 1
                with browser() as session:
                    page = session(url)
                html = getattr(page, "html", "") or ""
                b = page_facts(html, None, "none", "browser")
                # a bot-check page the browser loader let through is a refusal, never "content" to draft from
                b["state"] = ("refused" if b["botCheck"] else
                              "content" if not b["empty"] or b["dataBytes"] >= DATA_MIN_BYTES else "empty")
                facts["browser"] = b
                if b["state"] == "content":
                    keep = ("search", url, html, "browser")
            except Exception as exc:
                from .. import runlog
                kind, reason = runlog.classify(exc)
                facts["browser"] = {"state": "refused" if kind == "refused" else "failed",
                                    "error": f"{kind}/{reason}"}
    result = verdict(facts)
    return _done(facts, result, keep if result[0] == "break" else None)


def _done(facts, result, keep):
    v, kind, reason, why = result
    return {"facts": facts, "verdict": v, "kind": kind, "reason": reason, "why": why, "keep": keep}
