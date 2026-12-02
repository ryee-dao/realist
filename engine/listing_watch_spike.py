"""One-off cloud spike for the rental watch's browser/API sources.

    xvfb-run -a python -m engine.listing_watch_spike --source all --max-pages 9

It reads a small sample from each candidate source under the same Patchright session the scheduled watch would use,
and prints only aggregate diagnostics (rows, reported total, pages, status, error class). It never prints an address,
a listing URL, a cookie or a token. Manual only; it does not touch the watch vault or the data branch.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .listing_sources import coldwell_banker, compass, human, remax, zillow
from .listing_sources.pages import Blocked, Session, rent_user_agent
from .listing_sources.browser import browser_loader

CITY = "philadelphia"


def _result(name, started, **values):
    return {"source": name, "seconds": round(time.monotonic() - started, 1), **values}


def _error(exc):
    code = getattr(exc, "code", None)
    return {"ok": False, "error": type(exc).__name__, "status": code if isinstance(code, int) else None}


def _page_info(session):
    try:
        return {"title": session.page.title()[:80], "bytes": len(session.page.content())}
    except Exception:
        return {}


class _Allow:
    def allowed(self, url):
        return True

    def crawl_delay(self, url):
        return None


def coldwell(started, max_pages):
    url = coldwell_banker.watch_url(CITY, "rent", 1)
    page = Session(referer=url, user_agent=rent_user_agent("coldwell_banker"))(url)
    parsed = coldwell_banker.watch_page(page, CITY, "rent")
    return _result("coldwell_banker", started, ok=True, rows=len(parsed["rows"]), total=parsed.get("total"),
                   pages=1, hasNext=parsed.get("hasNext"))


def compass_api(session, started, max_pages):
    page_url = compass.watch_url(CITY, "rent", 1)
    rows, total, pages = 0, None, 0
    try:
        session.load(page_url)
        session.wait(getattr(compass, "API_WAIT_MS", 3000))
        for number in range(1, max_pages + 1):
            if number > 1:
                human.delay(time.sleep, 1.5, 0.4)
            payload = session.json(compass.watch_api_url(CITY, "rent", number), page_url=page_url,
                                   method="POST", headers=compass.watch_api_headers(None, CITY, "rent", number),
                                   body=compass.watch_api_body(CITY, "rent", number))
            parsed = compass.watch_json(payload, CITY, "rent", number)
            rows += len(parsed["rows"])
            total = parsed.get("total", total)
            pages += 1
            if not parsed.get("hasNext"):
                break
    except Exception as exc:
        return _result("compass", started, ok=False, error=type(exc).__name__, rows=rows, total=total, pages=pages,
                       **_page_info(session))
    return _result("compass", started, ok=True, rows=rows, total=total, pages=pages)


def remax_zip(session, started, max_pages):
    try:
        result = remax.watch_session(session, CITY, "rent", "full", set(), time.sleep, _Allow(), 1.0, 600,
                                     time.monotonic, lambda text: None, max_pages=max_pages)
    except Exception as exc:
        return _result("remax", started, ok=False, error=type(exc).__name__, **_page_info(session))
    rows = sum(len(page["rows"]) for page in result.get("pages") or [])
    return _result("remax", started, ok=not result.get("error") and not result.get("refusal"),
                   rows=rows, total=result.get("total"), pages=len(result.get("pages") or []),
                   reachedEnd=result.get("reachedEnd"), refusal=result.get("refusal"),
                   error=type(result.get("error")).__name__ if result.get("error") else None)


def zillow_zip(session, started, max_pages):
    try:
        result = zillow.watch_session(
            session, CITY, "rent", "sample", set(), time.sleep, _Allow(), 1.0, 600, time.monotonic,
            lambda text: None, max_pages=max_pages, start_url=zillow.watch_url(CITY, "rent", 1))
    except Exception as exc:
        return _result("zillow", started, ok=False, error=type(exc).__name__, **_page_info(session))
    rows = sum(len(page["rows"]) for page in result.get("pages") or [])
    return _result("zillow", started, ok=not result.get("error") and not result.get("refusal"),
                   rows=rows, total=result.get("total"), pages=len(result.get("pages") or []),
                   reachedEnd=result.get("reachedEnd"), refusal=result.get("refusal"),
                   error=type(result.get("error")).__name__ if result.get("error") else None)


def run(sources, max_pages):
    results = []
    for name in sources:
        started = time.monotonic()
        try:
            if name == "coldwell_banker":
                results.append(coldwell(started, max_pages))
            elif name == "compass":
                with browser_loader() as session:
                    results.append(compass_api(session, started, max_pages))
            elif name == "remax":
                with browser_loader() as session:
                    results.append(remax_zip(session, started, max_pages))
            elif name == "zillow":
                with browser_loader() as session:
                    results.append(zillow_zip(session, started, max_pages))
        except Blocked as exc:
            results.append(_result(name, started, **_error(exc)))
        except Exception as exc:
            results.append(_result(name, started, **_error(exc)))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="append", choices=("coldwell_banker", "compass", "remax", "zillow"))
    parser.add_argument("--max-pages", type=int, default=9)
    parser.add_argument("--json", type=Path, help="write the aggregate result here")
    args = parser.parse_args(argv)
    sources = args.source or ["coldwell_banker", "compass", "remax", "zillow"]
    results = run(sources, max(1, args.max_pages))
    doc = {"at": datetime.now(timezone.utc).isoformat(), "sources": results}
    print(json.dumps(doc, indent=1))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(doc, indent=1) + "\n")
    return 0 if all(r.get("ok") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
