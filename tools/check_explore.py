"""Check the Explore page's fast sales file on the published site, after a deploy.

    python tools/check_explore.py https://example.org/site/

For every city: `data/<city>/query.json` must name a Parquet file, the file must download at the stated size, and
DuckDB must read every column of it and find the stated number of rows and the stated latest sale. A mismatch is
retried (a deploy can take a minute to reach every server) and then fails the run, so a broken file is noticed on the
day it breaks; visitors meanwhile get the plain download, which the page falls back to by itself.
"""
import json
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.cities import CITIES   # noqa: E402

ATTEMPTS, WAIT_SECONDS = 5, 30


def fetch(url):
    request = urllib.request.Request(f"{url}?t={time.time_ns()}", headers={"User-Agent": "site-check/1.0",
                                                                         "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def problem(base, city, duckdb):
    """What is wrong with this city's fast sales file, or None."""
    manifest = json.loads(fetch(f"{base}data/{city}/query.json"))
    info = manifest.get("parquet")
    if not info:
        return "no Parquet file was built (the page is on the plain download)"
    body = fetch(f"{base}data/{city}/{info['file']}")
    if len(body) != info["bytes"]:
        return f"file is {len(body)} bytes, the manifest says {info['bytes']}"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sales.parquet"
        path.write_bytes(body)
        con = duckdb.connect()
        try:
            name = str(path).replace("'", "''")
            rows, latest = con.execute(f"SELECT count(*), strftime(max(date), '%Y-%m-%d') FROM read_parquet('{name}')").fetchone()
            con.execute(f"SELECT count(COLUMNS(*)) FROM read_parquet('{name}')").fetchall()   # decodes every column
        except Exception as exc:
            return f"DuckDB could not read it ({type(exc).__name__}: {str(exc)[:200]})"
        finally:
            con.close()
    if rows != info["rows"]:
        return f"{rows} rows, the manifest says {info['rows']}"
    if latest != manifest.get("latestSale"):
        return f"latest sale {latest}, the manifest says {manifest.get('latestSale')}"
    return None


def main(argv=None, pause=time.sleep):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__)
        return 2
    base = args[0].rstrip("/") + "/"
    try:
        import duckdb
    except ImportError:
        print("::error::Explore check: the duckdb package is not installed, so the fast sales file cannot be checked")
        return 1
    failed = 0
    for city in CITIES:
        found = None
        for attempt in range(ATTEMPTS):
            try:
                found = problem(base, city, duckdb)
            except Exception as exc:   # a network error or a malformed manifest
                found = f"{type(exc).__name__}: {str(exc)[:200]}"
            if found is None:
                break
            if attempt < ATTEMPTS - 1:
                pause(WAIT_SECONDS)
        if found is None:
            print(f"Explore check: {city} ok", flush=True)
        else:
            failed += 1
            print(f"::error::Explore fast sales file, {city}: {found}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
