"""The clock check (.github/scripts/clock_check.py): tests that pass today and fail on a coming date are named, with
the first day they fail."""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/clock_check.py"
spec = importlib.util.spec_from_file_location("clock_check", SCRIPT)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

TODAY = date(2026, 12, 26)
# a fixture listed on a fixed day, read by code that keeps 30 days from the real clock: the test of 2026-12-24
DATED = '''
import unittest
from datetime import date, datetime, timedelta, timezone


class T(unittest.TestCase):
    def test_dated(self):
        listed = date(2026, 12, 20)
        self.assertGreaterEqual(listed, datetime.now(timezone.utc).date() - timedelta(days=30))

    def test_own_clock(self):
        now = datetime(2026, 12, 21, tzinfo=timezone.utc)
        self.assertGreaterEqual(date(2026, 12, 20), now.date() - timedelta(days=30))
'''


class SweepTests(unittest.TestCase):
    def test_the_first_failing_day_is_found_by_halving(self):
        for first in (TODAY + timedelta(days=1), date(2027, 1, 2), date(2027, 6, 2), date(2028, 12, 26)):
            asked = []
            got = cc.first_failing_day(TODAY, date(2028, 12, 26), lambda d: asked.append(d) or d >= first)
            self.assertEqual(got, first)
            self.assertLessEqual(len(asked), 10)

    def at(self, bombs, calls, ran=1604):
        def run(day, only=()):
            calls.append((day, tuple(only)))
            failing = [t for t, (first, last) in bombs.items() if first <= day <= last and (not only or t in only)]
            return (len(only) or ran), sorted(failing)
        return run

    def test_each_test_gets_its_first_day_and_todays_failures_are_set_aside(self):
        never = date(9999, 1, 1)
        bombs = {"a.T.sitemap": (date(2027, 1, 2), never), "a.T.keep": (date(2027, 6, 2), never),
                 "a.T.fails_today": (date(2026, 12, 24), never),
                 "a.T.a_window": (date(2027, 2, 1), date(2027, 3, 15))}       # fails for a while, then passes again
        calls, log = [], []
        found, todays = cc.sweep(TODAY, at=self.at(bombs, calls), log=log.append)
        self.assertEqual(found, [["a.T.sitemap", "2027-01-02"], ["a.T.a_window", "2027-02-01"], ["a.T.keep", "2027-06-02"]])
        self.assertEqual(todays, ["a.T.fails_today"])
        whole = [day for day, only in calls if not only]
        self.assertEqual(whole, [TODAY + timedelta(days=n) for n in cc.AHEAD])
        self.assertEqual(len(log), len(cc.AHEAD))

    def test_nothing_found_and_a_run_of_no_tests_is_an_error(self):
        self.assertEqual(cc.sweep(TODAY, at=self.at({}, []), log=lambda m: None), ([], []))
        with self.assertRaises(RuntimeError):
            cc.sweep(TODAY, at=self.at({}, [], ran=0), log=lambda m: None)

    def test_the_dates_reach_past_every_window_in_the_engine(self):
        self.assertEqual(cc.AHEAD[0], 0)                       # today is the comparison
        self.assertEqual(list(cc.AHEAD), sorted(cc.AHEAD))
        self.assertGreaterEqual(cc.AHEAD[-1], 2 * 365)         # two years of warning, checked every week


@unittest.skipIf(importlib.util.find_spec("freezegun") is None, "freezegun not installed (requirements-clock.txt)")
class RealRunTests(unittest.TestCase):
    def test_a_dated_test_is_found_with_its_day_and_one_with_its_own_clock_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_sample.py").write_text(DATED)
            run = lambda day, only=(): cc.in_a_process(day, tmp, only)
            self.assertEqual(run(date(2027, 1, 19)), (2, []))
            self.assertEqual(run(date(2027, 1, 20)), (2, ["test_sample.T.test_dated"]))
            self.assertEqual(run(date(2030, 1, 1), only=("test_sample.T.test_own_clock",)), (1, []))
            found, todays = cc.sweep(TODAY, at=run, log=lambda m: None)
            self.assertEqual((found, todays), ([["test_sample.T.test_dated", "2027-01-20"]], []))
            done = subprocess.run([sys.executable, str(SCRIPT), "--at", "2027-01-20", "--tests", tmp],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertIn("test_sample.T.test_dated", done.stdout)


if __name__ == "__main__":
    unittest.main()
