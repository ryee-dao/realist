"""Lot drawings for the New listings page: <city>/listing-lots.json. Standard library only.

    python3 -m engine.lot_drawings --output web/public/data --store store
    python3 -m engine.lot_drawings --city philadelphia --max-new 600     a backfill, one request a second
    python3 -m engine.lot_drawings --coverage                            the counts table; no page file written

For each card in <city>/listing-cards.json that has a position, the city's public parcel outlines within FETCH_M of
the point (the widest frame's corners) are fetched once, the home's parcel is the one containing the point (else the
nearest within HOME_NEAR_M), and a small drawing is kept: two SVG path strings ("home", "near") in a BOX of integer
units, north up, the listing point at the centre. The scale is chosen per listing: the first of HALF_HEIGHTS (metres
to the box's top edge, RADIUS_M widest) whose outlines, clipped to the box and simplified (Douglas-Peucker, slivers
under 2 units dropped, the tolerance raised up to MAX_TOLERANCE), fit the city's budget (budget_for: CITY_BYTES shared
by its cards, from MAX_BYTES to BUDGET_MAX); so every frame is full edge to edge. Paths use relative moves
("M660 480l12 0 0-40-12 0z"), a third the bytes of absolute ones.
Only where the closest scale still does not fit (dense row houses) are the neighbours furthest from the middle left
out. Condos share their building's lot.

Each drawing (or "no parcel here", asked again after RETRY_DAYS) is cached in <store>/listing-lots/<city>.json, with
the day it was fetched and the day its card was last seen; an entry is dropped KEEP_DAYS after its card goes (the
cache rides on the public data branch). At most MAX_NEW new ones a city a run, newest list date first, PAUSE_S before
each. The page file holds only the cards' ids, and leaves out the oldest list dates past FILE_MAX. A source that fails
or answers with something else stops that city's fetching for the run (one odd outline costs only its card); the
file is still written from the cache and nothing raises.

Coverage, measured 2026-12-14 on the 40 newest listings with a position per city (one request a second):

    city            home parcel   outlines within 150 m (after repeats removed), mean / most   answer, s
    philadelphia    40 of 40      320 / 558                                                     1.1
    nyc             40 of 40      131 / 265                                                     1.1
    chicago         40 of 40       79 / 189                                                     2.1
    san-francisco   40 of 40      103 / 248                                                     2.1
    alameda         40 of 40       93 / 160                                                     0.6
"""
import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from . import runlog
from .http import Client, FetchError, arcgis_json
from .listing_cards import read_json, write_json

RADIUS_M = 150
HOME_NEAR_M = 15
BOX = (1320, 960)
MAX_BYTES = 2700    # the smallest budget a drawing gets (3000 in the plan; Alameda's ~510 cards must stay under 1.5 MB)
CITY_BYTES = 1_350_000   # a city's drawings share this: budget_for(cards)
BUDGET_MAX = 6000
PAUSE_S = 1.0
MAX_NEW = 60
FILE = "listing-lots.json"

SLIVER = 2           # box units: a ring narrower than this either way is not drawn
TOLERANCE = 1.0      # box units: the first simplification; raised by STEP while the drawing is too large
STEP = 1.5
MAX_TOLERANCE = 6.0  # past this (0.6 px at the page's 132 by 96) straightening changes the look; far neighbours go instead
M_PER_DEG = 111_320
HALF_HEIGHTS = (150, 120, 95, 75, 60, 50, 40)   # metres from the point to the box's top edge, widest first; the first that fits
FETCH_M = math.ceil(math.hypot(RADIUS_M * BOX[0] / BOX[1], RADIUS_M))   # the widest box's corners: 255 m
ARCGIS_PAGES = 5
KEEP_DAYS = 30        # a cached drawing outlives its card by this long, no more (the cache is on the public data branch)
RETRY_DAYS = 14       # "no parcel here" is asked again after this long
FILE_MAX = 1_400_000  # bytes: past this, the oldest listings' drawings are left out of the page file (still cached)

Ring = list[tuple[float, float]]


# ---- sources ---------------------------------------------------------------------------------------------------------
def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _signed_area(ring):
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1])) / 2


def _clean(ring):
    """A ring as (lon, lat) floats with no closing repeat, or None when it is not a usable ring."""
    try:
        pts = [(float(p[0]), float(p[1])) for p in ring]
    except (TypeError, ValueError, IndexError):
        return None
    if pts and pts[0] == pts[-1]:
        pts = pts[:-1]
    ok = len(pts) >= 3 and all(math.isfinite(x) and math.isfinite(y) and -180 <= x <= 180 and -90 <= y <= 90 for x, y in pts)
    return pts if ok else None


def _unique(rings):
    """Rings with exact repeats removed (New York stacks one lot per condo unit on a building's footprint)."""
    seen, out = set(), []
    for r in rings:
        if r is None:
            continue
        key = frozenset((round(x, 7), round(y, 7)) for x, y in r)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _geojson_rings(geom):
    """Outer rings of a GeoJSON Polygon or MultiPolygon (holes are left out)."""
    if not isinstance(geom, dict):
        return []
    coords = geom.get("coordinates") or []
    polys = coords if geom.get("type") == "MultiPolygon" else [coords] if geom.get("type") == "Polygon" else []
    return [_clean(p[0]) for p in polys if isinstance(p, list) and p]


def _unexpected(payload):
    return FetchError(f"unexpected parcel answer {type(payload).__name__}")


@dataclass(frozen=True)
class Source:
    url: str
    kind: str            # "carto", "socrata" or "arcgis"
    table: str = ""      # carto table
    column: str = ""     # socrata geometry column
    where: str = ""      # socrata extra condition

    def fetch(self, client, lat, lon, radius_m) -> list[Ring]:
        lat, lon, radius_m = float(lat), float(lon), float(radius_m)
        if not all(map(math.isfinite, (lat, lon, radius_m))):
            raise FetchError("position is not a number")
        if self.kind == "carto":
            dlat, dlon = radius_m / M_PER_DEG, radius_m / (M_PER_DEG * math.cos(math.radians(lat)))
            point = f"ST_SetSRID(ST_MakePoint({lon:.7f},{lat:.7f}),4326)"
            q = (f"SELECT the_geom FROM {self.table} WHERE the_geom && ST_MakeEnvelope({lon - dlon:.7f},{lat - dlat:.7f},"
                 f"{lon + dlon:.7f},{lat + dlat:.7f},4326) AND ST_DWithin(the_geom::geography,{point}::geography,{radius_m:.0f})")
            payload = client.get_json(self.url, {"q": q, "format": "GeoJSON"})
        elif self.kind == "socrata":
            where = f"within_circle({self.column}, {lat:.7f}, {lon:.7f}, {radius_m:.0f})" + (f" AND {self.where}" if self.where else "")
            payload = client.get_json(self.url, {"$select": self.column, "$where": where, "$limit": 5000})
        else:
            rings = []
            for page in range(ARCGIS_PAGES):   # a condo block in Manhattan can pass one page at FETCH_M
                payload = arcgis_json(client, f"{self.url}/query", {
                    "geometry": f"{lon:.7f},{lat:.7f}", "geometryType": "esriGeometryPoint", "inSR": 4326,
                    "spatialRel": "esriSpatialRelIntersects", "distance": f"{radius_m:.0f}", "units": "esriSRUnit_Meter",
                    "outFields": "OBJECTID", "orderByFields": "OBJECTID", "returnGeometry": "true", "outSR": 4326,
                    "geometryPrecision": 7, "resultOffset": page * 2000, "resultRecordCount": 2000, "f": "json"})
                rings += self.parse(payload)
                if not payload.get("exceededTransferLimit"):
                    break
            return _unique(rings)
        return self.parse(payload)

    def parse(self, payload) -> list[Ring]:
        """Outer rings as (lon, lat) from one answer; FetchError when the answer is not the expected kind."""
        if self.kind == "carto":
            if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
                raise _unexpected(payload)
            return _unique(r for f in payload["features"] if isinstance(f, dict) for r in _geojson_rings(f.get("geometry")))
        if self.kind == "socrata":
            if not isinstance(payload, list):
                raise _unexpected(payload)
            return _unique(r for row in payload if isinstance(row, dict) for r in _geojson_rings(row.get(self.column)))
        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            raise _unexpected(payload)
        rings = []
        for f in payload["features"]:
            for ring in ((f or {}).get("geometry") or {}).get("rings") or []:
                pts = _clean(ring)
                if pts and _signed_area(pts) < 0:      # ArcGIS outer rings run clockwise; holes counter-clockwise
                    rings.append(pts)
        return _unique(rings)


SOURCES: dict[str, Source] = {
    "philadelphia": Source("https://phl.carto.com/api/v2/sql", "carto", table="pwd_parcels"),
    "nyc": Source("https://services5.arcgis.com/GfwWNkhOj9bNBqoJ/arcgis/rest/services/MAPPLUTO/FeatureServer/0", "arcgis"),
    "chicago": Source("https://datacatalog.cookcountyil.gov/resource/77tz-riq7.json", "socrata", column="the_geom"),
    "san-francisco": Source("https://data.sf.gov/resource/acdm-wktn.json", "socrata", column="shape", where="active = true"),
    "alameda": Source("https://services5.arcgis.com/ROBnTHSNjoZ2Wm1P/arcgis/rest/services/Parcels/FeatureServer/0", "arcgis"),
}


# ---- geometry ----------------------------------------------------------------------------------------------------
def _metres(rings, lat, lon):
    """Rings in metres east and north of the point (a local flat projection)."""
    kx = M_PER_DEG * math.cos(math.radians(lat))
    return [[((x - lon) * kx, (y - lat) * M_PER_DEG) for x, y in r] for r in rings]


def _inside(ring, x, y):
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _edge_distance(ring, x, y):
    best = math.inf
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        dx, dy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        best = min(best, math.hypot(x1 + t * dx - x, y1 + t * dy - y))
    return best


def home_parcel(rings, lat, lon) -> int | None:
    """Index of the ring holding the point (the smallest, if several do), else of the nearest ring edge within
    HOME_NEAR_M, else None (the point is in a street or a park)."""
    flat = _metres(rings, lat, lon)
    holding = [i for i, r in enumerate(flat) if _inside(r, 0.0, 0.0)]
    if holding:
        return min(holding, key=lambda i: abs(_signed_area(flat[i])))
    near = [(_edge_distance(r, 0.0, 0.0), i) for i, r in enumerate(flat)]
    d, i = min(near, default=(math.inf, None))
    return i if d <= HOME_NEAR_M else None


def _clip(ring, w, h):
    """Sutherland-Hodgman: the ring cut to the box [0, w] x [0, h]."""
    for inside, cross in (
            (lambda p: p[0] >= 0, lambda a, b: (0.0, a[1] + (b[1] - a[1]) * (0 - a[0]) / (b[0] - a[0]))),
            (lambda p: p[0] <= w, lambda a, b: (w, a[1] + (b[1] - a[1]) * (w - a[0]) / (b[0] - a[0]))),
            (lambda p: p[1] >= 0, lambda a, b: (a[0] + (b[0] - a[0]) * (0 - a[1]) / (b[1] - a[1]), 0.0)),
            (lambda p: p[1] <= h, lambda a, b: (a[0] + (b[0] - a[0]) * (h - a[1]) / (b[1] - a[1]), h))):
        out = []
        for a, b in zip(ring[-1:] + ring[:-1], ring):
            if inside(b):
                if not inside(a):
                    out.append(cross(a, b))
                out.append(b)
            elif inside(a):
                out.append(cross(a, b))
        ring = out
        if not ring:
            break
    return ring


def _line_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy)
    return math.hypot(p[0] - a[0], p[1] - a[1]) if n == 0 else abs(dx * (a[1] - p[1]) - dy * (a[0] - p[0])) / n


def _dp(points, tol):
    """Douglas-Peucker on an open chain (iterative: a parcel can have thousands of points)."""
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        best, k = 0.0, None
        for m in range(i + 1, j):
            d = _line_distance(points[m], points[i], points[j])
            if d > best:
                best, k = d, m
        if k is not None and best > tol:
            keep.add(k)
            stack += [(i, k), (k, j)]
    return [points[m] for m in sorted(keep)]


def _ring_path(ring, tol, keep):
    """One closed ring as "M x y L ... Z", or None when it collapses or is a sliver (never None when `keep`)."""
    if len(ring) < 3:
        return None
    far = max(range(len(ring)), key=lambda m: math.dist(ring[0], ring[m]))
    pts = _dp(ring[:far + 1], tol)[:-1] + _dp(ring[far:] + ring[:1], tol)[:-1]
    if keep and len(pts) < 3:      # the home is always drawn: its two ends and the point furthest from them
        third = max(ring, key=lambda p: _line_distance(p, ring[0], ring[far]))
        pts = [ring[0], ring[far], third]
    out = []
    for x, y in pts:
        p = (round(x), round(y))
        if not out or out[-1] != p:
            out.append(p)
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    xs, ys = [p[0] for p in out], [p[1] for p in out]
    if not keep and (len(out) < 3 or max(xs) - min(xs) < SLIVER or max(ys) - min(ys) < SLIVER):
        return None
    if len(out) < 3:
        return None
    return _relative(out)


def _relative(points):
    """A closed ring as SVG path data with relative moves: "M660 480l12 0 0-40-12 0z" (each step a few units, so a
    third the bytes of absolute coordinates). A minus sign needs no space before it."""
    text = [f"M{points[0][0]} {points[0][1]}l"]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        for i, n in enumerate((x1 - x0, y1 - y0)):
            text.append(f"{n}" if n < 0 or (i == 0 and len(text) == 1) else f" {n}")
    return "".join(text) + "z"


def _render(flat, home, half_height, budget):
    """Home path and neighbour paths (nearest the middle first) at one scale, the tolerance raised up to MAX_TOLERANCE
    while they pass the budget."""
    w, h = BOX
    scale = h / 2 / half_height
    home_ring, near = [], []
    for i, r in enumerate(flat):
        c = _clip([(w / 2 + x * scale, h / 2 - y * scale) for x, y in r], w, h)
        if i == home:
            home_ring = c
        elif c:
            # how far from the middle, in shares of the box's own width and height: dropping the largest first keeps
            # a box-shaped neighbourhood
            near.append((min(max(abs(x - w / 2) / w, abs(y - h / 2) / h) for x, y in c), c))
    near = [c for _, c in sorted(near, key=lambda t: t[0])]
    tol = TOLERANCE
    while True:
        home_path = _ring_path(home_ring, tol, keep=True) or ""
        paths = [p for p in (_ring_path(c, tol, keep=False) for c in near) if p]
        if len(home_path) + sum(map(len, paths)) <= budget or tol >= MAX_TOLERANCE:
            return home_path, paths
        tol = min(MAX_TOLERANCE, tol * STEP)


def budget_for(cards):
    """Bytes a drawing may take in a city with `cards` listings: CITY_BYTES shared out, within MAX_BYTES to BUDGET_MAX."""
    return max(MAX_BYTES, min(BUDGET_MAX, CITY_BYTES // max(1, cards)))


def _draw(rings, home, lat, lon, budget):
    """(drawing, half-height chosen, whether neighbours were left out); see draw."""
    if home is None:
        return None, None, False
    flat = _metres(rings, lat, lon)
    for half_height in HALF_HEIGHTS:
        home_path, paths = _render(flat, home, half_height, budget)
        if len(home_path) + sum(map(len, paths)) <= budget:
            break
    if not home_path or len(home_path) > budget:
        return None, half_height, False
    room, used, kept = budget - len(home_path), 0, []
    for p in paths:
        if used + len(p) > room:
            break
        kept.append(p)
        used += len(p)
    return {"home": home_path, "near": "".join(kept)}, half_height, len(kept) < len(paths)


def draw(rings, home, lat, lon, budget=MAX_BYTES) -> dict | None:
    """The drawing {"home": path, "near": paths} for the parcel `home` among `rings`, or None when there is no home.
    The scale is the widest of HALF_HEIGHTS whose drawing fits the budget (bytes), so every frame is full edge to
    edge; where even the closest does not fit, the neighbours furthest from the middle are left out."""
    return _draw(rings, home, lat, lon, budget)[0]


# ---- the pipeline --------------------------------------------------------------------------------------------------
def cache_path(store, city) -> Path:
    return Path(store, "listing-lots", f"{city}.json")


def _why(exc):
    """The class and run log code only: a message can quote a request URL or an address."""
    return f"{type(exc).__name__}, {runlog.code(*runlog.classify(exc))}"


def _drawing(v):
    return v if isinstance(v, dict) and isinstance(v.get("home"), str) and isinstance(v.get("near"), str) else None


def _cached(path):
    lots = (read_json(path) or {}).get("lots")
    return {k: e for k, e in lots.items() if isinstance(e, dict) and "lot" in e} if isinstance(lots, dict) else {}


def _position(card):
    lat, lon = _num(card.get("lat")), _num(card.get("lon"))
    return (lat, lon) if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _days_before(today, days):
    return (date.fromisoformat(today) - timedelta(days=days)).isoformat()


def _list_date(card):
    return str(card.get("date") or card.get("firstSeen") or "")


def _page_lots(city, cards, cache, log):
    """{id: drawing} for the cards with one, the oldest list dates left out while the file would pass FILE_MAX."""
    lots = {c["id"]: d for c in cards if c["id"] in cache for d in [_drawing(cache[c["id"]]["lot"])] if d}
    size = len(json.dumps(lots, separators=(",", ":")))
    left = 0
    for c in sorted((c for c in cards if c["id"] in lots), key=_list_date):
        if size <= FILE_MAX - 200:     # room for the file's other fields
            break
        size -= len(json.dumps({c["id"]: lots.pop(c["id"])}, separators=(",", ":"))) - 1
        left += 1
    if left:
        log(f"{city}: {FILE} would pass {FILE_MAX:,} bytes; the {left} oldest listings are left out (still cached)")
    return lots


def refresh_city(root, city, store_dir="store", client=None, log=print, max_new=MAX_NEW, pause=time.sleep,
                 publish=True, today=None) -> dict | None:
    source = SOURCES.get(city)
    cards_doc = read_json(Path(root) / city / "listing-cards.json")
    if source is None or cards_doc is None or not isinstance(cards_doc.get("cards"), list):
        return None
    today = today or date.today().isoformat()
    retry_before = _days_before(today, RETRY_DAYS)
    cards = [c for c in cards_doc["cards"] if isinstance(c, dict) and isinstance(c.get("id"), str)]
    path = cache_path(store_dir, city)
    cache = _cached(path)
    counts = {"cards": len(cards), "drawn": 0, "noPosition": 0, "noParcel": 0, "waiting": 0}
    fetched, failed, budget = 0, False, budget_for(len(cards))
    for card in sorted(cards, key=_list_date, reverse=True):
        entry = cache.get(card["id"])
        if entry is not None:
            entry["at"] = today                     # last seen on a card
        pos = _position(card)
        if pos is None:
            counts["noPosition"] += 1
            continue
        stale = entry is not None and entry["lot"] is None and str(entry.get("fetched") or "") < retry_before
        if entry is None or stale:
            if failed or fetched >= max_new:
                counts["waiting" if entry is None else "noParcel"] += 1
                continue
            pause(PAUSE_S)
            fetched += 1
            try:
                client = client or Client(retries=3, timeout=60, log=lambda *_: None)
                rings = source.fetch(client, pos[0], pos[1], FETCH_M)
            except Exception as exc:   # noqa: BLE001  a source that fails only delays drawings
                log(f"{city}: lot drawings wait for the next run ({_why(exc)})")
                failed = True
                counts["waiting" if entry is None else "noParcel"] += 1
                continue
            try:
                lot = draw(rings, home_parcel(rings, *pos), *pos, budget=budget)
            except Exception as exc:   # noqa: BLE001  one odd outline costs that card its drawing, not the run
                log(f"{city}: one lot not drawn ({_why(exc)})")
                lot = None
            cache[card["id"]] = {"lot": lot, "at": today, "fetched": today}
            if fetched % 20 == 0:
                write_json(path, {"city": city, "lots": cache})
        counts["drawn" if _drawing(cache[card["id"]]["lot"]) else "noParcel"] += 1
    ids, keep_after = {c["id"] for c in cards}, _days_before(today, KEEP_DAYS)
    cache = {k: e for k, e in cache.items() if k in ids or str(e.get("at") or "") >= keep_after}
    write_json(path, {"city": city, "lots": cache})
    if publish:
        lots = _page_lots(city, cards, cache, log)
        write_json(Path(root) / city / FILE, {"city": city, "asOf": today, "box": list(BOX),
                                              "lots": {k: {"home": v["home"], "near": v["near"]} for k, v in lots.items()}})
        log(f"{city}: {FILE}, {counts['drawn']} of {counts['cards']} drawn ({counts['noPosition']} no position, "
            f"{counts['noParcel']} no parcel, {counts['waiting']} waiting)")
    return counts


def refresh(root, cities=tuple(SOURCES), store_dir="store", client=None, log=print, max_new=MAX_NEW,
            pause=time.sleep, publish=True) -> dict:
    """Fetch the missing drawings and write each city's listing-lots.json. Never raises: drawings are extras.
    Without the store folder (the Listings workflow's bare cards) nothing is fetched: the cache could not be kept."""
    out = {}
    if not os.path.isdir(store_dir):
        log(f"lot drawings skipped: no store folder {store_dir}")
        return out
    for city in cities:
        try:
            counts = refresh_city(root, city, store_dir, client, log, max_new, pause, publish)
        except Exception as exc:   # noqa: BLE001  the cards publish without drawings
            log(f"{city}: lot drawings not built ({_why(exc)})")
            continue
        if counts is not None:
            out[city] = counts
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--output", type=Path, default=Path("web/public/data"))
    parser.add_argument("--store", default="store")
    parser.add_argument("--city", choices=sorted(SOURCES))
    parser.add_argument("--max-new", type=int, default=MAX_NEW, help="new drawings a city this run")
    parser.add_argument("--coverage", action="store_true", help="print the counts table; write only the cache")
    args = parser.parse_args(argv)
    counts = refresh(args.output, [args.city] if args.city else tuple(SOURCES), args.store, max_new=args.max_new,
                     publish=not args.coverage)
    if args.coverage:
        print(f"{'city':<14} {'cards':>6} {'drawn':>6} {'noPosition':>10} {'noParcel':>9} {'waiting':>8} {'share':>6}")
        for city, c in counts.items():
            tried = c["drawn"] + c["noParcel"]
            share = f"{100 * c['drawn'] / tried:.0f}%" if tried else "-"
            print(f"{city:<14} {c['cards']:>6} {c['drawn']:>6} {c['noPosition']:>10} {c['noParcel']:>9} {c['waiting']:>8} {share:>6}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
