"""The run log (engine/runlog.py): classification, line shape, folding, the summary and run report, and privacy.
Hand-made errors only; no network."""
import io
import json
import os
import socket
import sys
import subprocess
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from engine import runlog
from engine.listing_analysis import BackendUnavailable, UsageLimit
from engine.listing_sources.pages import Blocked
from engine.live_listings import NotSameHome
from engine.netguard import UnsafeURL
from engine.robots import CrawlDelayTooLong

URL = "https://www.example-homes.test/homes/123-Main-St-Philadelphia-PA-19123/photo-7.jpg"
ADDRESS = "123 Main St"


def http(code):
    return urllib.error.HTTPError(URL, code, "x", {}, None)


def fresh(env=None):
    out = io.StringIO()
    return runlog.RunLog(out=out, env=env or {}), out


class ClassifyTests(unittest.TestCase):
    def test_exceptions(self):
        table = [
            (Blocked(f"HTTP 403 from {URL}", 403), ("refused", "http_403")),
            (Blocked(f"HTTP 429 from {URL}", 429), ("refused", "http_429")),
            (Blocked(f"Bot-check page from {URL}", 200), ("refused", "captcha")),
            (Blocked(f"Empty HTTP 202 (bot check) from {URL}", 202), ("refused", "captcha")),
            (ValueError(f"robots.txt disallows {URL}"), ("refused", "robots_disallow")),
            (ValueError("robots.txt not usable: HTTP 403"), ("refused", "robots_unreadable")),
            (CrawlDelayTooLong("robots.txt asks for 120 s between requests"), ("refused", "crawl_delay")),
            (http(403), ("refused", "http_403")),
            (http(404), ("navigation", "gone")),
            (http(410), ("navigation", "gone")),
            (http(503), ("server", "http_5xx")),
            (http(400), ("server", "other_http")),
            (socket.timeout("timed out"), ("server", "timeout")),
            (urllib.error.URLError("timed out"), ("server", "timeout")),
            (urllib.error.URLError("[Errno -2] Name or service not known"), ("server", "no_answer")),
            (ConnectionResetError("peer"), ("server", "no_answer")),
            (OSError(f"Browser read failed for {URL}: net::ERR_CONNECTION_RESET"), ("server", "no_answer")),
            (OSError("Target page, context or browser has been closed"), ("navigation", "browser_page")),
            (OSError(f"Browser read failed for {URL}: boom"), ("navigation", "browser_page")),
            (ValueError("Listing page redirected"), ("navigation", "redirect")),
            (NotSameHome("not this home"), ("navigation", "gone")),
            (ValueError("Missing published page data (__NEXT_DATA__)"), ("parse", "missing_payload")),
            (KeyError("listPrice"), ("parse", "missing_field")),
            (AttributeError("'NoneType' object has no attribute 'get'"), ("parse", "missing_field")),
            (json.JSONDecodeError("Expecting value", "", 0), ("parse", "bad_payload")),
            (ValueError("no listings dated in the last 7 days"), ("parse", "out_of_window")),
            (ValueError("no listings kept"), ("parse", "zero_rows")),
            (ValueError("Missing Philadelphia listings"), ("parse", "zero_rows")),
            (ValueError("Listing page exceeds size limit"), ("parse", "too_large")),
            (ValueError("not an image: text/html"), ("parse", "not_image")),
            (UnsafeURL("only https URLs are fetched"), ("data", "bad_url")),
            (UsageLimit("usage limit reached", None), ("ai", "usage_limit")),
            (BackendUnavailable("`claude` not found"), ("ai", "unavailable")),
            (ValueError("claude -p timed out after 300s"), ("ai", "timeout")),
            (ValueError("codex exec failed: boom"), ("ai", "cli_error")),
            (ValueError("no structured output (the model may have declined)"), ("ai", "no_structured_answer")),
            (ZeroDivisionError("x"), ("internal", "ZeroDivisionError")),
        ]
        for error, want in table:
            self.assertEqual(runlog.classify(error), want, repr(error))
        self.assertEqual(runlog.classify(ValueError("photos: malformed entry"), ai=True), ("ai", "unreadable_answer"))
        self.assertEqual(runlog.classify(subprocess.TimeoutExpired("claude", 5), ai=True), ("ai", "timeout"))
        self.assertIsNone(runlog.classify(None))

    def test_every_code_is_in_the_table(self):
        for error in (Blocked("x", 403), http(503), ValueError("x"), KeyError("x"), OSError("x")):
            kind, reason = runlog.classify(error)
            self.assertIn(reason, runlog.KINDS[kind])

    def test_stored_text_keeps_the_repair_rule(self):
        # the reader-repair rule reads stored lastError text: a refusal is never a break, a network fault neither
        for text in ("HTTP 403 from https://x.example/a", "Empty HTTP 202 (bot check) from https://x.example/",
                     "robots.txt disallows https://x.example/a", "Access denied", "an empty or near-empty page"):
            self.assertTrue(runlog.is_refusal(text), text)
            self.assertEqual(runlog.classify(text)[0], "refused")
        for text in ("<urlopen error timed out>", "HTTP 503 from x", "Remote end closed connection without response"):
            self.assertFalse(runlog.is_refusal(text), text)
            self.assertTrue(runlog.is_transient(text), text)
        for text in ("Missing published page data (__NEXT_DATA__)", "no listings dated in the last 7 days", "'listPrice'"):
            self.assertFalse(runlog.is_refusal(text) or runlog.is_transient(text), text)
        # a closed port is a network fault, not a site declining ("refus" alone would read it as a refusal)
        for error in (ConnectionRefusedError(111, "Connection refused"), "[Errno 111] Connection refused"):
            self.assertEqual(runlog.classify(error), ("server", "no_answer"), error)
        self.assertTrue(runlog.is_refusal("the site refused the request"))
        # the same answer for the exception and for its stored text
        exc = Blocked("HTTP 429 from https://x.example/a", 429)
        self.assertEqual(runlog.classify(exc), runlog.classify(str(exc)))


class LineTests(unittest.TestCase):
    def test_shape_and_folding(self):
        log, out = fresh()
        log.event("harvest.sale", place="philadelphia", site="movoto", stage="search",
                  error=Blocked(f"HTTP 403 from {URL}", 403), pages=1, until="2026-12-09T12:23:00+00:00")
        for _ in range(3):
            log.event("harvest.sale", "OK", place="philadelphia", site="weichert", stage="detail", read=1)
        for _ in range(2):
            log.event("backfill", place="nyc", site="onekey", stage="page", error=http(503))
        self.assertEqual(out.getvalue(), "")            # nothing printed before a flush
        log.flush()
        self.assertEqual(out.getvalue().splitlines(), [
            "[harvest.sale] philadelphia movoto search REFUSED refused/http_403 pages=1 until=2026-12-09T12:23Z",
            "[harvest.sale] philadelphia weichert detail OK - read=3",
            "[backfill] nyc onekey page FAILED server/http_5xx x=2"])
        log.flush()
        self.assertEqual(len(out.getvalue().splitlines()), 3)   # a flush prints only what came since

    def test_a_date_with_another_offset_is_written_in_utc(self):
        log, _ = fresh()
        self.assertIn("until=2026-12-09T17:23Z",
                      log.text("backfill", "OK", stage="page", until="2026-12-09T12:23:00-05:00"))
        self.assertIn("until=2026-12-09T12:23Z", log.text("backfill", "OK", stage="page", until="2026-12-09T12:23Z"))

    def test_fields_and_outcomes(self):
        log, out = fresh()
        log.place = "chicago"
        log.event("summary", stage="call", kind="ai", reason="timeout")
        log.event("photos.fetch", "SKIPPED", "limit", "cap", site="img.test", stage="photo", photos=2)
        log.event("station", "SKIPPED", site="home", stage="absorb", stale=True)
        log.flush()
        self.assertEqual(out.getvalue().splitlines(), [
            "[summary] chicago - call FAILED ai/timeout",
            "[photos.fetch] chicago img.test photo SKIPPED limit/cap photos=2",
            "[station] chicago home absorb SKIPPED - stale=1"])
        for bad in (dict(component="nope"), dict(component="summary", outcome="MAYBE"),
                    dict(component="summary", kind="refused", reason="http_999"), dict(component="summary", kind="x")):
            with self.assertRaises(ValueError):
                log.event(**bad)

    def test_warning_annotation_in_actions_only(self):
        for env, prefix in (({}, "["), ({"GITHUB_ACTIONS": "true"}, "::warning::[")):
            log, out = fresh(env)
            log.event("harvest.sale", "SKIPPED", "refused", "cooling_down", "nyc", "onekey", "status", warn=True)
            log.flush()
            self.assertTrue(out.getvalue().startswith(prefix))

    def test_quiet_and_detail(self):
        log, out = fresh()
        log.event("backfill", "OK", place="nyc", site="onekey", stage="page", quiet=True, read=4)
        log.detail("summary", "OK", place="nyc", stage="batch", asked=3)
        log.flush()
        self.assertEqual(out.getvalue(), "")             # quiet: counted only; detail: off by default
        self.assertEqual(log.report()["backfill"]["nyc"]["onekey"]["counts"], {"read": 4})
        log, out = fresh({"REALIST_LOG_DETAIL": "1"})
        log.detail("summary", "OK", place="nyc", stage="batch", asked=3)
        self.assertEqual(out.getvalue(), "[summary] nyc - batch OK - asked=3\n")
        self.assertEqual(log.report(), {})                # a detail line is never counted

    def test_a_missing_module_is_named_and_nothing_else_of_the_message(self):
        log, out = fresh()
        try:
            import a_module_that_is_not_installed_here  # noqa: F401
        except ModuleNotFoundError as exc:
            missing = exc
        log.event("harvest.sold", "FAILED", "internal", type(missing).__name__, "nyc", stage="place", error=missing)
        log.event("harvest.sold", "FAILED", "internal", "ImportError", "chicago", stage="place",
                  error=ImportError("cannot import name 'x'", name="patchright.sync_api"))
        log.event("harvest.sold", "FAILED", "internal", "ImportError", "philadelphia", stage="place",
                  error=ImportError(f"{URL} {ADDRESS}", name=f"{ADDRESS} {URL}"))   # not an identifier: left out
        log.event("backfill", stage="page", place="nyc", error=OSError(28, f"No space left for {URL}"))
        log.flush()
        self.assertEqual(out.getvalue().splitlines(), [
            "[harvest.sold] nyc - place FAILED internal/ModuleNotFoundError module=a_module_that_is_not_installed_here",
            "[harvest.sold] chicago - place FAILED internal/ImportError module=patchright.sync_api",
            "[harvest.sold] philadelphia - place FAILED internal/ImportError",
            "[backfill] nyc - page FAILED server/no_answer errno=ENOSPC"])
        self.assertEqual(runlog.facts(KeyError("listPrice")), {})            # a key can come from a page: never
        self.assertEqual(runlog.facts(http(404)), {})                         # the reason already says it
        self.assertEqual(runlog.facts("No module named 'patchright'"), {})    # stored text: nothing
        self.assertEqual(runlog.facts(ImportError("x", name="a" * 61)), {})

    def test_unit_tests_print_no_job_lines_unless_a_test_captures_them(self):
        # in CI a test's fixture lines ("[harvest.sale] ... REFUSED", "::error::...") would read as real events
        own, captured = io.StringIO(), io.StringIO()
        with patch.object(runlog, "QUIET", True), patch.object(sys, "__stdout__", own), patch.object(sys, "stdout", own):
            log = runlog.RunLog(env={"GITHUB_ACTIONS": "true"})
            log.event("harvest.sale", "SKIPPED", "refused", "cooling_down", "nyc", "onekey", "status", warn=True)
            log.flush()
            runlog.say("::error::a guard's finding")
            self.assertEqual(own.getvalue(), "")
            with redirect_stdout(captured):   # a test that captures them gets them
                log.event("harvest.sale", "SKIPPED", "refused", "cooling_down", "nyc", "onekey", "status", warn=True)
                log.flush()
                runlog.say("::error::a guard's finding")
        self.assertEqual(captured.getvalue().splitlines(), [
            "::warning::[harvest.sale] nyc onekey status SKIPPED refused/cooling_down",
            "::error::a guard's finding"])
        with patch.object(runlog, "QUIET", False), redirect_stdout(captured):
            self.assertFalse(runlog.muted())
        with patch.dict(os.environ, {runlog.QUIET_ENV: "0"}):
            self.assertFalse(runlog._unit_test_run())
        with patch.dict(os.environ, {runlog.QUIET_ENV: "1"}):
            self.assertTrue(runlog._unit_test_run())

    def test_text_is_the_same_shape_and_not_counted(self):
        log, out = fresh()
        line = log.text("harvest.rent", "PARTIAL", "limit", "cap", "philadelphia", "AB3X", "full", pages=40)
        self.assertEqual(line, "[harvest.rent] philadelphia AB3X full PARTIAL limit/cap pages=40")
        self.assertEqual((out.getvalue(), log.report()), ("", {}))


class PrivacyTests(unittest.TestCase):
    def test_no_link_address_or_message_reaches_a_line(self):
        log, out = fresh()
        errors = [OSError(f"Browser read failed for {URL}: {ADDRESS} timed out"), ValueError(f"{ADDRESS} at {URL}"),
                  KeyError(URL), ZeroDivisionError(f"{ADDRESS} {URL}"), Blocked(f"HTTP 403 from {URL}", 403)]
        for error in errors:
            log.event("harvest.sale", place="philadelphia", site="movoto", stage="search", error=error)
        # free text passed by mistake as a field or a value becomes "?"
        log.event("backfill", "FAILED", "internal", "Bad", place=ADDRESS, site=URL, stage="page", note=f"{ADDRESS}",
                  link=URL, until="tomorrow at noon")
        log.flush()
        text = out.getvalue()
        for private in (URL, "example-homes", "/homes/", "photo-7", ADDRESS, "Main", "19123"):
            self.assertNotIn(private, text)
        self.assertIn("[backfill] ? ? page FAILED internal/Bad note=? link=? until=?", text)

    def test_summary_and_report_hold_codes_and_counts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary, report = Path(tmp, "summary.md"), Path(tmp, "run-report.json")
            log, _ = fresh({"GITHUB_STEP_SUMMARY": str(summary), "REALIST_RUN_REPORT": str(report)})
            log.event("harvest.sale", place="philadelphia", site="movoto", stage="search",
                      error=ValueError(f"robots.txt disallows {URL}"))
            log.summary()
            self.assertFalse(summary.exists() or report.exists())   # nothing written before begin()
            log.begun = True
            log.event("harvest.sale", place="philadelphia", site="movoto", stage="search",
                      error=ValueError(f"robots.txt disallows {URL}"))
            log.summary()
            for path in (summary, report):
                text = path.read_text()
                self.assertNotIn(URL, text)
                self.assertNotIn("example-homes", text)
                self.assertIn("refused/robots_disallow", text)


class ReportTests(unittest.TestCase):
    def test_report_merges_runs_and_keeps_the_latest_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "run-report.json")
            for until, pages in (("2026-12-09T12:00:00+00:00", 2), ("2026-12-10T12:00:00+00:00", 3)):
                log, _ = fresh({"REALIST_RUN_REPORT": str(path)})
                log.begun = True
                log.event("harvest.sale", place="nyc", site="onekey", stage="search",
                          error=Blocked("HTTP 429", 429), until=until, pages=pages)
                log.event("harvest.sale", "OK", place="nyc", site="weichert", stage="search", pages=4, rows=30)
                log.summary()
                self.assertEqual(log.summary(), {})   # a second call adds nothing
            doc = json.loads(path.read_text())
            onekey = doc["components"]["harvest.sale"]["nyc"]["onekey"]
            self.assertEqual(onekey, {"events": {"search REFUSED": 2}, "failures": {"refused/http_429": 2},
                                      "counts": {"pages": 5}, "until": "2026-12-10T12:00Z"})
            self.assertEqual(doc["components"]["harvest.sale"]["nyc"]["weichert"]["counts"], {"pages": 8, "rows": 60})
            self.assertLess(path.stat().st_size, 1000)

    def test_markdown_table_per_component(self):
        log, _ = fresh()
        log.event("photos.fetch", "OK", place="sf", site="img.test", stage="photo", wanted=4, fetched=4)
        log.event("summary", None, "ai", "timeout", "nyc", "claude", "call")
        md = log.markdown()
        self.assertIn("#### photos.fetch", md)
        self.assertIn("| sf | img.test | photo | OK | - | 1 | wanted=4 fetched=4 |", md)
        self.assertIn("| nyc | claude | call | FAILED | ai/timeout | 1 | - |", md)
        self.assertLess(md.index("#### photos.fetch"), md.index("#### summary"))   # the fixed component order

    def test_report_path(self):
        self.assertIsNone(runlog.RunLog(env={}).report_path())
        self.assertEqual(runlog.RunLog(env={"GITHUB_ACTIONS": "true", "RUNNER_TEMP": "/r"}).report_path(),
                         Path("/r/run-report.json"))
        self.assertEqual(runlog.RunLog(env={"REALIST_RUN_REPORT": "/x.json"}).report_path(), Path("/x.json"))


if __name__ == "__main__":
    unittest.main()
