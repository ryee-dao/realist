"""Capture a listing site's XHR/fetch traffic to find its search API. Read-only, robots-checked.

    python3 tools/scout_listing_site.py https://www.compass.com/homes-for-sale/philadelphia-pa/
    python3 tools/scout_listing_site.py https://www.bhhs.com/ --out capture/bhhs.json --scrolls 5

Writes the sanitized capture (cookies/tokens redacted) and prints the JSON endpoints, their size and top-level keys.
No captcha solving, no retries around a refusal, one browser session, one page.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.listing_sources.browser import browser_loader  # noqa: E402
from engine.listing_sources.pages import Blocked  # noqa: E402
from engine.photo_hold import Robots  # noqa: E402


def top_keys(body):
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, dict):
        return list(data)[:20]
    if isinstance(data, list):
        return [f"list[{len(data)}]"] + (list(data[0])[:12] if data and isinstance(data[0], dict) else [])
    return [type(data).__name__]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("--out", type=Path, help="capture file (default capture/<host>-<time>.json)")
    parser.add_argument("--settle", type=int, default=4000, help="ms to wait after scrolling")
    parser.add_argument("--scrolls", type=int, default=3, help="scroll steps to trigger lazy results")
    args = parser.parse_args(argv)

    if not Robots().allowed(args.url):
        print(f"robots.txt disallows {args.url}", file=sys.stderr)
        return 2
    host = urlsplit(args.url).netloc
    out = args.out or Path("capture") / f"{host}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    try:
        with browser_loader() as session:
            requests = session.capture(args.url, settle=args.settle, scrolls=args.scrolls)
            title = session.page.title() if session.page else ""
    except Blocked as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"url": args.url, "title": title,
                               "capturedAt": datetime.now(timezone.utc).isoformat(), "requests": requests},
                              indent=1, allow_nan=False))
    print(f"{title!r}: {len(requests)} XHR/fetch requests -> {out}")
    for request in requests:
        body = request.get("body") or ""
        if "json" not in (request.get("contentType") or "") and not body.lstrip().startswith(("{", "[")):
            continue
        keys = top_keys(body)
        print(f"  {request['method']} {request['status']} {len(body):>8}  {request['url'][:160]}")
        if keys:
            print(f"      keys: {keys}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
