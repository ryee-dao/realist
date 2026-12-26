"""Find the engine tests that pass today and will fail on a coming date, before that date comes.

    python .github/scripts/clock_check.py                       run the tests on each coming date (AHEAD), name the
                                                                tests that fail and the first day each one does
    python .github/scripts/clock_check.py --at 2027-01-05       one date only
    python .github/scripts/clock_check.py --at 2027-01-05 --only test_x.Tests.test_y     one test on one date

Why. A test that runs code on the real clock with dates written into its fixture passes until the calendar walks past
a window in the code (30 days of photo findings, 31 of sitemap changes, 180 of records...), then fails with no change
to anything. On 2026-12-24 one such test stopped every Data pipeline build. Three more were due on 2027-01-02,
2027-01-09 and 2027-06-02. This runs the whole suite with the clock held on coming dates, so such a test is named on
the push that adds it (the "Test clock check" workflow, .github/workflows/clock-check.yml, and every Monday).

Each date is a fresh Python process with the clock moved by freezegun (the one package this needs:
.github/scripts/requirements-clock.txt; the clock still ticks, from noon UTC of that date). A test that fails with
the clock held on TODAY's date is left out, with a warning: it is not the calendar that fails it. For each test
that fails on a later date the first failing day is found by halving between the last date it passed on and the
first it failed on. Programs a test starts (git, gpg, ImageMagick) keep the real clock; none of them runs the engine.

Exit 0: nothing found. 1: tests found (each an ::error::, and items= in $GITHUB_OUTPUT as JSON [[test, date], ...]
for the alert job, .github/scripts/test_gate.py). 2: the check itself could not run.
"""
import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

AHEAD = (0, 8, 32, 61, 92, 183, 366, 731)   # days from today; 0 is the comparison
TESTS = "engine/tests"
NAMED = 25                                   # first failing days are searched for this many tests at most


def held(day, start=TESTS, only=()):
    """In this process: the ids of the tests that fail with the clock on ``day`` (noon UTC, ticking)."""
    from freezegun import freeze_time
    for path in (os.getcwd(), str(Path(start).resolve())):
        if path not in sys.path:
            sys.path.insert(0, path)
    quiet = open(os.devnull, "w")
    out, err = sys.stdout, sys.stderr
    with freeze_time(f"{day} 12:00:00", tz_offset=0, tick=True):
        loader = unittest.defaultTestLoader
        suite = loader.loadTestsFromNames(list(only)) if only else loader.discover(start)
        sys.stdout = sys.stderr = quiet
        try:
            result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        finally:
            sys.stdout, sys.stderr = out, err
            quiet.close()
    bad = result.failures + result.errors + [(t, "") for t in result.unexpectedSuccesses]
    return result.testsRun, sorted({getattr(t, "test_case", t).id() for t, _ in bad})


def in_a_process(day, start=TESTS, only=()):
    """(tests run, failing ids) for one date, in a fresh process, so no date leaves anything behind for the next."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp, "result.json")
        cmd = [sys.executable, str(Path(__file__).resolve()), "--at", str(day), "--tests", start, "--result", str(out)]
        for name in only:
            cmd += ["--only", name]
        done = subprocess.run(cmd, capture_output=True, text=True)
        try:
            doc = json.loads(out.read_text())
            return doc["ran"], doc["failing"]
        except (OSError, ValueError, KeyError):
            raise RuntimeError(f"the run for {day} gave no result (exit {done.returncode}): "
                               f"{(done.stderr or done.stdout).strip()[-400:]}") from None


def first_failing_day(passes, fails, failing):
    """The first day ``failing(day)`` is true, given it is false on ``passes`` and true on ``fails`` (halving)."""
    while (fails - passes).days > 1:
        middle = passes + (fails - passes) // 2
        if failing(middle):
            fails = middle
        else:
            passes = middle
    return fails


def sweep(today, at=in_a_process, ahead=AHEAD, log=print):
    """(found: [[test id, first failing day], ...] sorted by day; today's: ids failing with the clock held today)."""
    days = [today + timedelta(days=n) for n in ahead]
    seen = {}
    for day in days:
        ran, failing = at(day)
        if not ran:
            raise RuntimeError(f"no test ran for {day}")
        seen[day] = set(failing)
        log(f"{day}: {ran} tests, {len(failing)} failing")
    todays = sorted(seen[days[0]])
    found = []
    for test in sorted(set().union(*seen.values()) - seen[days[0]])[:NAMED]:
        fails = next(d for d in days if test in seen[d])
        passes = max(d for d in days if d < fails)
        day = first_failing_day(passes, fails, lambda d: test in at(d, only=(test,))[1])
        found.append([test, day.isoformat()])
    return sorted(found, key=lambda f: (f[1], f[0])), todays


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--at", help="one date (YYYY-MM-DD) instead of the coming dates")
    parser.add_argument("--only", action="append", default=[], help="with --at: this test only (may repeat)")
    parser.add_argument("--tests", default=TESTS, help="the tests' folder")
    parser.add_argument("--result", help="with --at: write {ran, failing} here as JSON")
    args = parser.parse_args(argv)
    try:
        import freezegun  # noqa: F401
    except ImportError:
        print("::error::freezegun is not installed: pip install -r .github/scripts/requirements-clock.txt")
        return 2
    if args.at:
        ran, failing = held(date.fromisoformat(args.at), args.tests, args.only)
        if args.result:
            Path(args.result).write_text(json.dumps({"ran": ran, "failing": failing}))
        print(f"{args.at}: {ran} tests, {len(failing)} failing" + "".join(f"\n  {t}" for t in failing))
        return 1 if failing else 0
    try:
        found, todays = sweep(datetime.now(timezone.utc).date(),
                              at=lambda day, only=(): in_a_process(day, args.tests, only),
                              log=lambda message: print(message, flush=True))
    except Exception as exc:
        print(f"::error::The clock check could not run: {exc}")
        return 2
    for test in todays:
        print(f"::warning::{test} fails with the clock held on today's date: not checked on coming dates")
    for test, day in found:
        print(f"::error::{test} passes today and fails from {day}: it runs on the real clock with fixed dates")
    if not found:
        print("No engine test fails on a coming date.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"items={json.dumps(found)}\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
