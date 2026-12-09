"""The AI jobs' health between runs (engine/ai_health.py) and the hooks in the photo analysis and the summaries.
Hand-made outcomes only; no AI call."""
import json
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import ai_health, listing_summary as ls

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)


def run(tracker, cache, outcomes, component="photos.analyse", place="philadelphia", when=NOW):
    for found in outcomes:
        tracker.note(component, place, found)
    return tracker.save(cache, when)


NOSTRUCT = ("ai", "no_structured_answer")
LIMIT = ("ai", "usage_limit")


class JudgeTest(unittest.TestCase):
    def test_rules(self):
        j = lambda **c: ai_health.judge(Counter({k.replace("_", "/", 1) if k != "ok" else k: v for k, v in c.items()}))[0]
        self.assertEqual(j(), "nothing")
        self.assertEqual(j(ai_cli_error=4, ok=1), "failing")                 # 80% of 5
        self.assertEqual(j(ai_cli_error=3, ok=2), "healthy")                 # 60%: not predominant
        self.assertEqual(j(ai_cli_error=1), "failing")                       # every call, one code
        self.assertEqual(j(ai_cli_error=1, ok=1), "healthy")
        self.assertEqual(j(ai_usage_limit=5), "temporary")
        self.assertEqual(j(ai_timeout=4, ok=1), "temporary")
        self.assertEqual(j(ai_cli_error=1, ai_timeout=1), "nothing")         # a mix, none predominant, nothing answered

    def test_temporary_codes(self):
        for code in ("ai/usage_limit", "ai/timeout", "ai/unavailable", "server/timeout", "refused/http_403",
                     "data/no_photos", "limit/budget"):
            self.assertTrue(ai_health.is_temporary(code), code)
        for code in ("ai/cli_error", "ai/no_structured_answer", "ai/unreadable_answer", "internal/KeyError",
                     "parse/missing_field"):
            self.assertFalse(ai_health.is_temporary(code), code)


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.path = self.cache / ai_health.FILE
        self.t = ai_health.Tracker()

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, key="photos.analyse:philadelphia"):
        return json.loads(self.path.read_text())["components"].get(key)

    def test_streak_grows_and_resets(self):
        for i in range(3):
            run(self.t, self.cache, [NOSTRUCT] * 4, when=NOW + timedelta(hours=i))
        rec = self.record()
        self.assertEqual((rec["streak"], rec["code"], rec["calls"], rec["failed"]), (3, "ai/no_structured_answer", 4, 4))
        self.assertEqual(rec["since"], NOW.isoformat(timespec="seconds"))
        run(self.t, self.cache, [("ai", "cli_error")] * 3)                 # a new code starts again at 1
        self.assertEqual((self.record()["streak"], self.record()["code"]), (1, "ai/cli_error"))
        run(self.t, self.cache, [None, None, ("ai", "cli_error")])          # a healthy run removes it
        self.assertIsNone(self.record())

    def test_temporary_and_empty_runs_change_nothing(self):
        run(self.t, self.cache, [NOSTRUCT] * 3)
        before = self.path.read_text()
        run(self.t, self.cache, [LIMIT] * 6)
        run(self.t, self.cache, [])
        run(self.t, self.cache, [("data", "no_photos"), ("refused", "http_403")])   # not AI calls: not counted
        self.assertEqual(self.path.read_text(), before)

    def test_nothing_is_written_for_a_healthy_job(self):
        run(self.t, self.cache, [None] * 5)
        self.assertFalse(self.path.exists())

    def test_places_and_components_are_separate(self):
        run(self.t, self.cache, [NOSTRUCT] * 3, place="alameda")
        run(self.t, self.cache, [("ai", "unreadable_answer")] * 3, component="summary", place=None)
        doc = json.loads(self.path.read_text())["components"]
        self.assertEqual(sorted(doc), ["photos.analyse:alameda", "summary:-"])

    def test_internal_errors_say_where(self):
        try:
            from engine import ai_answers
            ai_answers.parse_answer({"listings": [{"id": "A", "facts": []}]}, None)   # TypeError inside ai_answers
        except TypeError as exc:
            self.assertEqual(ai_health.where_of(exc), "answers")
        try:
            {}["x"]
        except KeyError as exc:
            self.assertEqual(ai_health.where_of(exc), "elsewhere")
            self.t.note_error("summary", None, exc)
        self.t.save(self.cache, NOW)
        rec = self.record("summary:-")
        self.assertEqual((rec["code"], rec["where"]), ("parse/missing_field", None))

    def test_damaged_file_starts_fresh_and_writes_are_atomic(self):
        self.path.write_text("{broken")
        run(self.t, self.cache, [NOSTRUCT] * 3)
        self.assertEqual(self.record()["streak"], 1)
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), [ai_health.FILE])

    def test_a_damaged_record_never_fails_the_job(self):
        self.path.write_text(json.dumps({"components": {"photos.analyse:philadelphia": {"streak": "x",
                                                                                        "code": "ai/no_structured_answer"}}}))
        self.assertEqual(run(self.t, self.cache, [NOSTRUCT] * 3), {"photos.analyse:philadelphia": "failing"})
        self.assertEqual(self.record()["streak"], 1)   # a damaged streak counts as none

    def test_publishable_shape(self):
        run(self.t, self.cache, [("internal", "KeyError")] * 3)
        text = self.path.read_text()
        for bad in ("http", "description", "quote", "summary\""):
            self.assertNotIn(bad, text)
        from engine.photo_hold import check_published
        self.assertEqual(check_published(stores=[self.cache], hold_root=self.cache / "none"), [])


class HookTest(unittest.TestCase):
    def setUp(self):
        ai_health.reset()

    def tearDown(self):
        ai_health.reset()

    def asker(self, answer):
        class Backend:
            model = "m"

            def summarise(self, message):
                if isinstance(answer, Exception):
                    raise answer
                return {**answer, "usage": {}, "total_cost_usd": 0, "duration_ms": 1}
        return ls.Asker(Backend(), 1, None, log=lambda *a: None)

    def test_summary_calls_are_noted(self):
        self.asker({"structured_output": {"listings": []}}).ask([({"url": "u"}, "t")])
        self.asker({"result": "no answer"}).ask([({"url": "u"}, "t")])
        self.asker(ValueError("claude -p failed: boom")).ask([({"url": "u"}, "t")])
        with self.assertRaises(ls.UsageLimit):
            self.asker(ls.UsageLimit("usage limit", None)).ask([({"url": "u"}, "t")])
        calls = ai_health.TRACKER.calls["summary:-"]
        self.assertEqual(calls, Counter({"ai/unreadable_answer": 1, "ai/no_structured_answer": 1, "ai/cli_error": 1,
                                         "ai/usage_limit": 1}))


if __name__ == "__main__":
    unittest.main()
