"""A shared headful Chrome session for the listing scout's public-page and API reads.

One browser and one page are reused per publisher per run. Pages are read as before; in addition the session can
call the publisher's own JSON endpoint from inside the page (`json`), so the request carries Chrome's cookies and
network fingerprint, and can record the XHR/fetch traffic a page makes (`capture`) for building an adapter.
"""
import json
import os
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import urlsplit

from ..netguard import HostCheck, check_url
from .pages import Blocked, CHALLENGE_TITLES, Page

SKIPPED_RESOURCES = {"image", "media", "font"}
CAPTURE_TYPES = {"xhr", "fetch"}
MAX_JSON = 8_000_000
SECRET_HEADERS = {"cookie", "authorization", "proxy-authorization", "set-cookie", "x-api-key", "x-csrf-token"}


def request_filter(hosts):
    """Route handler: drop image/media/font loads, and any request that is not https to a public host (a hostile
    page's scripts must not reach the runner's local network or the cloud metadata address)."""
    def route(route):
        request = route.request
        if request.resource_type in SKIPPED_RESOURCES or not hosts.allowed(request.url):
            return route.abort()
        return route.continue_()
    return route


def redact(headers):
    """Request headers with credentials removed, for a capture that may be written to disk."""
    return {k: ("<redacted>" if k.lower() in SECRET_HEADERS else v) for k, v in (headers or {}).items()}


def redact_body(text):
    """A JSON request body with credential-looking keys removed; other bodies pass through unchanged."""
    if not text:
        return text
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict):
        for key in data:
            if key.lower() in SECRET_HEADERS or "token" in key.lower() or "password" in key.lower():
                data[key] = "<redacted>"
        return json.dumps(data)
    return text


def headless_default():
    """Headful when a display is available (Xvfb on Actions), headless otherwise. REALIST_LISTING_HEADLESS wins."""
    setting = os.environ.get("REALIST_LISTING_HEADLESS", "").strip().lower()
    if setting in ("1", "true", "yes", "on"):
        return True
    if setting in ("0", "false", "no", "off"):
        return False
    return not os.environ.get("DISPLAY")


class BrowserSession:
    """One live browser context. `load(url)` keeps the old Page API; `json`/`capture` use the same session."""

    def __init__(self, context):
        self.context = context
        self.page = None

    def __call__(self, url):
        return self.load(url)

    def _page(self):
        if self.page is None or self.page.is_closed():
            self.page = self.context.new_page()
        return self.page

    def _navigate(self, url):
        check_url(url)
        page = self._page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=20000)
        except Exception as exc:
            raise OSError(f"Browser read failed for {url}: {exc}") from exc
        if response is None:
            raise OSError("Missing browser navigation response")
        status = response.status
        if status in (403, 429):
            raise Blocked(f"HTTP {status} from {url}", status)
        if status >= 400:
            raise HTTPError(url, status, response.status_text, {}, None)
        if response.url != url:
            raise ValueError("Listing page redirected")
        body = response.body()
        if len(body) > 8_000_000:
            raise ValueError("Listing page exceeds size limit")
        html = body.decode("utf-8", "replace")
        if (status == 202 and not body) or CHALLENGE_TITLES.search(html[:20000]):
            raise Blocked(f"Bot-check page from {url}", status)
        return Page(html)

    def load(self, url):
        """The publisher page as a Page, as the old transport returned it."""
        return self._navigate(url)

    def wait(self, milliseconds):
        """Let a page's own challenge/scripts settle before calling its API."""
        self._page().wait_for_timeout(milliseconds)

    def _origin_page(self, url, page_url=None):
        """The current page when it is on `url`'s origin, else navigate to `page_url` (or the origin root)."""
        target = urlsplit(url)
        page = self._page()
        current = urlsplit(page.url) if page.url and page.url != "about:blank" else None
        if current and (current.scheme, current.netloc) == (target.scheme, target.netloc):
            return page
        self._navigate(page_url or f"{target.scheme}://{target.netloc}/")
        return page

    def json(self, url, page_url=None, method="GET", headers=None, body=None):
        """Call a JSON endpoint from inside the page, so cookies and Chrome's network stack apply.

        `page_url` is the publisher page that establishes the session (usually the search page). Returns the parsed
        JSON. A refusal or an HTML challenge raises Blocked; any other non-JSON response raises ValueError.
        """
        check_url(url)
        page = self._origin_page(url, page_url)
        script = """async ({url, method, headers, body}) => {
            const r = await fetch(url, {method, headers, body, credentials: "include"});
            const text = await r.text();
            return {status: r.status, url: r.url, text};
        }"""
        try:
            result = page.evaluate(script, {"url": url, "method": method, "headers": headers or {}, "body": body})
        except Exception as exc:
            # CORS or a header the page cannot set: fall back to the context's request client (cookies, not Chrome TLS).
            # Redirects are refused: the request client does not pass through the route's public-host check.
            try:
                response = self.context.request.fetch(url, method=method, headers=headers or {}, data=body,
                                                       max_redirects=0)
                if response.status in (301, 302, 303, 307, 308):
                    raise OSError("API redirect refused")
                result = {"status": response.status, "url": response.url, "text": response.text()}
            except Exception:
                raise OSError(f"Browser API call failed for {url}: {exc}") from exc
        status, text = result.get("status", 0), result.get("text") or ""
        if status in (401, 403, 429):
            raise Blocked(f"HTTP {status} from {url}", status)
        if status == 202 and not text:
            raise Blocked(f"Empty HTTP 202 (bot check) from {url}", status)
        if len(text) > MAX_JSON:
            raise ValueError("API response exceeds size limit")
        try:
            return json.loads(text)
        except ValueError:
            if CHALLENGE_TITLES.search(text[:20_000]):
                raise Blocked(f"Bot-check page from {url}", status) from None
            raise ValueError(f"Expected JSON from {url} (HTTP {status}, {text[:80]!r})") from None

    def capture(self, url, settle=3000, scrolls=3):
        """Open `url` and return the XHR/fetch requests it makes: method, url, headers, body, status, response body.

        A few scrolls trigger lazy-loaded result pages, which is where the search API usually appears. Credentials
        in request headers and bodies are redacted. Use the recorded request to add an adapter endpoint.
        """
        check_url(url)
        page = self._page()
        responses = []

        def on_response(response):
            try:
                if response.request.resource_type in CAPTURE_TYPES:
                    responses.append(response)
            except Exception:
                pass

        page.on("response", on_response)
        try:
            self._navigate(url)
            for _ in range(scrolls):
                page.mouse.wheel(0, 2400)
                page.wait_for_timeout(600)
            page.wait_for_timeout(settle)
            out = []
            for response in responses:
                request = response.request
                try:
                    post_data = request.post_data
                except Exception:
                    post_data = None   # compressed or binary bodies cannot be decoded as text
                entry = {"url": request.url, "method": request.method, "resourceType": request.resource_type,
                         "headers": redact(request.headers), "postData": redact_body(post_data),
                         "status": response.status, "contentType": response.headers.get("content-type")}
                try:
                    text = response.text()
                    if len(text) <= MAX_JSON:
                        entry["body"] = text
                except Exception:
                    entry["bodyError"] = "response body no longer available"
                out.append(entry)
            return out
        finally:
            page.remove_listener("response", on_response)


@contextmanager
def browser_loader(headless=None):
    from patchright.sync_api import sync_playwright

    if headless is None:
        headless = headless_default()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=headless, args=["--disable-dev-shm-usage"])
        try:
            # No custom user agent: a real Chrome identity is the point of the headful session.
            context = browser.new_context(accept_downloads=False, service_workers="block", no_viewport=True)
            # Search cards contain gallery addresses. Loading image pixels is a separate photo-analysis job.
            context.route("**/*", request_filter(HostCheck()))
            yield BrowserSession(context)
        finally:
            try:
                browser.close()
            except Exception:
                pass   # a crashed browser is already gone; the original error is the useful one
