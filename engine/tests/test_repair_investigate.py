"""The reader repair's investigation of an empty or moved page (engine/repair/investigate.py, fetch.py): the facts, the
verdict for each kind of answer, the request budget, and the fetch step's outcome. Every page here is hand-made; no
test makes a request."""
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from engine.repair import fetch as fetching
from engine.repair import investigate as inv
from engine.repair import job

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
SEARCH = "https://homes.example/for-sale/philadelphia"

SHELL = ('<!doctype html><html><head><title>Homes</title><script src="/static/js/main.4f2a.js" defer></script>'
         '</head><body><noscript>You need to enable JavaScript to run this app.</noscript><div id="root"></div>'
         '</body></html>')
BLANK = "<html><head></head><body></body></html>"
CHALLENGE = "<html><head><title>Just a moment...</title></head><body><p>Checking your browser.</p></body></html>"
MARKER = '<html><body><div id="px-captcha"></div><script src="/px/captcha.js"></script></body></html>'
DATA = ('<html><body><div id="__next"></div><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps({"props": {"homes": [{"id": i, "price": 300000 + i, "street": f"{i} Sample Q St"}
                                          for i in range(60)]}}) + "</script></body></html>")
CONTENT = ("<html><body><h1>Homes for sale</h1>" + "".join(
    f"<article><h3>{i} Sample Q St, Philadelphia, PA 19106</h3><p>Two bedrooms, one bath, a small invented yard and "
    f"an invented porch.</p></article>" for i in range(20)) + "</body></html>")
FRONT = ("<html><body><h1>Sample Homes</h1><p>" + "Invented words about an invented brokerage. " * 60
         + '</p><a href="/for-sale/philadelphia">Buy</a></body></html>')


def facts(html, status=None, redirect="none", source="probe"):
    return inv.page_facts(html, status, redirect, source)


class FakeRobots:
    def __init__(self, allowed=True, delay=None):
        self._allowed, self._delay, self.asked = allowed, delay, []

    def allowed(self, url):
        self.asked.append(url)
        return self._allowed(url) if callable(self._allowed) else self._allowed

    def crawl_delay(self, url):
        return self._delay


class Probe:
    """A fake plain request: url -> (status or html, final url)."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, url):
        self.calls.append(url)
        status, html, final = self.answers[url]
        if isinstance(status, int) and status >= 400:
            return ({"source": "probe", "status": status, "bytes": 0, "text": 0, "dataBytes": 0, "redirect": "none",
                     "botCheck": False, "scriptOnly": False, "empty": True}, "", None)
        return inv.page_facts(html, status, inv.redirect_class(url, final), "probe"), html, final


def browser_giving(html=None, error=None, calls=None):
    @contextmanager
    def ctx():
        class Session:
            def __call__(self, url):
                if calls is not None:
                    calls.append(url)
                if error is not None:
                    raise error
                return mock.Mock(html=html)
        yield Session()
    return ctx


def run(first, answers=None, robots=None, browser=None):
    probe = Probe(answers or {})
    pauses = []
    out = inv.investigate(SEARCH, first, robots=robots or FakeRobots(), pause=pauses.append,
                          gap=lambda url: 1.5, load_plain=probe, browser=browser)
    return out, probe, pauses


FRONT_OK = {"https://homes.example/": (200, FRONT, "https://homes.example/")}


class FactsTest(unittest.TestCase):
    def test_page_facts(self):
        shell = facts(SHELL)
        self.assertTrue(shell["empty"] and shell["scriptOnly"] and not shell["botCheck"])
        self.assertFalse(facts(BLANK)["scriptOnly"])
        self.assertTrue(facts(CHALLENGE)["botCheck"])
        self.assertTrue(facts(MARKER)["botCheck"])
        data = facts(DATA)
        self.assertTrue(data["empty"] and data["dataBytes"] >= inv.DATA_MIN_BYTES and not data["scriptOnly"])
        self.assertFalse(facts(CONTENT)["empty"])
        # a full page that mentions a captcha in a form is not a bot check
        self.assertFalse(facts(FRONT + '<form><div class="g-recaptcha"></div></form>')["botCheck"])

    def test_redirect_class_never_holds_the_address(self):
        rc = inv.redirect_class
        self.assertEqual(rc(SEARCH, SEARCH), "none")
        self.assertEqual(rc(SEARCH, "https://www.homes.example/buy/philadelphia"), "same_host")
        self.assertEqual(rc(SEARCH, "https://other.example/x"), "other_host")
        for final in ("https://homes.example/login?next=/for-sale", "https://homes.example/cdn-cgi/challenge-platform/x",
                      "https://homes.example/blocked", "https://homes.example/sorry/index"):
            self.assertEqual(rc(SEARCH, final), "challenge", final)

    def test_summary_words_hold_no_address_or_text(self):
        out, _, _ = run(("empty", SHELL, "plain"), FRONT_OK, browser=browser_giving(CONTENT))
        words = inv.summary_words(out["facts"])
        for bad in ("homes.example", "Sample Q St", "invented"):
            self.assertNotIn(bad, words)
        self.assertIn("script-only shell", words)


class VerdictTest(unittest.TestCase):
    """One hand-made case per rule."""

    def test_break_the_page_now_needs_the_browser(self):
        calls = []
        out, probe, pauses = run(("empty", SHELL, "plain"), FRONT_OK, browser=browser_giving(CONTENT, calls=calls))
        self.assertEqual((out["verdict"], out["kind"], out["reason"]), ("break", "navigation", "script_only"))
        self.assertEqual(out["keep"][0::3], ("search", "browser"))
        self.assertEqual(out["facts"]["requests"], 2)          # the front page and one browser load
        self.assertEqual((probe.calls, calls, pauses), (["https://homes.example/"], [SEARCH], [1.5, 1.5]))

    def test_break_content_present_but_the_payload_moved(self):
        out, _, _ = run(("empty", DATA, "plain"), FRONT_OK, browser=browser_giving(CONTENT))
        self.assertEqual((out["verdict"], out["reason"]), ("break", "missing_payload"))
        self.assertEqual(out["keep"][2], DATA)                  # the reader's own page, saved for the draft
        self.assertNotIn("browser", out["facts"])               # no browser load needed

    def test_break_the_address_moved_within_the_site(self):
        answers = {SEARCH: (200, CONTENT, "https://homes.example/buy/philadelphia"), **FRONT_OK}
        out, probe, _ = run(("moved", ValueError("Listing page redirected")), answers)
        self.assertEqual((out["verdict"], out["reason"]), ("break", "redirect"))
        self.assertEqual(out["keep"][1], "https://homes.example/buy/philadelphia")   # saved under its new address
        self.assertEqual(out["facts"]["requests"], 2)

    def test_break_the_address_is_gone(self):
        out, _, _ = run(("moved", ValueError("x")), {SEARCH: (404, "", None), **FRONT_OK})
        self.assertEqual((out["verdict"], out["reason"], out["keep"]), ("break", "gone", None))

    def test_refused_a_bot_check_on_the_page_asks_nothing_more(self):
        for page in (CHALLENGE, MARKER):
            out, probe, _ = run(("empty", page, "plain"), FRONT_OK, browser=browser_giving(CONTENT))
            self.assertEqual((out["verdict"], out["kind"], out["reason"]), ("refused", "refused", "soft_block"))
            self.assertEqual((probe.calls, out["facts"]["requests"]), ([], 0))

    def test_refused_a_challenge_redirect(self):
        answers = {SEARCH: (200, BLANK, "https://homes.example/login?next=/for-sale")}
        out, probe, _ = run(("moved", ValueError("redirected")), answers)
        self.assertEqual((out["verdict"], out["reason"]), ("refused", "soft_block"))
        self.assertEqual(probe.calls, [SEARCH])                 # the front page is never asked after it

    def test_refused_the_front_page_is_empty_or_refused_too(self):
        for front in ((200, BLANK, "https://homes.example/"), (200, CHALLENGE, "https://homes.example/"),
                      (403, "", None), (429, "", None)):
            calls = []
            out, _, _ = run(("empty", SHELL, "plain"), {"https://homes.example/": front},
                            browser=browser_giving(CONTENT, calls=calls))
            self.assertEqual(out["verdict"], "refused", front)
            self.assertEqual(calls, [])                         # no browser load after a refusal

    def test_refused_the_browser_is_refused(self):
        from engine.listing_sources.pages import Blocked
        out, _, _ = run(("empty", SHELL, "plain"), FRONT_OK, browser=browser_giving(error=Blocked("Bot-check", 200)))
        self.assertEqual((out["verdict"], out["facts"]["browser"]["state"]), ("refused", "refused"))

    def test_refused_a_full_size_bot_check_the_browser_let_through(self):
        # a long challenge page is not "content": never a break, never a page saved to draft from
        page = ("<html><head><title>Just a moment...</title></head><body>"
                + "<p>Checking that the visitor is a person before going on. Please wait.</p>" * 40 + "</body></html>")
        out, _, _ = run(("empty", SHELL, "plain"), FRONT_OK, browser=browser_giving(page))
        self.assertEqual((out["verdict"], out["facts"]["browser"]["state"], out["keep"]), ("refused", "refused", None))

    def test_unclear_needs_a_person(self):
        cases = [(("empty", BLANK, "plain"), FRONT_OK, None),                 # no browser here
                 (("empty", SHELL, "browser"), FRONT_OK, browser_giving(CONTENT)),   # already the browser
                 (("empty", SHELL, "plain"), FRONT_OK, browser_giving(BLANK)),       # the browser is empty too
                 (("moved", ValueError("x")), {SEARCH: (200, CONTENT, "https://other.example/x"), **FRONT_OK}, None)]
        for first, answers, browser in cases:
            out, _, _ = run(first, answers, browser=browser)
            self.assertEqual((out["verdict"], out["kind"], out["reason"], out["keep"]),
                             ("unclear", "parse", "empty_page", None), first[0])

    def test_robots_decides_the_front_page(self):
        robots = FakeRobots(allowed=lambda url: url != "https://homes.example/")
        out, probe, _ = run(("empty", BLANK, "plain"), FRONT_OK, robots=robots)
        self.assertEqual((probe.calls, out["facts"]["front"]), ([], {"asked": False, "why": "robots.txt"}))
        self.assertEqual(out["verdict"], "unclear")

    def test_a_long_crawl_delay_stops_before_the_request(self):
        from engine.live_listings import CrawlDelayTooLong

        def gap(url):
            raise CrawlDelayTooLong("robots.txt asks for 600 s between requests")
        probe = Probe(FRONT_OK)
        out = inv.investigate(SEARCH, ("empty", BLANK, "plain"), robots=FakeRobots(), pause=lambda s: None, gap=gap,
                              load_plain=probe, browser=None)
        self.assertEqual((probe.calls, out["facts"]["front"]["asked"]), ([], False))


class ProbeTest(unittest.TestCase):
    def test_probe_uses_the_honest_agent_and_never_raises(self):
        from urllib.error import HTTPError
        from engine.listing_sources.pages import USER_AGENT
        seen = []

        class Response:
            url, status = "https://homes.example/buy", 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return CONTENT.encode()

        def opener(request, timeout):
            seen.append((request.get_header("User-agent"), timeout))
            return Response()
        f, html, final = inv.probe(SEARCH, opener)
        self.assertEqual((seen, f["redirect"], final, html), ([(USER_AGENT, 12)], "same_host", Response.url, CONTENT))

        def refuse(request, timeout):
            raise HTTPError(SEARCH, 403, "Forbidden", {}, None)
        self.assertEqual(inv.probe(SEARCH, refuse)[0]["status"], 403)

        def down(request, timeout):
            raise OSError("timed out")
        self.assertEqual(inv.probe(SEARCH, down)[0]["error"], "server/timeout")


class FakePage:
    def __init__(self, html):
        self.html, self.links = html, set()


class FetchStepTest(unittest.TestCase):
    """The fetch with an empty first page: the reader stops, the page is investigated, the outcome follows the verdict."""
    SELECTION = {"site": "northrop", "city": "philadelphia", "kind": "for_sale"}

    def fetch(self, page, probe, browser, tmp):
        from engine.live_listings import PROVIDERS, source_search_url
        first = source_search_url(PROVIDERS["northrop"], "philadelphia", 1, "for_sale")
        lines = []
        with mock.patch("engine.listing_sources.pages.fetch", lambda url: FakePage(page)):
            out = fetching.fetch(self.SELECTION, tmp, NOW, FakeRobots(), "http", pause=lambda s: None,
                                 log=lines.append, probe=probe, browser=browser)
        return out, lines, first

    def test_break_saves_the_browser_page_for_the_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, lines, first = self.fetch(SHELL, lambda url: (facts(FRONT, 200), FRONT, url),
                                           browser_giving(CONTENT), tmp)
            manifest = json.loads((Path(tmp) / "manifest.json").read_text())
        self.assertEqual(out["outcome"], "saved")
        self.assertEqual(out["investigation"]["reason"], "script_only")
        self.assertEqual((manifest["transport"], [e["url"] for e in manifest["entries"]]), ("browser", [first]))
        self.assertTrue(any("investigate FAILED navigation/script_only requests=2" in line for line in lines), lines)
        self.assertFalse(any("thegroup" in line or "http" in line for line in lines))   # no address in the log

    def test_refused_rests_the_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, lines, _ = self.fetch(BLANK, lambda url: (facts(BLANK, 200), BLANK, url), browser_giving(CONTENT), tmp)
            self.assertFalse((Path(tmp) / "manifest.json").exists())
        self.assertEqual((out["outcome"], out["investigation"]["reason"]), ("refused", "soft_block"))
        self.assertTrue(any("fetch REFUSED refused/soft_block" in line for line in lines), lines)

    def test_unclear_is_reported_and_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, lines, _ = self.fetch(BLANK, lambda url: (facts(FRONT, 200), FRONT, url), None, tmp)
            sel = Path(tmp) / "sel.json"
            job.write_json(sel, {**self.SELECTION, "breakage": "for_sale:philadelphia:x"})
            summary_file, out_file = Path(tmp) / "summary.md", Path(tmp) / "out"
            args = mock.Mock(selection=sel, pages=Path(tmp) / "pages", store=Path(tmp) / "store.json")
            with mock.patch.object(fetching, "fetch", lambda *a, **k: dict(out)), \
                    mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary_file),
                                                 "GITHUB_OUTPUT": str(out_file)}):
                job.fetch_step(args)
            text = summary_file.read_text()
            self.assertIn("fetched=unclear", out_file.read_text())
            store = json.loads(args.store.read_text())["sites"]["northrop"]
        self.assertEqual(out["outcome"], "unclear")
        self.assertTrue(any("fetch SKIPPED parse/empty_page" in line for line in lines), lines)
        self.assertIn("needs a person", text)
        self.assertIn("Verdict: unclear (parse/empty_page", text)
        self.assertEqual(store["attempts"], 1)                   # counts for the 24 h rule, never a patch


class PromptTest(unittest.TestCase):
    def test_the_drafter_is_told_the_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages"
            pages.mkdir()
            job.write_json(pages / "manifest.json", {"entries": []})
            sel = {"target": "reader:northrop", "folder": "northrop", "site": "northrop", "kind": "for_sale",
                   "city": "philadelphia", "failures": 3, "lastError": "x"}
            self.assertNotIn("investigated", job.build_prompt(sel, pages))
            job.write_json(Path(tmp) / "investigation.json", {"verdict": "break", "kind": "navigation",
                                                              "reason": "script_only", "why": "w"})
            self.assertIn("HTTP_ONLY", job.build_prompt(sel, pages))


if __name__ == "__main__":
    unittest.main()
