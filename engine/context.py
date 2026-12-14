"""Context data that turns sale prices into something you can act on: reported crime, population and rents.

Crime is pulled already aggregated (the police APIs count incidents per grid cell on their own servers: ~100 m in
Philadelphia, ~500 m elsewhere), population comes from 2020 Census block groups, asking rents from Zillow's public rent index by
ZIP code, and the rents tenants pay from the Census Bureau's American Community Survey by tract. None of it identifies a person. Assigning cells and block groups to areas happens in analytics.
"""
import calendar
import csv
import datetime as dt
import gzip
import io
import json
import os

from . import characteristics, runlog
from .sources import alameda_incidents, norfolk_incidents
from .http import FetchError
from .schema import to_float, to_int

CELL = 200            # grid cells are 1/200 of a degree, roughly 500 m (a city's spec may set a finer "cell")
# Philadelphia's neighbourhoods are small: on the 1/200 grid, placing each cell's incidents at its centre misplaced
# areas by a robust sd of 17% (28 of 125 off by more than 25%; Garden Court held no cell centre at all). On a
# 1/1000-degree grid (~100 m) 5 of 125 are (audit 2026-11-30, analysis/property-audit grid_finer). New York and Chicago
# stay on 1/200 (Chicago's large community areas: 2 of 77 off by more than 25%).


def cell_of(spec):
    """Grid cells per degree for a city's incident counts."""
    return spec.get("cell", CELL)


def cell_key(la, lo, cell=CELL):
    """A cell's lookup key: its centre, with as many decimals as the grid needs (3 up to 1/1000 degree)."""
    d = max(3, len(str(int(cell))) - 1)
    return f"{la:.{d}f},{lo:.{d}f}"


TIGER = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer/8/query"
ZORI = "https://files.zillowstatic.com/research/public_csvs/zori/Zip_zori_uc_sfrcondomfr_sm_month.csv"
# Zillow Research for-sale listing metrics by ZIP (homes and condos, raw monthly, not smoothed): field -> file id.
# Free for public use with attribution to Zillow. Asking-side data, kept apart from recorded sales everywhere.
LISTINGS = {"active": "invt_fs", "new": "new_listings", "price": "mlp", "cut": "perc_listings_price_cut"}
LISTINGS_MONTHS = 13      # the latest month, the same month a year earlier, and everything between (for a sparkline)


def listings_url(metric):
    return f"https://files.zillowstatic.com/research/public_csvs/{metric}/Zip_{metric}_uc_sfrcondo_month.csv"

# The usual extra year-to-year swing of an area's incident count beyond chance and beyond the city's own change (log
# points; 0.14 = about 14%), the same for small and large areas: measured once, median-based, by
# tools/incident_swing.py on the three year pairs before the latest change (windows ending 2022-2025), with the
# engine's own catchments, and fixed here. Never re-tuned on the latest year. See stats.swing_trend.
# Replaced 2026-11-28 a mean-type multiplier on chance (9.08 / 7.16 / 6.36) tested against the raw change: on later
# years the new rule shows a typical area's rise at 43% / 28% / 24% half the time (was 56 / 36 / 24), 100-incident
# areas at 49 / 38 / 43% (was 111 / 95 / 87), and its shown changes kept their sign as often (analysis/context-v2).
SWING_PHILADELPHIA = 0.141  # pairs 0.129, 0.170, 0.141 (neighbourhood outlines)
SWING_NYC = 0.109           # pairs 0.109, 0.104, 0.135 (nearest-centre catchments)
SWING_CHICAGO = 0.096       # pairs 0.065, 0.106, 0.096 (community-area outlines)
SWING_ALAMEDA = 0.158       # pairs 0.115, 0.159, 0.158 (Oakland and Berkeley property, ZIP outlines within the town;
                            # re-measured 2026-12-03 with the new catchments; town-nearest catchments gave 0.137)
SWING_SAN_FRANCISCO = 0.150  # pairs 0.150, 0.188, 0.087 (analysis-neighbourhood outlines, ~100 m cells, supplements
                             # counted; re-measured 2026-12-03; the ~500 m grid gave 0.178)
SWING_NORFOLK = 0.198       # pairs 0.198, 0.198, 0.182 (Planning District outlines, incidents placed by block and
                            # kept at the point, shoplifting left out as in the change itself (change_without)), on
                            # windows ending in August, the month the shown (lagged) change ends: Aug 2025 vs 2024, 2024
                            # vs 2023, 2023 vs 2022 (tools/incident_swing.py CHANGE_WINDOW_CITIES); re-measured
                            # 2026-12-13. On November-ending windows the same counts gave 0.103 (pairs 0.103, 0.137,
                            # 0.017): with 47 rated districts the measure moves with the months chosen, so it is taken
                            # on the windows the test is applied to. The earliest window (Sep 2021 - Aug 2022) starts
                            # where the rolling file does, 2021-12-12: the city's change takes the gap out, and the
                            # median does not rest on that pair. Earlier: 0.132 with shoplifting, 0.158 on ~100 m cells

# San Francisco (DataSF wg3w-h783, SFPD incident reports, public domain): the file holds one row per offence code of
# a report, and supplements (report type IS / VS) repeat an initial report's incident number. Each incident is counted
# once, one per incident_number, classed under its most serious offence on its initial reports (II, VI), or on its
# supplements where only a supplement carries a counted offence (dedupe_query; added 2026-12-03: about 100 violent
# and 300 property incidents a year were missed) (the order below: violent before property, as the other cities'
# files are one row per incident under its top offence).
# Verified on the data (2026-12-03): every supplement carries its initial report's number; 141 incidents in 2025 carry
# both a violent and a property code, 847 numbers have both an II and a VI report. The server does the dedupe (a SoQL
# query on a query). Withheld by SFPD: confidential and juvenile reports (most homicides and rapes), so violent
# incidents run about 85% of the state's count for the city (robbery about 94%, aggravated assault about 85%).
SF_OFFENCES = [
    ("homicide", "incident_category = 'Homicide' and incident_subcategory = 'Homicide'"),
    ("rape", "incident_category = 'Rape'"),
    ("robbery", "incident_category = 'Robbery'"),
    ("aggravated_assault", "incident_category = 'Assault' and incident_subcategory = 'Aggravated Assault'"),
    ("burglary", "incident_category = 'Burglary'"),
    ("larceny", "incident_category = 'Larceny Theft'"),
    ("vehicle_theft", "incident_category in ('Motor Vehicle Theft', 'Motor Vehicle Theft?') "
                      "and incident_description != 'Vehicle, Recovered, Stolen outside SF'"),
    ("arson", "incident_category = 'Arson'"),
]

# Offences counted, grouped the way the FBI's long-running "Part I" index does, so cities are comparable.
CRIME = {
    "philadelphia": {
        "kind": "carto", "url": "https://phl.carto.com/api/v2/sql", "table": "incidents_part1_part2",
        "date": "dispatch_date", "lat": "point_y", "lon": "point_x", "offence": "text_general_code",
        "violent": ["Homicide - Criminal", "Rape", "Robbery Firearm", "Robbery No Firearm",
                    "Aggravated Assault Firearm", "Aggravated Assault No Firearm"],
        "property": ["Burglary Residential", "Burglary Non-Residential", "Thefts", "Theft from Vehicle",
                     "Motor Vehicle Theft", "Arson"],
        "publisher": "Philadelphia Police Department", "link": "https://opendataphilly.org/datasets/crime-incidents/",
        "swing": SWING_PHILADELPHIA, "cell": 1000,
        # the offence text is the only detail: retail theft sits inside "Thefts" and cannot be told apart (no premise)
        "kinds": [("burglary_home", "text_general_code = 'Burglary Residential'"),
                  ("burglary_other", "text_general_code = 'Burglary Non-Residential'"),
                  ("vehicle_theft", "text_general_code = 'Motor Vehicle Theft'"),
                  ("from_vehicle", "text_general_code = 'Theft from Vehicle'"),
                  ("arson", "text_general_code = 'Arson'")],
    },
    "nyc": {
        "kind": "socrata", "base": "https://data.cityofnewyork.us", "datasets": ["qgea-i56i", "5uac-w243"], "latest": "5uac-w243",
        "date": "cmplnt_fr_dt", "lat": "latitude", "lon": "longitude", "offence": "ofns_desc",
        "violent": ["MURDER & NON-NEGL. MANSLAUGHTER", "RAPE", "ROBBERY", "FELONY ASSAULT"],
        "property": ["BURGLARY", "GRAND LARCENY", "GRAND LARCENY OF MOTOR VEHICLE", "PETIT LARCENY", "ARSON"],
        "publisher": "New York City Police Department", "link": "https://data.cityofnewyork.us/d/5uac-w243",
        # complaints are dated when they happened and some are filed months later: the latest months read low, so
        # the 1-year change ends 3 months before the latest data (audit 2026-11-26: ~2% short over a 12-month window)
        "lag": 3, "swing": SWING_NYC,
        # the detailed offence code (pd_desc) names residential burglary, thefts from vehicles and shoplifting
        "kinds": [("burglary_home", "ofns_desc = 'BURGLARY' and pd_desc like 'BURGLARY,RESIDENCE%'"),
                  ("burglary_other", "ofns_desc = 'BURGLARY'"),
                  ("vehicle_theft", "ofns_desc = 'GRAND LARCENY OF MOTOR VEHICLE'"),
                  ("from_vehicle", "pd_desc in ('LARCENY,PETIT FROM AUTO', 'LARCENY,GRAND FROM VEHICLE/MOTORCYCLE', "
                                   "'LARCENY,PETIT OF VEHICLE ACCES', 'LARCENY,GRAND OF VEHICULAR/MOTORCYCLE ACCESSORIES', "
                                   "'LARCENY,PETIT OF LICENSE PLATE', 'LARCENY,PETIT FROM TRUCK', 'LARCENY,GRAND FROM TRUCK, UNATTENDED')"),
                  ("retail", "pd_desc like '%SHOPL%' or pd_desc = 'LARCENY,GRAND FROM RETAIL STORE, UNATTENDED'"),
                  ("arson", "ofns_desc = 'ARSON'")],
    },
    "chicago": {
        "kind": "socrata", "base": "https://data.cityofchicago.org", "datasets": ["ijzp-q8t2"], "latest": "ijzp-q8t2",
        "date": "date", "lat": "latitude", "lon": "longitude", "offence": "fbi_code",
        "violent": ["01A", "02", "03", "04A", "04B"],
        "property": ["05", "06", "07", "09"],
        "publisher": "Chicago Police Department", "link": "https://data.cityofchicago.org/d/ijzp-q8t2",
        "swing": SWING_CHICAGO,
        # residential burglary from the location description; thefts from vehicles and retail theft from the description
        "kinds": [("burglary_home", "fbi_code = '05' and (description = 'HOME INVASION' or location_description like 'RESIDEN%' "
                                    "or location_description like '%APARTMENT%' or location_description in ('DRIVEWAY - RESIDENTIAL', "
                                    "'COLLEGE / UNIVERSITY - RESIDENCE HALL', 'HOUSE', 'PORCH', 'YARD', 'COACH HOUSE', 'ROOMING HOUSE'))"),
                  ("burglary_other", "fbi_code = '05'"),
                  ("vehicle_theft", "fbi_code = '07'"),
                  ("from_vehicle", "description in ('BURGLARY FROM MOTOR VEHICLE', 'THEFT FROM MOTOR VEHICLE')"),
                  ("retail", "description = 'RETAIL THEFT'"),
                  ("arson", "fbi_code = '09'")],
    },
    "san-francisco": {
        "kind": "socrata_dedupe", "base": "https://data.sf.gov", "datasets": ["wg3w-h783"], "latest": "wg3w-h783",
        "date": "incident_datetime", "lat": "latitude", "lon": "longitude", "incident": "incident_number",
        "initial": "report_type_code in ('II', 'VI')", "offences": SF_OFFENCES,
        "violent": ["homicide", "rape", "robbery", "aggravated_assault"],
        "property": ["burglary", "larceny", "vehicle_theft", "arson"],
        "publisher": "San Francisco Police Department (DataSF)", "link": "https://data.sf.gov/d/wg3w-h783",
        # reports are added after a sergeant approves them: the newest month reads low (Nov 2026 about a quarter under
        # October; a year earlier 8%), so the 1-year change ends a month earlier, as New York's does
        "lag": 1, "swing": SWING_SAN_FRANCISCO,
        # small neighbourhoods: on the 1/200 grid, property counts against the file's own neighbourhood field were off
        # by a typical 15% (Pacific Heights 0.65, Glen Park 1.45; audit 2026-12-03), so ~100 m cells, as Philadelphia
        "cell": 1000,
        # shown wherever the violent figure is (context "violentNote"): SFPD withholds confidential reports
        "violent_note": "Published reports; about 15% withheld",
        "kinds": [("burglary_home", "incident_category = 'Burglary' and incident_subcategory in ('Burglary - Residential', 'Burglary - Hot Prowl')"),
                  ("burglary_other", "incident_category = 'Burglary'"),
                  ("vehicle_theft", dict(SF_OFFENCES)["vehicle_theft"]),
                  ("from_vehicle", "incident_subcategory in ('Larceny - From Vehicle', 'Theft From Vehicle', 'Larceny - Auto Parts') "
                                   "or incident_description = 'License Plate or Tab, Theft of'"),
                  ("retail", "incident_subcategory = 'Larceny Theft - Shoplifting' or incident_description = 'Theft from Merchant or Library'"),
                  ("arson", "incident_category = 'Arson'")],
    },
    # Alameda County: several police departments, each reporting its own town; only those whose open data reconcile
    # with the state's per-agency counts, and property incidents only (see engine/sources/alameda_incidents.py).
    # "covers": the towns whose areas get incident figures; every other area shows "no open incident data", never a
    # zero, and stays out of the county-wide rate.
    "alameda": {
        "kind": "multi", "cell": 1000, "covers": ["Oakland", "Berkeley"],
        "agencies": [
            {"name": "Oakland Police Department", "link": "https://data.oaklandca.gov/d/ppgh-7dqv", "licence": "none stated",
             "cells": alameda_incidents.oakland_cells, "latest": alameda_incidents.oakland_latest,
             # the department's own note: allow 90 days for a month to fill in (Sep-Nov 2026 read 80/69/50% of normal)
             "lag": 3},
            {"name": "Berkeley Police Department", "link": "https://www.arcgis.com/home/item.html?id=9e26f43ad0474496bf3d1828a3d363b8",
             "licence": "none stated", "cells": alameda_incidents.berkeley_cells, "latest": alameda_incidents.berkeley_latest,
             "lag": 0},
        ],
        "violent": [], "property": alameda_incidents.PROPERTY,
        "publisher": "Oakland and Berkeley police departments", "link": "https://data.oaklandca.gov/d/ppgh-7dqv",
        "swing": SWING_ALAMEDA,
        "kinds": [("burglary_home", ""), ("burglary_other", ""), ("vehicle_theft", ""), ("from_vehicle", ""), ("arson", "")],
    },
    # Norfolk, Virginia: the police file (data.norfolk.gov r7bn-2egr) has no coordinates; each incident is placed at
    # the centre of its hundred block from the city's address file (engine/sources/norfolk_incidents.py, which also
    # holds the offence list and the check against the FBI's counts). Incidents sit on a few thousand block points, so
    # they are kept at the point (1/100000 degree, ~1 m): on ~100 m cells a cell's centre put 3.4% of placed incidents
    # in another Planning District than their own point (audit 2026-12-13; 100 E Virginia Beach Blvd, East 21st Street,
    # counted in Downtown). The compare map still sums them into its ~500 m cells (analytics.build_grid).
    # Late reports: the incident number starts with the report date. Of incidents that happened in 2023-2024, 94.9% were
    # reported within 30 days, 97.7% within 90, 99.7% within a year (burglary 9% and rape 22% after 30 days); as of
    # 2026-12-12 November 2026 is about 94% filled in, September 98%, August 98%. The 1-year change ends 3 months before
    # the latest data, as Oakland's (the same 90 days to fill in) and New York's (checked 2026-12-13).
    "norfolk": {
        "kind": "custom", "cells": norfolk_incidents.cells, "latest": norfolk_incidents.latest, "cell": 100000,
        "violent": norfolk_incidents.VIOLENT, "property": norfolk_incidents.PROPERTY,
        "publisher": "Norfolk Police Department", "link": "https://data.norfolk.gov/d/r7bn-2egr", "licence": "none stated",
        "lag": 3, "swing": SWING_NORFOLK,
        # the 1-year change leaves shoplifting out (owner decision 2026-12-13): reports of it jumped in 2026 at a few
        # stores (1500 International Blvd alone took East Norview from 2 a month to 20), which drove most of the city's
        # change and marked districts on one block. Rates and counts still include it.
        "change_without": ["retail"],
        # no district is marked up or down on its 1-year change (owner decision 2026-12-14): the districts are small,
        # and marks in earlier years mostly reversed the next year (scores of consecutive years correlate about -0.5).
        # Each district's raw change is still shown, plain; the city's change keeps its test (analytics.add_context).
        "area_trend": False,
        # shown wherever the violent figure is: the share of the latest 12 months' violent incidents the reader could
        # not place ({violent}, from the run's own count: harvest_crime keeps it as "crime_unplaced")
        "violent_note": "About {violent}% can't be placed",
        "kinds": [("burglary_home", ""), ("burglary_other", ""), ("vehicle_theft", ""), ("from_vehicle", ""),
                  ("retail", ""), ("arson", "")],
    },
}

CITIES_BOUNDARIES = {}     # filled in by engine.cities (kept here to avoid a circular import)
CITIES_ZIP_OUTLINES = {}   # the same, for a city whose sales carry no ZIP code (San Francisco: cities.py zip_outlines)
CITIES_PLACES = {}         # the same, for a city whose areas are pieces of several towns (Alameda County: cities.py places)


def zip_outline_path(store, city):
    return os.path.join(store.root, "_lookups", f"{city}_zips.geojson")

# (state FIPS, county FIPS) for population, and how the rent file names the same counties
COUNTIES = {
    "philadelphia": {"fips": [("42", "101")], "rent": ("PA", ["Philadelphia County"])},
    "nyc": {"fips": [("36", "005"), ("36", "047"), ("36", "061"), ("36", "081"), ("36", "085")],
            "rent": ("NY", ["Bronx County", "Kings County", "New York County", "Queens County", "Richmond County"])},
    "chicago": {"fips": [("17", "031")], "rent": ("IL", ["Cook County"])},
    # Alameda County: every sale carries its ZIP code
    "alameda": {"fips": [("06", "001")], "rent": ("CA", ["Alameda County"])},
    # San Francisco: the roll gives no ZIP code; each sale's ZIP comes from DataSF's ZIP outlines (cities.py zip_outlines)
    "san-francisco": {"fips": [("06", "075")], "rent": ("CA", ["San Francisco County"])},
    # Norfolk, Virginia: an independent city, its own county-level unit (FIPS 51710); every sale carries its ZIP code
    "norfolk": {"fips": [("51", "710")], "rent": ("VA", ["Norfolk City"])},
}


def month_add(year, month, delta):
    idx = year * 12 + month - 1 + delta
    return idx // 12, idx % 12 + 1


def windows(max_date, lag=0):
    """The latest 12 complete months of data, and the 12 before them, as [start, end) ISO dates; with `lag`, the same
    two windows ending that many months earlier."""
    d = dt.date.fromisoformat(max_date[:10])
    y, m = (d.year, d.month) if d.day == calendar.monthrange(d.year, d.month)[1] else month_add(d.year, d.month, -1)
    y, m = month_add(y, m, -lag)
    end = dt.date(*month_add(y, m, 1), 1)
    mid = dt.date(*month_add(y, m, -11), 1)
    start = dt.date(*month_add(y, m, -23), 1)
    return {"cur": (mid.isoformat(), end.isoformat()), "prev": (start.isoformat(), mid.isoformat()), "through": f"{y:04d}-{m:02d}"}


def _quoted(values):
    return ",".join("'" + v.replace("'", "''") + "'" for v in values)


# Kinds of property incident, kept per grid cell beside the property total (they add up to it). Which ones a city can
# tell apart depends on what its police data record (CRIME[city]["kinds"]); one it cannot is left blank, not zero.
# Anything matching none of a city's kinds is "theft_other" (in Philadelphia that includes retail theft).
# The words for a property kind a city's 1-year change leaves out (CRIME[city]["change_without"]), shown beside it.
KIND_WORDS = {"retail": "shoplifting", "from_vehicle": "thefts from vehicles", "theft_other": "other thefts",
              "burglary_home": "home burglaries", "burglary_other": "other burglaries", "vehicle_theft": "vehicle thefts",
              "arson": "arson"}
PROPERTY_KINDS = ["burglary_home", "burglary_other", "vehicle_theft", "from_vehicle", "retail", "theft_other", "arson"]
OTHER_KIND = "theft_other"


def kinds_held(spec):
    """The property kinds a city's data separate (the catch-all "theft_other" always)."""
    named = {k for k, _ in spec.get("kinds", [])}
    return [k for k in PROPERTY_KINDS if k in named or k == OTHER_KIND]


def kind_case(spec):
    """The server-side expression that names each incident's property kind (first matching condition wins)."""
    kinds = spec.get("kinds", [])
    if not kinds:
        return f"'{OTHER_KIND}'"
    if spec["kind"] == "carto":
        return "case " + " ".join(f"when {cond} then '{k}'" for k, cond in kinds) + f" else '{OTHER_KIND}' end"
    return "case(" + ", ".join(f"{cond}, '{k}'" for k, cond in kinds) + f", true, '{OTHER_KIND}')"


PAGE = 50000          # rows per request when reading counted cells


def _crime_cells(client, spec, start, end):
    """Incident counts per grid cell, offence and property kind (`k`, see kind_case; meaningless for violent offences)
    between two dates, counted by the source's own server."""
    offences = spec["violent"] + spec["property"]
    case = kind_case(spec)
    cell = cell_of(spec)
    if spec["kind"] == "carto":
        offset = 0
        while True:
            sql = (f"select round({spec['lat']}::numeric*{cell})/{cell} la, round({spec['lon']}::numeric*{cell})/{cell} lo, "
                   f"{spec['offence']} o, {case} k, count(*) n from {spec['table']} where {spec['date']} >= '{start}' and {spec['date']} < '{end}' "
                   f"and {spec['offence']} in ({_quoted(offences)}) and {spec['lat']} is not null group by 1,2,3,4 "
                   f"order by 1,2,3,4 limit {PAGE} offset {offset}")
            rows = client.get_json(spec["url"], {"q": sql})
            rows = rows.get("rows") if isinstance(rows, dict) else None
            if not isinstance(rows, list):
                raise FetchError(f"{spec['table']}: unexpected response")
            yield from rows
            if len(rows) < PAGE:
                break
            offset += PAGE
        return
    if spec["kind"] == "socrata_dedupe":
        yield from _dedupe_cells(client, spec, start, end, cell)
        return
    if spec["kind"] == "custom":     # one department whose rows are placed by its own reader (Norfolk: by block)
        yield from spec["cells"](client, spec, start, end, cell)
        return
    if spec["kind"] == "multi":      # several departments, each counted by its own reader (one row per cell, offence, kind)
        for agency in spec["agencies"]:
            yield from agency["cells"](client, agency, start, end, cell)
        return
    for dataset in spec["datasets"]:
        offset = 0
        while True:
            q = (f"select round({spec['lat']}*{cell},0)/{cell} as la, round({spec['lon']}*{cell},0)/{cell} as lo, {spec['offence']} as o, "
                 f"{case} as k, count(*) as n "
                 f"where {spec['date']} >= '{start}' and {spec['date']} < '{end}' and {spec['offence']} in ({_quoted(offences)}) "
                 f"and {spec['lat']} is not null group by la, lo, o, k order by la, lo, o, k limit {PAGE} offset {offset}")
            rows = client.get_json(f"{spec['base']}/resource/{dataset}.json", {"$query": q})
            if not isinstance(rows, list):
                raise FetchError(f"{dataset}: unexpected response {str(rows)[:200]}")
            yield from rows
            if len(rows) < PAGE:
                break
            offset += PAGE


def dedupe_query(spec, start, end, cell, limit, offset):
    """SoQL for a file with several rows per incident (San Francisco): first one row per incident (its grid cell, and
    a flag per counted offence and property kind), then, on that result, a count per cell, top offence and kind.
    The offence is the first in spec["offences"] the incident carries; the kind the first in spec["kinds"].
    Each flag is 2 where an initial report (spec["initial"]) carries it, 1 where only a supplement does, else 0; `src`
    is 2 when any initial report of the incident carries a counted offence, else 1. An incident is classed by its
    initial reports when they carry a counted offence (flags >= 2), else by its supplements (flags >= 1): an incident
    whose counted offence appears only in a supplement (about 100 violent and 300 property a year) is still counted,
    once."""
    init = spec["initial"]
    flag = lambda cond: f"max(case(({init}) and ({cond}), 2, {cond}, 1, true, 0))"      # noqa: E731
    offences, kinds = spec["offences"], spec.get("kinds", [])
    any_offence = " or ".join(f"({c})" for _, c in offences)
    inner = (f"select {spec['incident']}, min(round({spec['lat']}*{cell},0)/{cell}) as la, "
             f"min(round({spec['lon']}*{cell},0)/{cell}) as lo, "
             f"max(case(({init}) and ({any_offence}), 2, true, 1)) as src, "
             + ", ".join(f"{flag(c)} as o_{k}" for k, c in offences) + ", "
             + ", ".join(f"{flag(c)} as k_{k}" for k, c in kinds)
             + f" where {spec['date']} >= '{start}' and {spec['date']} < '{end}' "
             f"and ({any_offence}) and {spec['lat']} is not null group by {spec['incident']}")
    o = "case(" + ", ".join(f"o_{k} >= src, '{k}'" for k, _ in offences) + ")"
    k = "case(" + ", ".join(f"k_{k} >= src, '{k}'" for k, _ in kinds) + f", true, '{OTHER_KIND}')"
    return (inner + f" |> select la, lo, {o} as o, {k} as k, count(*) as n group by la, lo, o, k "
            f"order by la, lo, o, k limit {limit} offset {offset}")


def _dedupe_cells(client, spec, start, end, cell):
    # the host's readable robots.txt is obeyed, Crawl-delay included (data.sf.gov asks for 1 second), once per run
    alameda_incidents._robots(client, spec["base"].split("/")[2], f"/resource/{spec['latest']}.json")
    offset = 0
    while True:
        rows = client.get_json(f"{spec['base']}/resource/{spec['latest']}.json",
                               {"$query": dedupe_query(spec, start, end, cell, PAGE, offset)})
        if not isinstance(rows, list):
            raise FetchError(f"{spec['latest']}: unexpected response {str(rows)[:200]}")
        yield from rows
        if len(rows) < PAGE:
            break
        offset += PAGE


def _max_date(client, spec):
    if spec["kind"] == "multi":
        # one window for every department: each one's newest complete month less its own lag, the earliest of them,
        # given as that month's last day (so context.windows takes it as complete)
        ends = []
        for agency in spec["agencies"]:
            d = dt.date.fromisoformat(str(agency["latest"](client))[:10])
            y, m = (d.year, d.month) if d.day == calendar.monthrange(d.year, d.month)[1] else month_add(d.year, d.month, -1)
            ends.append(month_add(y, m, -agency.get("lag", 0)))
        y, m = min(ends)
        return dt.date(y, m, calendar.monthrange(y, m)[1]).isoformat()
    if spec["kind"] == "custom":
        return str(spec["latest"](client))
    if spec["kind"] == "carto":
        rows = client.get_json(spec["url"], {"q": f"select max({spec['date']}) d from {spec['table']}"})["rows"]
        return str(rows[0]["d"])
    rows = client.get_json(f"{spec['base']}/resource/{spec['latest']}.json", {"$query": f"select max({spec['date']}) as d"})
    return str(rows[0]["d"])


CRIME_COLUMNS = ["violent_cur", "property_cur", "violent_prev", "property_prev", "change_cur", "change_prev"] + \
    [f"{k}_{p}" for k in PROPERTY_KINDS for p in ("cur", "prev")]


def property_kind(spec, row):
    """The property kind of one counted row (None for a violent offence)."""
    if row.get("o") in spec["violent"]:
        return None
    k = row.get("k")
    return k if k in PROPERTY_KINDS and k in kinds_held(spec) else OTHER_KIND


def harvest_crime(ctx, city, report):
    """Incidents per grid cell: the latest 12 months and the 12 before (rates, map), and, for a city whose latest
    months are still filling in (`lag`), all counted offences in the two 12-month windows the 1-year change uses."""
    spec = CRIME[city]
    # one mis-keyed future date would otherwise slide both windows past the data: rates read low, trends read "down"
    latest = min(str(_max_date(ctx.client, spec))[:10], ctx.today.isoformat())
    win = windows(latest)
    lag = spec.get("lag", 0)
    blank = dict.fromkeys(CRIME_COLUMNS, 0)
    if not lag:
        blank["change_cur"] = blank["change_prev"] = ""     # the change uses the two windows above
    held = kinds_held(spec)
    for k in PROPERTY_KINDS:
        if k not in held:                                   # not told apart in this city's data: unknown, not zero
            blank[f"{k}_cur"] = blank[f"{k}_prev"] = ""
    cells = {}
    placed, left = [0, 0], [0, 0]          # [property, violent] incidents of the latest 12 months placed / left out
    left_out = set(spec.get("change_without", ()))     # property kinds the 1-year change leaves out
    jobs = [("cur", win["cur"]), ("prev", win["prev"])]
    if lag:
        chg = windows(latest, lag)
        jobs += [("change_cur", chg["cur"]), ("change_prev", chg["prev"])]
    for period, (start, end) in jobs:
        for row in _crime_cells(ctx.client, spec, start, end):
            la, lo, n = to_float(row.get("la")), to_float(row.get("lo")), to_int(row.get("n")) or 0
            if la is None or lo is None or not (24 < la < 50 and -125 < lo < -66):
                if period in ("cur", "prev"):     # a reader that places incidents itself gives its reason ("why")
                    why = row.get("why") or "no usable location"
                    report["fetched"] += n
                    report["rejected"][why] = report["rejected"].get(why, 0) + n
                if period == "cur" and row.get("why"):
                    left[property_kind(spec, row) is None] += n
                continue
            pkind = property_kind(spec, row)
            kind = "violent" if pkind is None else "property"
            if period == "cur":
                placed[pkind is None] += n
            cell = cells.setdefault(cell_key(la, lo, cell_of(spec)), dict(blank))
            if period.startswith("change") and pkind in left_out:      # not part of the city's 1-year change
                continue
            cell[period if period.startswith("change") else f"{kind}_{period}"] += n
            if pkind and period in ("cur", "prev"):
                cell[f"{pkind}_{period}"] += n
            if period in ("cur", "prev"):
                report["fetched"] += n
                report["kept"] += n
    ctx.store.write_lookup(f"{city}_crime", cells, CRIME_COLUMNS)
    # a reader that places incidents itself (Norfolk) reports what share it left out, per kind and overall, in %
    if any(left):
        share = lambda a, b: round(b / (a + b) * 100, 1) if a + b else None      # noqa: E731
        ctx.state["crime_unplaced"] = {"violent": share(placed[1], left[1]), "property": share(placed[0], left[0]),
                                       "all": share(sum(placed), sum(left))}
    else:
        ctx.state.pop("crime_unplaced", None)
    ctx.state["crime_through"] = win["through"]
    ctx.state["crime_change_through"] = windows(latest, lag)["through"]


def harvest_population(ctx, city, report):
    """2020 Census residents per block group, with each block group's centre point. Fetched once."""
    if ctx.store.read_lookup(f"{city}_population") and not ctx.full:
        report["skipped"] = "2020 Census counts do not change"
        return
    groups = {}
    for state, county in COUNTIES[city]["fips"]:
        offset = 0
        while True:
            data = ctx.client.get_json(TIGER, {
                "where": f"STATE='{state}' AND COUNTY='{county}'", "outFields": "GEOID,POP100,INTPTLAT,INTPTLON",
                "returnGeometry": "false", "orderByFields": "GEOID", "resultOffset": offset, "resultRecordCount": 1000, "f": "json"})
            if "features" not in data:
                raise FetchError(f"census: unexpected response {str(data)[:200]}")
            for feat in data["features"]:
                a = feat["attributes"]
                report["fetched"] += 1
                if a.get("POP100"):
                    groups[a["GEOID"]] = {"lat": float(a["INTPTLAT"]), "lon": float(a["INTPTLON"]), "pop": a["POP100"]}
                    report["kept"] += 1
                else:
                    report["rejected"]["block group with no residents"] = report["rejected"].get("block group with no residents", 0) + 1
            if len(data["features"]) < 1000:
                break
            offset += 1000
    ctx.store.write_lookup(f"{city}_population", groups, ["lat", "lon", "pop"])


def zori_annual(months, series):
    """Calendar-year averages of one ZIP's monthly series, for years with all twelve months: "2023:1612;2024:1655"."""
    by_year = {}
    for m, v in zip(months, series):
        if v:
            by_year.setdefault(m[:4], []).append(v)
    return ";".join(f"{y}:{round(sum(v) / 12)}" for y, v in sorted(by_year.items()) if len(v) == 12)


def harvest_rents(ctx, city, report, cache):
    """Typical asking rent per ZIP code: the latest month, the same month a year earlier, and calendar-year averages
    (the averages let a Census survey figure, stated in one year's dollars, be brought forward to today)."""
    if "rows" not in cache:      # one download serves every city in the run
        cache["rows"] = list(csv.reader(io.StringIO(ctx.client.get_bytes(ZORI).decode("utf-8"))))
    head, body = cache["rows"][0], cache["rows"][1:]
    col = {name: i for i, name in enumerate(head)}
    months = [h for h in head if h[:2] == "20" and len(h) == 10]
    state, counties = COUNTIES[city]["rent"]
    rents = {}
    for row in body:
        if row[col["State"]] != state or row[col["CountyName"]] not in counties:
            continue
        report["fetched"] += 1
        series = [(m, to_float(row[col[m]])) for m in months]
        latest = next(((m, v) for m, v in reversed(series) if v), None)
        if not latest:
            report["rejected"]["no rent published"] = report["rejected"].get("no rent published", 0) + 1
            continue
        at = months.index(latest[0])
        year_ago = series[at - 12][1] if at >= 12 else None
        rents[row[col["RegionName"]].zfill(5)] = {"rent": round(latest[1]), "rent_prev": round(year_ago) if year_ago else "", "month": latest[0][:7],
                                                  "annual": zori_annual(months, [v for _, v in series]),
                                                  "months": history_months([v for _, v in series[:at + 1]])}
        report["kept"] += 1
    ctx.store.write_lookup(f"{city}_rents", rents, ["rent", "rent_prev", "month", "annual", "months"])


def history_months(values):
    """Months of unbroken index history up to and including the last value (a new or restarted ZIP series is short)."""
    n = 0
    for v in reversed(values):
        if not v:
            break
        n += 1
    return n


# ---- rents tenants pay: American Community Survey 5-year estimates, by census tract ----------------------------
# Rent tables only (project rule: no demographic variables). B25064 median gross rent (rent plus utilities, renter
# homes paying cash rent), B25031 the same by bedrooms, B25003 tenure (renter-occupied homes, used as weights).
ACS_TABLES = {
    "B25064": {"E001": "rent", "M001": "rent_moe"},
    "B25003": {"E003": "renters", "M003": "renters_moe"},
    "B25031": {f"{k}00{i + 2}": f"b{i}{'' if k == 'E' else '_moe'}" for i in range(6) for k in ("E", "M")},
}
ACS_COLUMNS = ["year", "rent", "rent_moe", "open", "renters", "renters_moe"] + [f"b{i}{s}" for i in range(6) for s in ("", "_moe")]
ACS_API = "https://api.census.gov/data/{year}/acs/acs5"
ACS_SUMMARY_FILE = "https://www2.census.gov/programs-surveys/acs/summary_file/{year}/table-based-SF/data/5YRData/acsdt5y{year}-{table}.dat"
ACS_REFRESH_DAYS = 30        # the 5-year release comes out once a year; look for a new one at most monthly
OPEN_ENDED = -333333333      # margin code: the median falls in an open-ended bracket ($3,500 or more, or under $100)
NO_MARGIN = -555555555       # margin code: a controlled estimate, exact by construction


def acs_value(text):
    """An ACS cell as a number, or None for the Bureau's negative annotation codes (no sample, not computable...)."""
    v = to_float(text)
    return None if v is None or v < 0 else v


def acs_tract_record(cells):
    """One tract's lookup row from its cells, keyed like the Summary File ("B25064_E001": "1406", ...)."""
    rec = {}
    for table, fields in ACS_TABLES.items():
        for cell, name in fields.items():
            raw = cells.get(f"{table}_{cell}")
            if name.endswith("_moe") and to_float(raw) == NO_MARGIN:
                rec[name] = 0
            else:
                v = acs_value(raw)
                rec[name] = "" if v is None else round(v)
    rec["open"] = 1 if to_float(cells.get("B25064_M001")) == OPEN_ENDED and rec["rent"] != "" else ""
    if rec["open"]:
        rec["rent_moe"] = ""
    return rec


def parse_summary_file(text, prefixes):
    """Tract rows of one ACS table-based Summary File (pipe-separated, every geography in the country) whose
    state+county FIPS start with one of `prefixes`. Returns {tract GEOID (11 digits): {"B25064_E001": "1406", ...}}."""
    lines = iter(text.splitlines())
    head = next(lines).split("|")
    marks = tuple("1400000US" + p for p in prefixes)
    out = {}
    for line in lines:
        if not line.startswith(marks):
            continue
        row = line.split("|")
        out[row[0][9:]] = dict(zip(head[1:], row[1:]))
    return out


def parse_api_rows(rows):
    """Census API JSON (a header row, then data rows) for tracts, re-keyed to Summary File names: B25064_001E -> B25064_E001."""
    head = rows[0]
    out = {}
    for row in rows[1:]:
        rec = dict(zip(head, row))
        geoid = rec["state"] + rec["county"] + rec["tract"]
        cells = out.setdefault(geoid, {})
        for name, v in rec.items():
            if name[:1] == "B" and name[-1] in "EM" and "_" in name:
                table, cell = name.split("_")
                cells[f"{table}_{cell[-1]}{cell[:-1]}"] = v
    return out


def _acs_fips(city):
    return [s + c for s, c in COUNTIES[city]["fips"]]


def _acs_latest(ctx, key):
    """The newest 5-year release that answers for EVERY table read (ACS_TABLES), trying this year back to three years
    ago. Returns (year, version). A release goes up table by table: on 10 December 2026 the 2021-2025 Summary File
    served B25064 and B25003 while B25031 answered 401, and the run failed on it (Philadelphia's cloud run the day
    before too). A year whose tables are not all there yet is skipped for the year before."""
    for year in range(ctx.today.year, ctx.today.year - 4, -1):
        try:
            if key:
                for table, fields in ACS_TABLES.items():
                    cell = next(iter(fields))           # "E001" -> B25064_001E
                    ctx.client.get_json(ACS_API.format(year=year), {"get": f"{table}_{cell[1:]}{cell[0]}", "for": "state:42", "key": key})
                return year, f"api-{year}"
            heads = [ctx.client.head(ACS_SUMMARY_FILE.format(year=year, table=t.lower())) for t in ACS_TABLES]
            h = heads[0]
            return year, f"{year}|{h.get('last-modified') or h.get('etag') or ''}"
        except FetchError:
            continue
    raise FetchError("no ACS 5-year release answered")


def _acs_fetch(ctx, year, key, prefixes):
    """{tract GEOID: cells} for every wanted county: from the Census API with a key, else from the Summary File."""
    cells = {}
    if key:
        names = [f"{t}_{c[1:]}{c[0]}" for t, fields in ACS_TABLES.items() for c in fields]
        for fips in prefixes:
            rows = ctx.client.get_json(ACS_API.format(year=year), {"get": ",".join(names), "for": "tract:*",
                                                                    "in": f"state:{fips[:2]} county:{fips[2:]}", "key": key})
            for g, c in parse_api_rows(rows).items():
                cells.setdefault(g, {}).update(c)
        return cells
    for table in ACS_TABLES:
        text = ctx.client.get_bytes(ACS_SUMMARY_FILE.format(year=year, table=table.lower())).decode("utf-8")
        for g, c in parse_summary_file(text, prefixes).items():
            cells.setdefault(g, {}).update(c)
    return cells


def harvest_census_rents(ctx, city, report, cache):
    """What tenants pay, per census tract, from the latest ACS 5-year release.

    Without a CENSUS_API_KEY the Census API refuses data queries, so the engine reads the Bureau's table-based Summary
    File instead (the same estimates; about 80 MB for the three tables, read once per run for every city). The release
    changes once a year, so a held lookup is re-checked at most every 30 days and re-read only when the file changed.
    """
    name = f"{city}_census_rents"
    held = ctx.store.read_lookup(name)
    checked = ctx.state.get("census_rents_checked")
    if held and not ctx.full and checked and (ctx.today - dt.date.fromisoformat(checked)).days < ACS_REFRESH_DAYS:
        report["skipped"] = f"checked {checked}; the survey is released yearly"
        return
    key = os.environ.get("CENSUS_API_KEY") or None
    if "latest" not in cache:
        cache["latest"] = _acs_latest(ctx, key)
    year, version = cache["latest"]
    if held and not ctx.full and version == ctx.state.get("census_rents_version"):
        ctx.state["census_rents_checked"] = ctx.today.isoformat()
        report["skipped"] = f"{year - 4}–{year} survey unchanged"
        return
    if "cells" not in cache:
        wanted = [f for c in COUNTIES for f in _acs_fips(c)]
        cache["cells"] = _acs_fetch(ctx, year, key, wanted)
    mine = tuple(_acs_fips(city))
    rows = {}
    for geoid, cells in cache["cells"].items():
        if not geoid.startswith(mine):
            continue
        report["fetched"] += 1
        rec = acs_tract_record(cells)
        if not rec["renters"]:      # tracts with renters but no published median stay in, so coverage can be judged
            report["rejected"]["no renter homes"] = report["rejected"].get("no renter homes", 0) + 1
            continue
        rows[geoid] = {**rec, "year": year}
        report["kept"] += 1
    if not rows:
        raise FetchError("no tract rents for this city")
    ctx.store.write_lookup(name, rows, ACS_COLUMNS)
    ctx.state.update(census_rents_year=year, census_rents_version=version, census_rents_checked=ctx.today.isoformat())


# ---- HUD Small Area Fair Market Rents, by ZIP code and bedrooms ----------------------------------------------------
# A fair market rent is the 40th percentile of gross rent (rent plus utilities) paid by recent movers into
# standard-quality homes, set for a federal fiscal year. Not a median: see engine/rents.py for how it is used.
HUD_FMR = "https://www.huduser.gov/hudapi/public/fmr/data/{entity}"
HUD_TOKEN_ENV = "HUD_CENSUS_API_KEY"       # the HUD USER API bearer token (repository secret)
HUD_BEDS = {"efficiency": 0, "one-bedroom": 1, "two-bedroom": 2, "three-bedroom": 3, "four-bedroom": 4}
SAFMR_COLUMNS = ["year"] + [f"b{i}" for i in range(5)]


def _hud_beds(entry):
    rec = {}
    for k, v in entry.items():
        i = HUD_BEDS.get(str(k).strip().lower())
        if i is not None and to_float(v):
            rec[f"b{i}"] = round(to_float(v))
    return rec


def parse_safmr(payload):
    """One HUD FMR API answer for a county as (fiscal year, {zip: {"b0".."b4"}}, metro-wide {"b0".."b4"} or None).

    In Small Area FMR areas (`smallarea_status` "1"), `data.basicdata` is a list: a "MSA level" entry and one entry
    per ZIP code of the whole metro ("zip_code", "Efficiency", "One-Bedroom", ...). Elsewhere it is a single
    metro-wide entry, which cannot tell one area from another (New York answers this way). The fiscal year is
    `data.year`, or the entry's own `year`.
    """
    data = (payload or {}).get("data") or {}
    basic = data.get("basicdata")
    entries = basic if isinstance(basic, list) else [basic] if isinstance(basic, dict) else []
    year, zips, metro = str(data.get("year") or ""), {}, None
    for entry in entries:
        year = year or str(entry.get("year") or "")
        rec = _hud_beds(entry)
        z = str(entry.get("zip_code") or entry.get("zipcode") or "").strip()
        if not rec:
            continue
        if len(z) == 5 and z.isdigit():
            zips[z] = rec
        elif not z or "msa" in z.lower() or "metro" in z.lower():
            metro = rec
    return year or None, zips, metro


def harvest_safmr(ctx, city, report):
    """Small Area FMRs for the city's counties, re-read at most monthly (HUD publishes them once a fiscal year)."""
    token = os.environ.get(HUD_TOKEN_ENV)
    if not token:
        report["skipped"] = f"no HUD USER API token ({HUD_TOKEN_ENV} not set)"
        return
    name = f"{city}_safmr"
    checked = ctx.state.get("safmr_checked")
    if ctx.store.read_lookup(name) and not ctx.full and checked and (ctx.today - dt.date.fromisoformat(checked)).days < ACS_REFRESH_DAYS:
        report["skipped"] = f"checked {checked}; published once a fiscal year"
        return
    rows, years, metro_only = {}, set(), 0
    for state, county in COUNTIES[city]["fips"]:
        payload = ctx.client.get_json(HUD_FMR.format(entity=f"{state}{county}99999"), {}, headers={"Authorization": f"Bearer {token}"})
        year, zips, metro = parse_safmr(payload)
        report["fetched"] += len(zips) + (metro is not None)
        if metro and "metro" not in rows:       # kept for a city-level cross-check only, under the key "metro"
            rows["metro"] = {**metro, "year": year or ""}
        if not zips:
            metro_only += 1
        for z, rec in zips.items():
            rows[z] = {**rec, "year": year or ""}
            years.add(year)
            report["kept"] += 1
    if metro_only:
        report["rejected"]["county with a metro-wide FMR only"] = metro_only
    if not rows:
        raise FetchError("HUD returned no fair market rents for this city's counties")
    ctx.store.write_lookup(name, rows, SAFMR_COLUMNS)
    ctx.state.update(safmr_year=max((y for y in years if y), default=rows["metro"]["year"] if "metro" in rows else None),
                     safmr_checked=ctx.today.isoformat())


def parse_zip_months(text, wanted, months=LISTINGS_MONTHS):
    """One Zillow ZIP-by-month CSV, cut down to the ZIPs in the wanted {state: {county, ...}} and the latest months.

    Lines for other states are skipped before they are parsed. Returns (month labels as YYYY-MM, oldest first,
    ending at the latest month any wanted ZIP has a value for; {zip: (state, county, [value or None, ...])}).
    """
    lines = iter(text.splitlines())
    head = next(csv.reader([next(lines)]))
    col = {name: i for i, name in enumerate(head)}
    dated = [i for i, h in enumerate(head) if h[:2] == "20" and len(h) == 10]
    marks = tuple(f",{st}," for st in wanted)
    rows = {}
    for line in lines:
        if not any(m in line for m in marks):
            continue
        row = next(csv.reader([line]))
        st, county = row[col["State"]], row[col["CountyName"]]
        if county not in wanted.get(st, ()):
            continue
        rows[row[col["RegionName"]].zfill(5)] = (st, county, [to_float(row[i]) if i < len(row) else None for i in dated])
    last = max((j for _, _, vals in rows.values() for j, v in enumerate(vals) if v is not None), default=None)
    if last is None:
        return [], {}
    first = max(0, last - months + 1)
    labels = [head[i][:7] for i in dated[first:last + 1]]
    return labels, {z: (st, c, vals[first:last + 1]) for z, (st, c, vals) in rows.items()}


def listing_rows(files, state, counties):
    """Per-ZIP lookup rows for one city from the parsed metric files: latest value, a year earlier, and the series."""
    month = max((labels[-1] for labels, _ in files.values() if labels), default=None)
    out = {}
    for field, (labels, rows) in files.items():
        if not labels or labels[-1] != month:    # a file a month behind the others would mix months; leave it out
            continue
        for z, (st, county, vals) in rows.items():
            if st != state or county not in counties:
                continue
            fmt = (lambda v: round(v, 4)) if field == "cut" else (lambda v: round(v))
            rec = out.setdefault(z, {"month": month})
            rec[field] = fmt(vals[-1]) if vals[-1] is not None else ""
            rec[f"{field}_prev"] = fmt(vals[-13]) if len(vals) >= 13 and vals[-13] is not None else ""
            rec[f"{field}_s"] = ";".join("" if v is None else str(fmt(v)) for v in vals)
    return month, out


LISTING_COLUMNS = ["month"] + [f"{f}{s}" for f in LISTINGS for s in ("", "_prev", "_s")]


def harvest_listings(ctx, city, report, cache):
    """For-sale listings by ZIP code from Zillow Research: active inventory, new listings, median list price, share cut.

    Four monthly files (about 46 MB together) are downloaded once per run and shared by every city. A HEAD request
    per file comes first: when none has changed since the last pull and the lookup is held, nothing is downloaded.
    """
    name = f"{city}_listings"
    if "versions" not in cache:
        cache["versions"] = {}
        for field, metric in LISTINGS.items():
            h = ctx.client.head(listings_url(metric))
            cache["versions"][field] = h.get("etag") or h.get("last-modified") or ""
    version = "|".join(cache["versions"][f] for f in LISTINGS)
    if version and version == ctx.state.get("listings_version") and ctx.store.read_lookup(name) and not ctx.full:
        report["skipped"] = "unchanged since the last pull"
        return
    if "files" not in cache:
        wanted = {}
        for spec in COUNTIES.values():
            wanted.setdefault(spec["rent"][0], set()).update(spec["rent"][1])
        cache["files"] = {field: parse_zip_months(ctx.client.get_bytes(listings_url(metric)).decode("utf-8"), wanted)
                          for field, metric in LISTINGS.items()}
    state, counties = COUNTIES[city]["rent"]
    month, rows = listing_rows(cache["files"], state, counties)
    for z, rec in list(rows.items()):
        report["fetched"] += 1
        if rec.get("active") in (None, "") and rec.get("price") in (None, ""):
            report["rejected"]["no listing figures for the latest month"] = report["rejected"].get("no listing figures for the latest month", 0) + 1
            del rows[z]
            continue
        report["kept"] += 1
    if not rows:
        raise FetchError("no listing figures for this city's ZIP codes")
    ctx.store.write_lookup(name, rows, LISTING_COLUMNS)
    ctx.state["listings_version"] = version
    ctx.state["listings_month"] = month


# ---- buyer attention by ZIP: Realtor.com Economic Research "hotness" history ----------------------------------------
# One national monthly file (~380 MB): per ZIP, listing page views per property against the US (`demand_score` is that
# figure rescaled; within a city their ranks agree exactly). Streamed and cut down to the cities' ZIPs as it is read.
# The site shows the level, ranked within the city, as a neutral attribute (analysis/buyer-attention: a lasting ZIP
# trait; not a grade, a weight or a forecast).
ATTENTION_URL = "https://econdata.s3-us-west-2.amazonaws.com/Reports/Hotness/RDC_Inventory_Hotness_Metrics_Zip_History.csv"
ATTENTION_MONTHS = 3      # the figure is the mean of the latest three months (a ZIP needs all three)
# First three ZIP digits of each city's counties: wider than the city (it is the sales' own ZIPs that are mapped onto
# areas), and the file names no county.
ATTENTION_ZIP3 = {
    "philadelphia": ("191",),
    "nyc": ("100", "101", "102", "103", "104", "110", "111", "112", "113", "114", "116"),
    "chicago": ("600", "601", "602", "603", "604", "605", "606", "607", "608"),
    "alameda": ("945", "946", "947"),
    "san-francisco": ("941",),
    "norfolk": ("235",),
}
ATTENTION_COLUMNS = ["month", "demand", "views_vs_us", "months"]


def parse_attention(lines, zip3, months=ATTENTION_MONTHS):
    """The attention history as an iterable of text lines, cut down to ZIPs starting with one of `zip3` and to the
    latest `months` months held for them. Only those months are kept while reading (memory stays small whatever the
    file's order). Returns (month labels YYYY-MM, oldest first; {zip: {month: (demand_score, views vs US)}})."""
    lines = iter(lines)
    head = next(csv.reader([next(lines).strip("\ufeff\r\n")]))
    col = {name.strip(): i for i, name in enumerate(head)}
    mi, zi, di = col["month_date_yyyymm"], col["postal_code"], col["demand_score"]
    vi = col.get("page_view_count_per_property_vs_us")
    prefixes = tuple(zip3)
    held = {}                      # month -> {zip: (demand, views)}
    for line in lines:
        # the ZIP is the second field: a cheap check before the line is parsed
        comma = line.find(",")
        field = line[comma + 1:line.find(",", comma + 1)] if comma >= 0 else ""
        if field.isdigit() and not field.zfill(5).startswith(prefixes):
            continue
        row = next(csv.reader([line.rstrip("\r\n")]))
        if len(row) <= max(mi, zi, di):
            continue
        z, m = row[zi].strip().zfill(5), row[mi].strip()
        if not z.startswith(prefixes) or len(m) != 6 or not m.isdigit():
            continue
        demand = to_float(row[di])
        if demand is None:
            continue
        month = f"{m[:4]}-{m[4:]}"
        if month not in held:
            if len(held) >= months and month < min(held):
                continue
            held[month] = {}
            if len(held) > months:
                del held[min(held)]
        held[month][z] = (demand, to_float(row[vi]) if vi is not None and vi < len(row) else None)
    labels = sorted(held)
    out = {}
    for month in labels:
        for z, v in held[month].items():
            out.setdefault(z, {})[month] = v
    return labels, out


def attention_rows(labels, parsed, zip3):
    """Lookup rows for one city: ZIPs with a figure in every one of the latest months, and their mean."""
    if not labels:
        return None, {}
    month = labels[-1]
    rows = {}
    for z, by_month in parsed.items():
        if not z.startswith(tuple(zip3)) or any(m not in by_month for m in labels):
            continue
        demand = [by_month[m][0] for m in labels]
        views = [by_month[m][1] for m in labels]
        rows[z] = {"month": month, "demand": round(sum(demand) / len(demand), 3),
                   "views_vs_us": round(sum(views) / len(views), 4) if all(v is not None for v in views) else "",
                   "months": len(labels)}
    return month, rows


def harvest_attention(ctx, city, report, cache):
    """Buyer attention by ZIP from Realtor.com Economic Research (monthly). A HEAD request first: when the file has
    not changed since the last pull and the lookup is held, nothing is downloaded. The file is read once per run for
    every city, streamed line by line and never held whole."""
    name = f"{city}_attention"
    if "version" not in cache:
        h = ctx.client.head(ATTENTION_URL)
        cache["version"] = h.get("etag") or h.get("last-modified") or ""
    version = cache["version"]
    if version and version == ctx.state.get("attention_version") and ctx.store.read_lookup(name) and not ctx.full:
        report["skipped"] = "unchanged since the last pull"
        return
    if "parsed" not in cache:
        every = tuple(p for prefixes in ATTENTION_ZIP3.values() for p in prefixes)
        cache["parsed"] = ctx.client.get_lines(ATTENTION_URL, lambda lines: parse_attention(lines, every))
    labels, parsed = cache["parsed"]
    month, rows = attention_rows(labels, parsed, ATTENTION_ZIP3[city])
    report["fetched"] = sum(1 for z in parsed if z.startswith(ATTENTION_ZIP3[city]))
    report["kept"] = len(rows)
    if report["fetched"] > len(rows):
        report["rejected"]["not in all of the latest three months"] = report["fetched"] - len(rows)
    if not rows:
        raise FetchError("no buyer-attention figures for this city's ZIP codes")
    ctx.store.write_lookup(name, rows, ATTENTION_COLUMNS)
    ctx.state["attention_version"] = version
    ctx.state["attention_month"] = month


def harvest_boundaries(ctx, city, report):
    """Official area outlines: they place sales where the sales files do not name the neighbourhood (Philadelphia),
    and they decide which area each resident and incident counts in (Philadelphia, Chicago)."""
    spec = CITIES_BOUNDARIES.get(city)
    path = ctx.store.boundary_path(city)
    if not spec:
        report["skipped"] = "no official outlines for this city's areas"
        return
    if os.path.exists(path) and not ctx.full:
        report["skipped"] = "boundaries already held"
        return
    if spec.get("robots"):      # a host read through the engine's robots rule (Norfolk's GIS server)
        from .robots import obey_robots
        host = spec["url"].split("/")[2]
        obey_robots(ctx.client, host, ["/" + spec["url"].split("/", 3)[3].split("?")[0]], "Realist", 1.0, log=ctx.log)
    body = ctx.client.get_bytes(spec["url"])
    features = json.loads(body)["features"]
    report["fetched"] = report["kept"] = len(features)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)


def harvest_zip_outlines(ctx, city, report):
    """Official ZIP code outlines for a city whose sales carry no ZIP (San Francisco): each sale's ZIP is found by
    point in polygon at build time (analytics.place_zips). Fetched once; the site's ZIP-based figures hang on them."""
    from .robots import obey_robots      # imported here: robots is only needed for this one-off download
    spec = CITIES_ZIP_OUTLINES[city]
    path = zip_outline_path(ctx.store, city)
    if os.path.exists(path) and not ctx.full:
        report["skipped"] = "ZIP outlines already held"
        return
    host = spec["url"].split("/")[2]
    obey_robots(ctx.client, host, ["/" + spec["url"].split("/", 3)[3]], "Realist", 1.0, log=ctx.log)
    body = ctx.client.get_bytes(spec["url"])
    features = json.loads(body)["features"]
    if not features or not all((f.get("properties") or {}).get(spec["name"]) for f in features):
        raise FetchError("ZIP outlines: no features or a feature with no ZIP code")
    report["fetched"] = report["kept"] = len(features)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)


def harvest_places(ctx, city, report):
    """Census town outlines (2020 incorporated places and census-designated places, public domain) for a city whose
    areas are pieces of several towns: residents and incidents are counted only within their own town
    (analytics.by_place). Only the towns named in the spec are kept. Fetched once."""
    spec = CITIES_PLACES[city]
    path = os.path.join(ctx.store.root, "_lookups", f"{city}_places.geojson")
    if spec.get("zip_layer") is not None:
        harvest_zctas(ctx, city, spec, report)
    if os.path.exists(path) and not ctx.full:
        report["skipped"] = "town outlines already held"
        return
    names = ",".join("'" + n.replace("'", "''") + "'" for n in spec["towns"])
    features = []
    for layer in spec["layers"]:
        data = ctx.client.get_json(f"{spec['service']}/{layer}/query", {
            "where": f"STATE='{spec['state']}' AND BASENAME IN ({names})", "outFields": "BASENAME,GEOID",
            "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
        if "features" not in data:
            raise FetchError(f"census places: unexpected response {str(data)[:200]}")
        features += data["features"]
    report["fetched"] = report["kept"] = len(features)
    missing = set(spec["towns"]) - {f["properties"]["BASENAME"] for f in features}
    if missing:
        raise FetchError(f"census places: no outline for {', '.join(sorted(missing))}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)


def harvest_zctas(ctx, city, spec, report):
    """Census 2020 ZIP code tabulation area outlines (public domain, the same TIGERweb service as the town outlines)
    over the county's box (spec "bbox": west, south, east, north), kept for the ZIP codes the county's areas use
    (spec "zip_prefixes"): residents and incidents count in the ZIP outline they fall in, clipped to their town
    (analytics.by_place). Fetched once."""
    path = os.path.join(ctx.store.root, "_lookups", f"{city}_zctas.geojson")
    if os.path.exists(path) and not ctx.full:
        return
    data = ctx.client.get_json(f"{spec['service']}/{spec['zip_layer']}/query", {
        "where": "1=1", "geometry": ",".join(str(v) for v in spec["bbox"]), "geometryType": "esriGeometryEnvelope",
        "inSR": "4326", "spatialRel": "esriSpatialRelIntersects", "outFields": "ZCTA5,GEOID",
        "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
    if "features" not in data:
        raise FetchError(f"census ZIP outlines: unexpected response {str(data)[:200]}")
    prefixes = tuple(spec.get("zip_prefixes", ("",)))
    features = [f for f in data["features"] if str((f.get("properties") or {}).get("ZCTA5") or "").startswith(prefixes)]
    if not features:
        raise FetchError("census ZIP outlines: none in the county's box")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)


# ---- jobs by census block: Census LEHD LODES Workplace Area Characteristics -----------------------------------------
# Not part of the build (owner decision 2026-11-30): the property figure is per residents only, so harvest() no longer
# runs this and production makes no LODES request. Kept for the analysis that tested residents plus workers
# (analysis/property-v2). All jobs (segment S000, job type JT00), total jobs (C000) only, per 2020 census block, at the block's internal point from the LODES geography crosswalk. No other column is
# kept (the files also hold breakdowns by worker characteristics; the site carries no demographic data).
LODES = "https://lehd.ces.census.gov/data/lodes/LODES8/{st}/"
LODES_STATE = {"philadelphia": "pa", "nyc": "ny", "chicago": "il"}
JOBS_COLUMNS = ["lat", "lon", "jobs", "year"]


def _gunzip_text(body):
    return (gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body).decode("utf-8")


def parse_wac(text):
    """{block: total jobs} from a LODES WAC file (w_geocode, C000; every other column is ignored)."""
    rows = csv.reader(io.StringIO(text))
    head = next(rows)
    gi, ji = head.index("w_geocode"), head.index("C000")
    return {r[gi]: int(r[ji]) for r in rows if r and int(r[ji]) > 0}


def parse_xwalk(text, blocks):
    """{block: (lat, lon)} for the wanted blocks from a LODES geography crosswalk (tabblk2020, blklatdd, blklondd)."""
    rows = csv.reader(io.StringIO(text))
    head = next(rows)
    bi, la, lo = head.index("tabblk2020"), head.index("blklatdd"), head.index("blklondd")
    return {r[bi]: (float(r[la]), float(r[lo])) for r in rows if r and r[bi] in blocks}


def jobs_rows(city, jobs, points, year):
    """The lookup rows for one city: blocks in its counties with jobs and a point. Block GEOIDs start with the county."""
    prefixes = tuple(s + c for s, c in COUNTIES[city]["fips"])
    return {b: {"lat": round(points[b][0], 6), "lon": round(points[b][1], 6), "jobs": n, "year": year}
            for b, n in jobs.items() if b.startswith(prefixes) and b in points}


def harvest_jobs(ctx, city, report, cache):
    """Total jobs per census block for the city's counties, from the latest LODES year published (looked for at most
    monthly; the release is yearly). One WAC file and one crosswalk per state, read once per run."""
    name = f"{city}_jobs"
    checked = ctx.state.get("jobs_checked")
    if ctx.store.read_lookup(name) and not ctx.full and checked and (ctx.today - dt.date.fromisoformat(checked)).days < ACS_REFRESH_DAYS:
        report["skipped"] = f"checked {checked}; published yearly"
        return
    st = LODES_STATE[city]
    base = LODES.format(st=st)
    key = f"lodes_{st}"
    if key not in cache:
        year = None
        for y in range(ctx.today.year - 1, ctx.today.year - 6, -1):
            try:
                ctx.client.head(f"{base}wac/{st}_wac_S000_JT00_{y}.csv.gz")
                year = y
                break
            except FetchError:
                continue
        if year is None:
            raise FetchError("no LODES WAC year answered")
        if year == ctx.state.get("jobs_year") and ctx.store.read_lookup(name) and not ctx.full:
            ctx.state["jobs_checked"] = ctx.today.isoformat()
            report["skipped"] = f"LODES {year} unchanged"
            return
        jobs = parse_wac(_gunzip_text(ctx.client.get_bytes(f"{base}wac/{st}_wac_S000_JT00_{year}.csv.gz")))
        points = parse_xwalk(_gunzip_text(ctx.client.get_bytes(f"{base}{st}_xwalk.csv.gz")), jobs)
        cache[key] = (year, jobs, points)
    year, jobs, points = cache[key]
    rows = jobs_rows(city, jobs, points, year)
    report["fetched"] = len(rows)
    report["kept"] = len(rows)
    if not rows:
        raise FetchError("no jobs for this city's counties")
    ctx.store.write_lookup(name, rows, JOBS_COLUMNS)
    ctx.state.update(jobs_year=year, jobs_checked=ctx.today.isoformat())


def not_covered(report):
    report["skipped"] = "not yet covered for this city"


def failure_code(error):
    """A context pull's failure as the run log's kind/reason code, with the HTTP status when the server gave one
    ("server/other_http, HTTP 401"): never the error's own text."""
    import re
    kind, reason = runlog.classify(error)
    status = re.search(r" returned (\d{3})\b", str(error))
    if status and kind == "internal":
        kind, reason = "server", "other_http"
    return f"{kind}/{reason}" + (f", HTTP {status.group(1)}" if status else "")


def harvest(ctx, city, cache):
    """Run the context pulls for one city. A failure here is reported but never blocks the sales data.

    A city with no CRIME entry has no incident pull, and one with no COUNTIES entry no population, rent, listing or
    buyer-attention pull; each is reported as skipped, and the site shows those figures as not available. A city whose
    sales carry no ZIP code (San Francisco) first gets the ZIP outlines its sales are placed in."""
    has_crime, has_county = city in CRIME, city in COUNTIES and city in ATTENTION_ZIP3
    jobs = [
        ("Reported crime incidents", CRIME[city]["publisher"] if has_crime else "City police data",
         (lambda r: harvest_crime(ctx, city, r)) if has_crime else not_covered),
        ("Residents per block group", "U.S. Census Bureau, 2020 Census", lambda r: harvest_population(ctx, city, r)),
        ("Rent index by ZIP code", "Zillow Observed Rent Index", lambda r: harvest_rents(ctx, city, r, cache)),
        ("Rents tenants pay, by census tract", "U.S. Census Bureau, American Community Survey 5-year",
         lambda r: harvest_census_rents(ctx, city, r, cache.setdefault("census", {}))),
        ("Small Area Fair Market Rents by ZIP code", "U.S. Department of Housing and Urban Development (HUD USER)",
         lambda r: harvest_safmr(ctx, city, r)),
        ("Listings by ZIP code", "Zillow Research", lambda r: harvest_listings(ctx, city, r, cache.setdefault("listings", {}))),
        ("Buyer attention by ZIP code", "Realtor.com® Economic Research",
         lambda r: harvest_attention(ctx, city, r, cache.setdefault("attention", {}))),
        ("Neighborhood boundaries", "City open data (GeoJSON)", lambda r: harvest_boundaries(ctx, city, r)),
    ]
    if city in CITIES_PLACES:
        jobs.append(("Town outlines", "U.S. Census Bureau, 2020 places (TIGERweb)", lambda r: harvest_places(ctx, city, r)))
    if city in CITIES_ZIP_OUTLINES:     # first: the ZIP-based pulls are only of use once the sales can be given a ZIP
        jobs.insert(0, ("ZIP code outlines", "City open data (GeoJSON)", lambda r: harvest_zip_outlines(ctx, city, r)))
    if not has_county:
        jobs = [(name, dataset, job if name in ("Reported crime incidents", "Neighborhood boundaries", "ZIP code outlines") else not_covered)
                for name, dataset, job in jobs]
    # property characteristics and assessment history for the price-drivers model (each skipped while current)
    for name, dataset, fn in characteristics.CITIES.get(city, {}).get("jobs", []):
        jobs.append((name, dataset, lambda r, fn=fn: fn(ctx, r)))
    errors = []
    for name, dataset, job in jobs:
        report = {"name": name, "dataset": dataset, "fetched": 0, "kept": 0, "new": 0, "updated": 0, "unchanged": 0,
                  "rejected": {}, "skipped": None, "context": True}
        before = ctx.client.stats["requests"]
        try:
            job(report)
        except Exception as e:     # the public log and run report carry a reason code, never the error's text (a
            code = failure_code(e)     # server's error page, a URL): engine/runlog.py
            report["skipped"] = f"failed: {type(e).__name__} ({code})"
            errors.append(f"{name}: {code}")
        report["requests"] = ctx.client.stats["requests"] - before
        ctx.reports.append(report)
        ctx.log(f"  {name}: " + (f"skipped ({report['skipped']})" if report["skipped"] else
                                 f"read {report['fetched']:,}, kept {report['kept']:,}, {report['requests']} requests"))
    return errors
