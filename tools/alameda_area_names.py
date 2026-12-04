#!/usr/bin/env python3
"""Name Alameda County's ZIP-code areas without their ZIP code: by neighbourhood from the cities' own neighbourhood
outlines, else by town, compass point or town edge (label_areas).

    python3 tools/alameda_area_names.py            # fetch the outlines (cached under store/_lookups), write the names
    python3 tools/alameda_area_names.py --dry-run  # print the shares and names, write nothing

The county's areas stay ZIP codes (engine/sources/alameda.py AREA_DOC); this only chooses each one's label. A name must
describe the area, not where its sales cluster, so the weight is the area's RESIDENTIAL LAND, not its sales:
  * the homes known: every residential parcel the store holds with a location, each counted once however often it
    sold (recorded sales and tax-roll rows, 2019 on; the store keeps only home use codes). The county's full parcel
    list is not held (store/_lookups/alameda_parcels.csv.gz is the sold parcels only), so parcels are not weighted
    one each: a busy condo block or a fast-turnover street would still outweigh a quiet one;
  * instead the town is cut into cells of about one city block (CELL degrees of latitude, the same length east-west),
    and every cell holding at least one known home counts as one unit of residential land, split evenly among the
    parcels in it. Over seven years nearly every residential block has seen a sale, so the occupied cells trace where
    people live; parks, campus, industry and water hold no home and weigh nothing.
Each parcel is placed in the town's neighbourhood outline (OUTLINES) it falls in; a neighbourhood's share of an area
(town + ZIP code) is its cells' weight over the area's whole weight (land outside every outline included):
  * one neighbourhood holds at least ONE_SHARE: its name ("Rockridge");
  * else the two largest hold at least TWO_SHARE together and the second at least SECOND_MIN: both ("Bushrod &
    Temescal"), at most two;
  * else no majority name: label_areas names it by its two largest neighbourhoods still unused instead.
Names are unique across the county: where a neighbourhood is named on more than one area, only the area holding the
most of that neighbourhood's residential land keeps it (a sliver of a ZIP code that crosses into Claremont must not
take Claremont from the area that is Claremont); every other claimant, and both on an exact tie, falls back to
label_areas. Losing one part of a two-part name loses the whole name (a single remaining part already failed ONE_SHARE).
No shown name holds a ZIP code (owner decision 2026-12-04): every area left without a majority name is named by
label_areas (its largest unused neighbourhoods; a town's only area by the town; a town without outlines by compass
point; a sliver by its town's edge). The site shows the ZIP code beside the name.
Before shares are taken, an "Upper X" or "Lower X" outline counts as "X" where the layer also has an "X" (Oakland's Upper
Rockridge and Rockridge are one Rockridge), and the source's misspellings are corrected (SPELLING). The town is added
on the site ("Rockridge · Oakland"). Written to engine/sources/alameda_names.json with every share and the weighting
basis, so the choice can be checked; the engine only reads that file (the outlines are not needed at build time, and
this tool runs offline once the outlines are cached).
"""
import argparse
import datetime as dt
import json
import math
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.geo import Locator  # noqa: E402
from engine.http import Client  # noqa: E402
from engine.robots import obey_robots  # noqa: E402
from engine.schema import to_float  # noqa: E402
from engine.sources import alameda  # noqa: E402
from engine.store import Store  # noqa: E402

ONE_SHARE = 0.5
TWO_SHARE = 0.5                 # the name(s) must cover at least half the area's residential land
SECOND_MIN = 0.15
CELL = 0.001                    # cell height in degrees of latitude: about 110 m, one city block
LON_CELL = CELL / math.cos(math.radians(37.7))     # the same length east-west at the county's latitude
BASIS = ("share of the area's residential land: cells of about 110 m holding at least one residential parcel held "
         "(sold or revalued 2019 on), each cell split evenly among its parcels")
SPELLING = {"Berekley Hills": "Berkeley Hills"}     # Berkeley's layer spells it so
OUT = ROOT / "engine" / "sources" / "alameda_names.json"

# city -> the outline layer its areas are named from. Licences as the publisher states them ("" = none stated).
OUTLINES = {
    "Oakland": {"url": "https://data.oaklandca.gov/resource/sb4q-6bkc.geojson", "query": {"$limit": 1000}, "name": "neighbhd",
                "publisher": "City of Oakland (Oakland open data)", "page": "https://data.oaklandca.gov/d/sb4q-6bkc",
                "licence": ""},
    "Berkeley": {"url": "https://services1.arcgis.com/IYiCpZoSIq9lAxi8/arcgis/rest/services/Neighborhoods/FeatureServer/8/query",
                 "name": "Name", "publisher": "City of Berkeley, Office of Economic Development (ArcGIS Online)",
                 "page": "https://www.arcgis.com/home/item.html?id=2fc0cbb3524c4814b54d00725f5278db", "licence": ""},
    # the city's eleven community plan areas (Centerville, Irvington, Mission San Jose...): the names residents use; the
    # 32-piece neighbourhood layer is numbered, not named
    "Fremont": {"url": "https://services2.arcgis.com/AVso4yDITKsybTJg/arcgis/rest/services/Community_Plan_Areas/FeatureServer/0/query",
                "name": "PLANNING_AREA", "publisher": "City of Fremont, GIS Division (ArcGIS Online)",
                "page": "https://services2.arcgis.com/AVso4yDITKsybTJg/arcgis/rest/services/Community_Plan_Areas/FeatureServer",
                "licence": "City of Fremont Open Data"},
    "Hayward": {"url": "https://services3.arcgis.com/VRO5V8PH7DzSE6AU/arcgis/rest/services/City_Council_Adopted_Neighborhoods/FeatureServer/0/query",
                "name": "NHOOD_NAME", "publisher": "City of Hayward (ArcGIS Online)",
                "page": "https://services3.arcgis.com/VRO5V8PH7DzSE6AU/arcgis/rest/services/City_Council_Adopted_Neighborhoods/FeatureServer",
                "licence": "For Public Use"},
    "San Leandro": {"url": "https://services.arcgis.com/nFaSPZoTjS78xXjw/arcgis/rest/services/Neighborhoods/FeatureServer/0/query",
                    "name": "Name", "publisher": "City of San Leandro (ArcGIS Online)",
                    "page": "https://www.arcgis.com/home/item.html?id=02e5edcbcabf47528db42e4cca5ce0e6", "licence": ""},
}
ARCGIS_QUERY = {"where": "1=1", "outSR": "4326", "f": "geojson", "returnGeometry": "true"}
PACE = 1.0
# This tool's own exception to "an unreadable robots.txt means stay away" (engine/robots.py): these ArcGIS Online hosts
# answer robots.txt with 403, so the cities' published outlines may be read, but only in each city's own organisation
# folder (owners checked against ArcGIS Online's portal and item records, 2026-12-03). Not on the engine's list.
NAMING_DATA_HOSTS = {
    "services1.arcgis.com": {"/IYiCpZoSIq9lAxi8/": "City of Berkeley data (ArcGIS Online)"},
    "services2.arcgis.com": {"/AVso4yDITKsybTJg/": "City of Fremont data (ArcGIS Online)"},
    "services3.arcgis.com": {"/VRO5V8PH7DzSE6AU/": "City of Hayward data (ArcGIS Online)"},
    "services.arcgis.com": {"/nFaSPZoTjS78xXjw/": "City of San Leandro data (ArcGIS Online)"},
}


def outline_path(store, city):
    return os.path.join(store.root, "_lookups", f"alameda_names_{city.lower().replace(' ', '_')}.geojson")


def fetch_outlines(store, client, log=print):
    """Each city's outline file, downloaded once (kept beside the store's other lookups)."""
    for city, spec in OUTLINES.items():
        path = outline_path(store, city)
        if os.path.exists(path):
            continue
        host = spec["url"].split("/")[2]
        obey_robots(client, host, ["/" + spec["url"].split("/", 3)[3]], alameda.ROBOTS_AGENT, PACE, log=log,
                    exceptions=NAMING_DATA_HOSTS)
        params = spec.get("query") or {**ARCGIS_QUERY, "outFields": spec["name"]}
        data = client.get_json(spec["url"], params)
        if not data.get("features"):
            raise RuntimeError(f"{city}: no outlines returned")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        log(f"{city}: {len(data['features'])} outlines")


def area_points(store):
    """{area key name ("Oakland 94618"): [(lat, lon), ...]}: every residential parcel held with a location, ONCE
    (however many times it sold), placed by its newest row."""
    seen, out = set(), defaultdict(list)
    for r in store.iter_rows("alameda"):
        lat, lon = to_float(r["lat"]), to_float(r["lon"])
        parcel = r.get("parcel") or r["id"]
        if lat is None or lon is None or parcel in seen:
            continue
        seen.add(parcel)
        key = alameda.area_of({"key": f"{r['area']}|{r['group']}"})
        if key:
            out[key.split("|")[0]].append((lat, lon))
    return out


def cell_of(lat, lon):
    return round(lat / CELL), round(lon / LON_CELL)


def land_weights(points):
    """{area: [weight per point]}: each occupied cell of a town weighs 1, split evenly among the parcels in it."""
    count = Counter((city_of(a), cell_of(la, lo)) for a, pts in points.items() for la, lo in pts)
    return {a: [1 / count[(city_of(a), cell_of(la, lo))] for la, lo in pts] for a, pts in points.items()}


def city_of(area):
    """"Oakland 94618" -> "Oakland"; "Piedmont" -> "Piedmont"."""
    head, _, tail = area.rpartition(" ")
    return head if tail.isdigit() and len(tail) == 5 else area


def choose(shares):
    """[(name, share 0-1), ...] largest first -> the label parts, or [] for the plain label."""
    if not shares:
        return []
    if shares[0][1] >= ONE_SHARE:
        return [shares[0][0]]
    if len(shares) > 1 and shares[0][1] + shares[1][1] >= TWO_SHARE and shares[1][1] >= SECOND_MIN:
        return [shares[0][0], shares[1][0]]
    return []


def merged(name, names):
    """An outline's name as counted: "Upper Rockridge" -> "Rockridge" where the layer has a "Rockridge" too."""
    name = SPELLING.get(name.strip(), name.strip())
    for prefix in ("Upper ", "Lower "):
        if name.startswith(prefix) and name[len(prefix):] in names:
            return name[len(prefix):]
    return name


def unique(chosen):
    """{area: (parts, {neighbourhood: weight})} -> {area: parts or []}: a neighbourhood named on several areas stays
    only on the one holding most of its residential land; the others (all of them on an exact tie) lose their name."""
    claims = defaultdict(list)
    for area, (parts, weight) in chosen.items():
        for part in parts:
            claims[part].append((weight[part], area))
    winner = {}
    for part, held in claims.items():
        held.sort(reverse=True)
        winner[part] = held[0][1] if len(held) == 1 or held[0][0] > held[1][0] else None
    return {a: parts if all(winner[p] == a for p in parts) else [] for a, (parts, _) in chosen.items()}


def neighbourhood_hits(points, locators, weights):
    """{area in a town with outlines: Counter({neighbourhood ("" = outside every outline): residential land})}."""
    out = {}
    for area, pts in sorted(points.items()):
        loc = locators.get(city_of(area))
        if loc is None or not pts:
            continue
        names = {SPELLING.get(s[5].strip(), s[5].strip()) for s in loc.shapes}
        hits = Counter()
        for (la, lo), w in zip(pts, weights[area]):
            hits[merged(loc.find(la, lo) or "", names)] += w
        out[area] = hits
    return out


def ranked(hits):
    """[(neighbourhood, share 0-1), ...] largest first, land outside every outline left out."""
    total = sum(hits.values())
    return sorted(((k, v / total) for k, v in hits.items() if k), key=lambda kv: (-kv[1], kv[0]))


def name_areas(points, locators, weights=None):
    """The majority rule alone: {area: {"name": neighbourhood label or None, "parts": [[neighbourhood, % of residential
    land], ...] (top three), "outside": % outside every outline, "located": parcels, "clash": True where a repeated
    name was dropped}}. `weights` ({area: [weight per point]}) defaults to land_weights(points)."""
    weights = weights or land_weights(points)
    chosen, out = {}, {}
    for area, hits in neighbourhood_hits(points, locators, weights).items():
        total = sum(hits.values())
        shares = ranked(hits)
        chosen[area] = (choose(shares), hits)
        out[area] = {"name": None, "parts": [[k, round(v * 100)] for k, v in shares[:3]],
                     "outside": round(hits.get("", 0) / total * 100), "located": len(points[area])}
    kept = unique(chosen)
    for area, v in out.items():
        v["name"] = " & ".join(kept[area]) or None
        if chosen[area][0] and not kept[area]:
            v["clash"] = True
    return out


# ---- every other area: no shown name may hold a ZIP code (owner decision 2026-12-04) --------------------------------
SLIVER = 0.05           # an area holding under 5% of its town's residential land is an edge sliver of the town
MIN_PART = 0.05         # a neighbourhood under 5% of an area is never used to name it
COMPASS = ["North", "Northeast", "East", "Southeast", "South", "Southwest", "West", "Northwest"]
KM_LAT = 111.0
KM_LON = 111.0 * math.cos(math.radians(37.7))


SHOWN_SPELLING = {"Upper Diamond": "Upper Dimond"}     # Oakland's layer spells it so; the district is the Dimond


def clean(name):
    """A source name as shown: "Northgate/Waverly" -> "Northgate-Waverly", "Upper Diamond" -> "Upper Dimond" (shown
    only: shares are still counted under the layer's own spelling, so Upper Dimond is not merged into Dimond)."""
    return SHOWN_SPELLING.get(name, name).replace(" / ", "-").replace("/", "-")


def centroid(pts, weights):
    total = sum(weights)
    return (sum(la * w for (la, _), w in zip(pts, weights)) / total,
            sum(lo * w for (_, lo), w in zip(pts, weights)) / total)


def bearing(a, b):
    """The compass point (8) of b seen from a ((lat, lon) pairs)."""
    dy, dx = (b[0] - a[0]) * KM_LAT, (b[1] - a[1]) * KM_LON
    return COMPASS[round(math.degrees(math.atan2(dx, dy)) % 360 / 45) % 8]


def compass_labels(town, centres):
    """{area: label} for a town's main areas, from their centres alone: one area is the town; two are told apart by
    the compass point (of 8) between them ("North Livermore", "South Livermore"); three are put in order along the
    axis (north-south or east-west) their centres spread furthest on ("West / Central / East Castro Valley")."""
    areas = sorted(centres)
    if len(areas) == 1:
        return {areas[0]: town}
    if len(areas) == 2:
        a, b = areas
        ahead = bearing(centres[a], centres[b])
        behind = COMPASS[(COMPASS.index(ahead) + 4) % 8]
        return {a: f"{behind} {town}", b: f"{ahead} {town}"}
    if len(areas) == 3:
        ns = max(c[0] for c in centres.values()) - min(c[0] for c in centres.values())
        ew = max(c[1] for c in centres.values()) - min(c[1] for c in centres.values())
        if ns * KM_LAT >= ew * KM_LON:
            order, words = sorted(areas, key=lambda a: -centres[a][0]), ("North", "Central", "South")
        else:
            order, words = sorted(areas, key=lambda a: centres[a][1]), ("West", "Central", "East")
        return {a: f"{w} {town}" for a, w in zip(order, words)}
    raise ValueError(f"{town}: {len(areas)} areas with no neighbourhood outlines; extend the compass rule")


def edge_labels(town, centre, slivers):
    """{area: label} for a town's edge slivers, by the compass point of each seen from the town's main centre
    ("Southeast edge of Castro Valley"); where two share a point, the farther is the "Far" one."""
    out, by_point = {}, defaultdict(list)
    for area, c in slivers.items():
        far = math.hypot((c[0] - centre[0]) * KM_LAT, (c[1] - centre[1]) * KM_LON)
        by_point[bearing(centre, c)].append((far, area))
    for point, held in by_point.items():
        if len(held) > 2:
            raise ValueError(f"{town}: three edge slivers to the {point.lower()}; extend the edge rule")
        for i, (_, area) in enumerate(sorted(held)):
            out[area] = f"{'Far ' + point.lower() if i else point} edge of {town}"
    return out


def label_areas(points, locators, weights=None):
    """Every area's shown name, none holding a ZIP code. {area: {"label": shown name, "rule": which rule chose it,
    "named": [neighbourhoods in the name], "parts": [[neighbourhood, %], ...], "outside": %, "located": parcels}}.
    Towns with neighbourhood outlines (OUTLINES):
      * "majority": the majority rule above (name_areas) names it; those names are kept as they are;
      * "largest": else its largest neighbourhoods by share of its residential land, two at most ("Montclair &
        Piedmont Pines"). A neighbourhood names one area only, county-wide: every name the majority rule kept is
        taken first, then the rest go, largest holding of residential land first, to the area holding them, each
        area taking its two largest still unused (so an area may be named by its third or fourth neighbourhood).
        A neighbourhood under MIN_PART of the area is never used, nor one named like a town of the county (Oakland's
        "Fremont") unless the area has nothing else;
      * "edge": an area left with no neighbourhood at all (slivers of a few parcels) is named as below.
    Towns without outlines, from the centres of their areas' residential land (compass_labels): "town" for a town's
    only area ("Dublin"), "compass" for two or three ("North Livermore"), "edge" for slivers under SLIVER of the
    town's residential land ("Southeast edge of Castro Valley", edge_labels). Neighbourhood names get the town
    added ("Rockridge · Oakland"). Raises if two areas would share a shown name."""
    weights = weights or land_weights(points)
    majority = name_areas(points, locators, weights)
    hits = neighbourhood_hits(points, locators, weights)
    towns = {city_of(a) for a in points} | set(alameda.TOWNS) | alameda.WHOLE
    out, named = {}, {}
    for area, v in majority.items():
        if v["name"]:
            named[area] = v["name"].split(" & ")
    used = {p for parts in named.values() for p in parts}
    left = [a for a in hits if a not in named]
    pairs = sorted(((w, area, nb) for area in left for nb, w in hits[area].items()
                    if nb and w / sum(hits[area].values()) >= MIN_PART), key=lambda t: (-t[0], t[1], t[2]))
    for avoid_towns in (True, False):
        for w, area, nb in pairs:
            if nb in used or len(named.get(area, [])) >= 2 or (avoid_towns and nb in towns):
                continue
            if not avoid_towns and named.get(area):
                continue
            named.setdefault(area, []).append(nb)
            used.add(nb)
    centres = {a: centroid(points[a], weights[a]) for a in points if points[a]}
    land = {a: sum(weights[a]) for a in points}
    by_town = defaultdict(list)
    for a in sorted(centres):
        by_town[city_of(a)].append(a)
    labels = {}
    for town, areas in by_town.items():
        town_land = sum(land[a] for a in areas)
        if town in OUTLINES:
            main = [a for a in areas if named.get(a)]
            edges = [a for a in areas if not named.get(a)]
            for a in main:
                share = dict(ranked(hits[a]))
                parts = sorted(named[a], key=lambda nb: (-share[nb], nb))
                named[a] = parts
                labels[a] = (" & ".join(clean(p) for p in parts) + f" · {town}",
                             "majority" if majority[a]["name"] else "largest")
        else:
            main = [a for a in areas if land[a] >= SLIVER * town_land]
            edges = [a for a in areas if a not in main]
            for a, label in compass_labels(town, {a: centres[a] for a in main}).items():
                labels[a] = (label, "town" if label == town else "compass")
        if edges:
            pool = main or areas
            mid = centroid([centres[a] for a in pool], [land[a] for a in pool])
            for a, label in edge_labels(town, mid, {a: centres[a] for a in edges}).items():
                labels[a] = (label, "edge")
    for area in sorted(labels):
        label, rule = labels[area]
        entry = {"label": label, "rule": rule}
        if area in hits:
            share = ranked(hits[area])
            top = [k for k, _ in share[:3]] + [nb for nb in named.get(area, []) if nb not in [k for k, _ in share[:3]]]
            pct = dict(share)
            entry.update(named=[clean(nb) for nb in named.get(area, [])],
                         parts=[[clean(k), round(pct[k] * 100)] for k in top],
                         outside=majority[area]["outside"])
        entry["located"] = len(points[area])
        out[area] = entry
    shown = [v["label"] for v in out.values()]
    if len(set(shown)) != len(shown):
        twice = sorted(k for k, n in Counter(shown).items() if n > 1)
        raise ValueError("two areas share a shown name: " + ", ".join(twice))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--store", default=str(ROOT / "store"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    store = Store(args.store)
    fetch_outlines(store, Client(min_interval=PACE))
    locators = {city: Locator(outline_path(store, city), spec["name"]) for city, spec in OUTLINES.items()}
    names = label_areas(area_points(store), locators)
    for a, v in names.items():
        print(f"{a:22} {v['label']:46} {v['rule']:9} " + ", ".join(f"{k} {s}%" for k, s in v.get("parts", []))
              + (f"  outside {v['outside']}%" if "outside" in v else "") + f"  n={v['located']}")
    if args.dry_run:
        return
    doc = {"generated": dt.date.today().isoformat(),
           "rule": {"oneShare": ONE_SHARE, "twoShare": TWO_SHARE, "secondMin": SECOND_MIN, "cellDegrees": CELL,
                    "unique": "county-wide; the area holding most of the neighbourhood's residential land keeps it",
                    "largest": "no majority: the two largest neighbourhoods still unused (each at least "
                               f"{MIN_PART:.0%} "
                               "of the area; none named like a town unless nothing else is left), given out largest "
                               "holding first",
                    "town": "a town's only area: the town",
                    "compass": "a town without outlines: its areas told apart by the compass point between the "
                               "centres of their residential land (two), or their order along the axis they spread "
                               "furthest on (three)",
                    "edge": f"an area under {SLIVER:.0%} of its town's residential land, or left with no "
                            "neighbourhood: its compass point from the town's centre",
                    "noZip": "no shown name holds a ZIP code; the ZIP is shown beside the name"},
           "basis": BASIS,
           "sources": {c: {k: s[k] for k in ("publisher", "page", "licence")} for c, s in OUTLINES.items()},
           "areas": names}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
