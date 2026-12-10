"""Polite HTTP client: paced, retried with backoff, and counted.

The engine trades speed for consistency. Every request is spaced out per host,
transient failures are retried with exponential backoff, and a response only
counts once it parses as JSON.
"""
import gzip
import io
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
# The Socrata open-data portals the engine reads: the only hosts that receive the SOCRATA_APP_TOKEN header (an exact
# host match: no port, no other subdomain). Add a portal here when a source starts reading one.
SOCRATA_HOSTS = frozenset({
    "data.cityofnewyork.us",          # New York City sales, PLUTO, ACRIS; NYPD incidents (sources/nyc.py, context.py)
    "data.cityofchicago.org",         # Chicago incidents and community areas (context.py, cities.py)
    "datacatalog.cookcountyil.gov",   # Cook County Assessor sales and characteristics (sources/chicago.py)
    "data.sf.gov",                    # San Francisco tax rolls and neighbourhoods (sources/san_francisco.py)
    "data.norfolk.gov",               # Norfolk assessment and sales files, parcel locations (sources/norfolk.py)
})
MAX_BODY = 2 << 30          # 2 GiB, compressed or not: far above any real response, a stop for a runaway one


def sql_text(value):
    """A value as a quoted SQL/SoQL string literal (single quotes doubled). Values in our queries come from the
    sources' own earlier responses (cursors, ids, dates); they are quoted or checked, never pasted in raw."""
    return "'" + str(value).replace("'", "''") + "'"


def sql_int(value):
    """An integer for a query (a paging cursor from the previous page); anything else raises FetchError."""
    if isinstance(value, bool):
        raise FetchError(f"expected an integer cursor, got {value!r}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise FetchError(f"expected an integer cursor, got {str(value)[:40]!r}") from exc
    if isinstance(value, float) and value != number:
        raise FetchError(f"expected an integer cursor, got {value!r}")
    return number


def sql_date(value):
    """An ISO date or timestamp prefix (YYYY-MM-DD[THH:MM:SS]) for a query; anything else raises FetchError."""
    text = str(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?)?", text):
        raise FetchError(f"expected a date, got {text[:40]!r}")
    return text


def _read_capped(resp, gzipped, limit=MAX_BODY):
    body = resp.read(limit + 1)
    if len(body) > limit:
        raise FetchError("response exceeds the size limit")
    if gzipped:
        inflate = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = inflate.decompress(body, limit + 1)
        if len(out) > limit or inflate.unconsumed_tail:
            raise FetchError("decompressed response exceeds the size limit")
        body = out + inflate.flush()
    return body


def _stream_lines(resp, stats, limit=MAX_BODY):
    """Decoded text lines of a response (gunzipped as it arrives when the server compressed it), counted in `stats`."""
    raw = gzip.GzipFile(fileobj=resp) if resp.headers.get("Content-Encoding") == "gzip" else resp
    seen = 0
    for line in io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline=""):
        seen += len(line)
        if seen > limit:
            raise FetchError("response exceeds the size limit")
        yield line
    stats["bytes"] += seen


class FetchError(RuntimeError):
    pass


class Client:
    def __init__(self, min_interval=0.5, retries=6, timeout=180, log=print):
        self.min_interval = min_interval
        self.retries = retries
        self.timeout = timeout
        self.log = log
        self._last = {}
        self._host_interval = {}     # hosts whose robots.txt asks for a longer gap (see slow_host)
        self.stats = {"requests": 0, "retries": 0, "bytes": 0}

    def slow_host(self, host, seconds):
        """Space requests to `host` at least `seconds` apart (a Crawl-delay), never closer than min_interval."""
        self._host_interval[host] = max(seconds, self._host_interval.get(host, 0))

    def _pace(self, host):
        gap = max(self.min_interval, self._host_interval.get(host, 0))
        wait = self._last.get(host, 0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    def get_json(self, url, params, headers=None):
        return self._get(url, params, json.loads, headers=headers)

    def post_json(self, url, form):
        """A query sent as a form POST (ArcGIS: a long `where` naming many parcels), parsed as JSON. Paced, retried
        and counted like a GET; it changes nothing on the server."""
        return self._get(url, {}, json.loads, method="POST", data=urllib.parse.urlencode(form).encode())

    def get_bytes(self, url):
        return self._get(url, {}, lambda body: body)

    def get_lines(self, url, consume):
        """A large text file read line by line, never held whole: `consume(lines)` gets an iterator of decoded lines
        and its result is returned. A failure part-way is retried from the start, like any other request."""
        return self._get(url, {}, None, consume=consume)

    def head(self, url):
        """Response headers only (for Last-Modified / ETag change checks on large files)."""
        return self._get(url, {}, None, method="HEAD")

    def _get(self, url, params, parse, method="GET", headers=None, consume=None, data=None):
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        host = urllib.parse.urlsplit(url).netloc
        extra, headers = headers or {}, {"User-Agent": "realist-engine/2.0", "Accept-Encoding": "gzip"}
        headers.update(extra)      # e.g. a bearer token for one API; never logged
        token = os.environ.get("SOCRATA_APP_TOKEN")
        # the Socrata app token goes only to the Socrata portals the engine reads (SOCRATA_HOSTS), never elsewhere
        if token and host.lower() in SOCRATA_HOSTS and "Authorization" not in extra:
            headers["X-App-Token"] = token
        last_error = None
        for attempt in range(self.retries):
            self._pace(host)
            self.stats["requests"] += 1
            try:
                req = urllib.request.Request(full, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if consume is not None:
                        result = consume(_stream_lines(resp, self.stats))
                        self._last[host] = time.monotonic()
                        return result
                    if parse is None:
                        self._last[host] = time.monotonic()
                        return {k.lower(): v for k, v in resp.headers.items()}
                    body = _read_capped(resp, resp.headers.get("Content-Encoding") == "gzip")
                self._last[host] = time.monotonic()
                self.stats["bytes"] += len(body)
                return parse(body)
            except urllib.error.HTTPError as e:
                self._last[host] = time.monotonic()
                detail = e.read()[:300].decode("utf-8", "replace")
                # some APIs report a busy server as a 400 "timeout"; that is worth retrying too
                if e.code not in RETRY_STATUS and "timeout" not in detail.lower():
                    raise FetchError(f"{host} returned {e.code}: {detail}") from e
                last_error = f"HTTP {e.code}"
                delay = float(e.headers.get("Retry-After") or 0)
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError, OSError) as e:
                self._last[host] = time.monotonic()
                last_error = repr(e)
                delay = 0
            self.stats["retries"] += 1
            delay = max(delay, min(90, 2 ** (attempt + 1)) + random.random())
            self.log(f"  retry {attempt + 1}/{self.retries} for {host} in {delay:.0f}s ({last_error})")
            time.sleep(delay)
        raise FetchError(f"{host} failed after {self.retries} attempts: {last_error}")


def socrata_pages(client, base, dataset, select, where, page=50000, order=":id"):
    """Yield every row of a Socrata query, one stable-ordered page at a time."""
    url = f"{base}/resource/{dataset}.json"
    offset = 0
    while True:
        q = f"select {select}"
        if where:
            q += f" where {where}"
        q += f" order by {order} limit {page} offset {offset}"
        rows = client.get_json(url, {"$query": q})
        if not isinstance(rows, list):
            raise FetchError(f"{dataset}: unexpected response {str(rows)[:200]}")
        yield from rows
        if len(rows) < page:
            return
        offset += page


def socrata_updated_at(client, base, dataset):
    """Timestamp of the dataset's last row change, used to skip unchanged sources."""
    meta = client.get_json(f"{base}/api/views/{dataset}.json", {})
    return meta.get("rowsUpdatedAt")


# ---- ArcGIS feature services (Alameda County) ----------------------------------------------------------------------
ARCGIS_REFUSED = {401, 403, 498, 499}     # not allowed / token required: stop, never retried
ARCGIS_TRIES = 4


def arcgis_json(client, url, params, post=False, pause=time.sleep):
    """A query answered as JSON. ArcGIS reports most failures inside a 200 response ({"error": {"code": ...}}): a
    refusal stops at once, anything else is retried with growing pauses (the client already retried HTTP errors)."""
    for attempt in range(ARCGIS_TRIES):
        data = client.post_json(url, params) if post else client.get_json(url, params)
        error = data.get("error") if isinstance(data, dict) else None
        if not error:
            if not isinstance(data, dict):
                raise FetchError(f"unexpected ArcGIS response {str(data)[:200]}")
            return data
        code = error.get("code")
        if code in ARCGIS_REFUSED:
            raise FetchError(f"ArcGIS refused the query ({code}): {str(error.get('message'))[:200]}")
        if attempt + 1 < ARCGIS_TRIES:
            pause(min(60, 4 * 2 ** attempt))
    raise FetchError(f"ArcGIS query failed after {ARCGIS_TRIES} tries ({code}): {str(error.get('message'))[:200]}")


def arcgis_layer(client, service_url):
    """The one layer or table of a FeatureServer: {"url", "oid" (its object-id field), "types" ({field: esri type}),
    "edited" (when its data last changed, epoch ms, or None), "max" (rows per page)}."""
    service = arcgis_json(client, service_url, {"f": "json"})
    found = (service.get("layers") or []) + (service.get("tables") or [])
    if len(found) != 1:
        raise FetchError(f"{service_url}: expected one layer, found {len(found)}")
    url = f"{service_url}/{sql_int(found[0]['id'])}"
    meta = arcgis_json(client, url, {"f": "json"})
    fields = meta.get("fields") or []
    oid = meta.get("objectIdField") or next((f["name"] for f in fields if f.get("type") == "esriFieldTypeOID"), None)
    if not oid:
        raise FetchError(f"{url}: no object-id field")
    edited = (meta.get("editingInfo") or {}).get("dataLastEditDate") or (meta.get("editingInfo") or {}).get("lastEditDate")
    return {"url": url, "oid": oid, "types": {f["name"]: f.get("type") for f in fields}, "edited": edited,
            "max": min(2000, int(meta.get("maxRecordCount") or 1000))}


def arcgis_pages(client, layer, fields, where):
    """Every row's attributes for `where`, in object-id order, one page at a time (keyset paging: each page asks for
    ids above the last one seen, so rows added or removed meanwhile cannot shift a page)."""
    last, oid = -1, layer["oid"]
    while True:
        data = arcgis_json(client, f"{layer['url']}/query", {
            "where": f"({where}) AND {oid} > {sql_int(last)}", "outFields": f"{oid},{fields}", "orderByFields": f"{oid} ASC",
            "resultRecordCount": layer["max"], "returnGeometry": "false", "f": "json"})
        rows = [f.get("attributes") or {} for f in data.get("features") or []]
        if not rows:
            return
        yield from rows
        last = max(sql_int(r.get(oid)) for r in rows)
        if len(rows) < layer["max"] and not data.get("exceededTransferLimit"):
            return


def arcgis_post_rows(client, layer, fields, key, values, batch=1000):
    """Rows whose `key` is one of `values` (quoted text), `batch` values per POSTed query (a long list does not fit
    in a URL). A batch never exceeds a page, so each answer is complete."""
    values = list(values)
    size = max(1, min(batch, layer["max"]))
    for i in range(0, len(values), size):
        chunk = values[i:i + size]
        data = arcgis_json(client, f"{layer['url']}/query", {
            "where": f"{key} IN ({', '.join(sql_text(v) for v in chunk)})", "outFields": fields,
            "returnGeometry": "false", "resultRecordCount": layer["max"], "f": "json"}, post=True)
        if data.get("exceededTransferLimit"):
            raise FetchError(f"{layer['url']}: a batch of {len(chunk)} was cut short")
        for f in data.get("features") or []:
            yield f.get("attributes") or {}
