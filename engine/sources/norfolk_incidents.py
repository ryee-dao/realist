"""Police-reported incidents in Norfolk, Virginia, placed by block.

Source: City of Norfolk open data (data.norfolk.gov r7bn-2egr, "Police Incident Reports", Norfolk Police Department,
no licence stated): a rolling five years, one row per incident (inci_id), classed under one offence. Rows carry no
coordinates: each gives the hundred block ("400" for 400-499) and street of the incident, and the police car district
("zone") it fell in. Each incident is placed at the centre of its block from the city's Address Information file
(ere7-kake, the file engine/sources/norfolk.py places sales with): the median point of the block's address points.
  * Street names are matched in one written form (street_key): suffixes shortened one way (STREET and ST both "ST",
    the police's AV, BL, PKY, CRT ...), a doubled suffix ("TIDEWATER DR DR") written once, and a leading or trailing
    direction (N, S, E, W) kept apart. The police file often leaves the direction out: a block is then matched on the
    street alone, and the direction, where given, picks that side's points (E or W Little Creek Road).
  * A block whose address points lie in several police car districts (a long block, or a street's two sides) keeps
    the points in the incident's own district.
  * When the incident's district is not among the block's (or none is given), the incident is placed only when the
    block's points sit within COMPACT_M of their centre (one short block: the district boundary or the file's district
    is off by a little); else it is left out.
  * An incident with no street or block number, or a block the address file does not hold, is left out. Nothing is
    guessed. Left out in the 12 months to Nov 2026 (checked 2026-12-13): 5.8% of counted incidents, 9.0% of violent
    ones (robbery 11.9%, aggravated assault 8.9%), 5.5% of property ones; each run keeps its own share
    (context.harvest_crime "crime_unplaced"), and the violent one is shown beside every violent figure.
Only the offence, block number, street, district and date are read; no other field is requested. Only grid counts
at the placed point (the city's "cell": 1/100000 degree) are kept.

Robots: data.norfolk.gov's robots.txt is obeyed (the data API allowed, Crawl-delay 1, checked 2026-12-12) through
robots.obey_robots, at a 1-second pace at least.
"""
import re
import statistics
from collections import Counter, defaultdict

from ..http import FetchError, socrata_pages, sql_date
from ..robots import obey_robots
from . import FormatChanged

BASE = "https://data.norfolk.gov"
HOST = "data.norfolk.gov"
DATASET = "r7bn-2egr"                 # Police Incident Reports (rolling five years)
ADDRESSES = "ere7-kake"               # Address Information: address points with their police car district
PACE = 1.0                            # Crawl-delay: 1
ROBOTS_AGENT = "Realist"
COMPACT_M = 150                       # a block whose points all lie this close to its centre is placed whatever the district

# ---- offences --------------------------------------------------------------------------------------------------
# Every offence name in the file (2021-12-12 to 2026-12-12, 146 names: 30 counted, 116 not), classed by the FBI's long-running Part I
# definitions the other cities use. Each counted name maps to (offence group, property kind); the kind matters for
# property only. Checked against the FBI's per-agency counts for Norfolk Police Department (ORI VA1170000, Crime Data
# Explorer, api.usa.gov/crime/fbi/cde/summarized/agency/VA1170000/<offence>), see OFFICIAL below.
# Aggravated assault: Virginia reports by NIBRS, where an aggravated assault is an attack in which the offender uses
# or displays a weapon in a threatening manner, or the victim is seriously hurt. Shooting into an occupied dwelling or
# vehicle and brandishing a firearm meet that definition, and without them the city's file reaches 46% of the
# official count for 2023 (with them 88%; the rest is mostly the official count being per victim, not per incident).
COUNTED = {
    "HOMICIDE": ("homicide", None),
    "RAPE": ("rape", None),                                  # rape, sodomy and sexual assault with an object: the
    "FORCIBLE SODOMY": ("rape", None),                       # FBI's revised rape definition (NIBRS 11A, 11B, 11C)
    "OBJECT SEXUAL PENETRATION": ("rape", None),
    "ROBBERY - INDIVIDUAL": ("robbery", None),
    "ROBBERY - BUSINESS": ("robbery", None),
    "ROBBERY - CARJACKING": ("robbery", None),
    "ROBBERY - HOME INVASION": ("robbery", None),
    "AGGRAVATED ASSAULT": ("aggravated_assault", None),
    "DOMESTIC-AGGRAVATED ASSAULT": ("aggravated_assault", None),
    "AGGRAVATED ASSAULT - LEO": ("aggravated_assault", None),
    "SHOOT INTO OCCUPIED DWELLING": ("aggravated_assault", None),
    "SHOOT INTO OCCUPIED VEHICLE": ("aggravated_assault", None),
    "BRANDISHING FIREARM": ("aggravated_assault", None),
    "BURGLARY - RESIDENCE": ("burglary", "burglary_home"),
    "BURGLARY - COMMERCIAL": ("burglary", "burglary_other"),
    "BURGLARY - NONRESIDENCE": ("burglary", "burglary_other"),
    "LARCENY - FROM AUTO": ("larceny", "from_vehicle"),
    "LARCENY - PARTS FROM AUTO": ("larceny", "from_vehicle"),
    "SHOPLIFTING & CONCEALMENT": ("larceny", "retail"),
    "LARCENY (ALL OTHERS)": ("larceny", "theft_other"),
    "LARCENY - FROM BUILDING": ("larceny", "theft_other"),
    "LARCENY - OF BICYCLE": ("larceny", "theft_other"),
    "LARCENY, FROM COIN OPERATED MACHINES": ("larceny", "theft_other"),
    "LARCENY, 3RD OFFENSE": ("larceny", "theft_other"),
    "POCKETPICKING": ("larceny", "theft_other"),
    "PURSE SNATCHING": ("larceny", "theft_other"),           # NIBRS 23B, a larceny (no force beyond the snatch)
    "STOLEN VEHICLE": ("vehicle_theft", "vehicle_theft"),
    "UNAUTHORIZED USE OF VEHICLE": ("vehicle_theft", "vehicle_theft"),   # joyriding: motor vehicle theft (NIBRS 240)
    "ARSON": ("arson", "arson"),
}
VIOLENT = ["homicide", "rape", "robbery", "aggravated_assault"]
PROPERTY = ["burglary", "larceny", "vehicle_theft", "arson"]

# Not counted, every other name in the file, with the reason where the name sounds close to a counted offence.
NOT_COUNTED = {
    # not Part I: lesser assaults, threats and sex offences outside the rape definition
    "SIMPLE ASSAULT", "SIMPLE ASSAULT-LEO", "DOMESTIC-SIMPLE ASSAULT", "INTIMIDATION", "THREATEN BODILY HARM",
    "ROAD RAGE THREAT", "THREAT TO BURN", "BOMB THREAT", "STALKING", "HARASSMENT BY COMPUTER", "OBSCENE COMMUNICATIONS",
    "AGGRAVATED SEXUAL BATTERY", "SEXUAL BATTERY", "FORCIBLE FONDLING (Child)",        # fondling (NIBRS 11D), not rape
    "CARNAL KNOWLEDGE", "INCEST",                                                       # non-forcible (NIBRS 36A, 36B)
    "INDECENT EXPOSURE", "INDECENT EXPOSURE, 3RD Offense", "INDECENT LIBERTIES W/ CHILD",
    "INDECENT LIBERTIES W/ CHILD (Custodial care)", "CONTRIBUTING (SEX RELATED CASES ONLY)",
    "PORNOGRAPHY/OBSCENE MATERIAL", "UNLAWFUL DISSEMINATION OR SALE OF IMAGES OF ANOTHER",
    "HUMAN TRAFFICKING, COMMERCIAL SEX ACTS", "PROSTITUTION", "PROSTITUTION, ASSISTING/PROMOTING",
    "PROSTITUTION-SOLICT FOR", "SOLICITATION OF PROSTITUTION",
    # deaths that are not murder: the FBI's murder count leaves out negligent and justifiable killings
    "JUSTIFIABLE HOMICIDE", "NEGLIGENT MANSLAUGHTER", "ACCIDENTAL DEATH", "NATURAL DEATH", "UNDETERMINED DEATH",
    "SUICIDE", "AUTO FATALITY", "HIT & RUN FATALITY", "DRUG OVERDOSE", "ACCIDENTAL INJURY",
    # firearms offences with no one attacked: weapons law, not assault
    "RECKLESS USE OF FIREARM", "CONCEALED WEAPON", "WEAPONS VIOLATIONS (all others)",
    "FAIL TO CARRY CONCEALED HANDGUN PERMIT.", "PROHIBITED CONDUCT WITH CONCEALED WEAPON",
    "FIREARM WITH NARCOTICS WITH INTENT",
    "PURCHASE OR TRANSPORTATION OF FIREARM BY PERSONS SUBJECT TO PROTECTIVE ORDERS; PENALTIES.",
    "THROW OBJECT/MOVING VEHICLE",                    # missile at a vehicle: not recorded as an attack on a person
    # not theft: fraud, damage, stolen goods, a vehicle stolen elsewhere and found here
    "RECOVERED VEHICLE- STOLEN OTHER JURISDICTION", "TAMPERING WITH AUTO", "POSSESS STOLEN PROPERTY",
    "RECEIVE STOLEN PROPERTY", "POSSESS BURGLARY TOOLS", "EMBEZZLEMENT", "EXTORTION", "COUNTERFEITING", "FORGERY",
    "UTTERING", "BAD CHECK", "IDENTITY THEFT", "IMPERSONATION", "IMPERSONATE A POLICE OFFICER", "FRAUD, CREDIT CARD/ATM",
    "FRAUD, FALSE PRETENSES", "FRAUD, IMPERSONATION", "FRAUD, Welfare", "FRAUD, Wire", "PRESCRIPTION FRAUD",
    "DEFRAUDING HOTELS, MOTELS <$200", "DEFRAUDING HOTELS, MOTELS >=$200", "HACKING/COMPUTER INVASION",
    "VANDALISM", "GRAFFITI (VANDALISM)", "DAMAGE PRIVATE PROPERTY", "DAMAGE PUBLIC PROPERTY", "DUMPING TRASH",
    "FIRE BOMBING",                                   # making or holding a fire bomb, not a fire set (not arson)
    "LOST PROPERTY", "HIT & RUN - PROPERTY", "HIT & RUN - PERSONAL INJURY",
    # everything else
    "ABDUCTION", "KIDNAPPING", "KIDNAPPING BY PARENT", "KIDNAPPING BY PARENT: REMOVING FROM STATE",
    "ABUSE/NEGLECT INCAPACITATED ADULT", "CHILD ABUSE (FELONY)", "CHILD ABUSE (FELONY) by Family Member",
    "CHILD ABUSE (MISD)", "CHILD ABUSE (MISD) by Family Member", "CHILD ENDANGERMENT", "CHILD NEGLECT", "ANIMAL CRUELTY",
    "ALL OTHER OFFENSES", "OTHER CRIME OFFENSE", "CURFEW/LOITERING/VAGRANCY VIOLATIONS", "DISORDERLY CONDUCT",
    "DISORDERLY CONDUCT IN PUBLIC PLACES", "DRINKING WHILE OPERATING MOTOR VEHICLE", "DRIVING UNDER THE INFLUENCE",
    "DRIVING UNDER THE INFLUENCE (EXCEPT MARIJUANA)", "DUI - MARIJUANA", "DRUG PARAPHERNALIA", "NARCOTIC VIOLATIONS",
    "NARCOTICS VIOLATIONS (FELONY)", "PC - BUY", "LIQUOR LAW VIOLATIONS", "ESCAPE", "FLIGHT TO AVOID/FUGITIVE",
    "FAILURE TO COMPLY WITH ORDER OR DECREE", "FALSE FIRE ALARM", "OBSTRUCT JUSTICE", "TRESPASSING",
    "PUBLISH NAME OR PHOTO WITH INTENT TO HARASS, ETC.", "WARRANT (Out of State)", "LOST CHILD", "MISSING PERSON",
    "RUNAWAY", "RUNAWAY - OUT OF CITY",
}
# a name neither list holds that reads like a counted offence stops the read (a renamed offence would be lost quietly)
_LOOKS_COUNTED = re.compile(r"HOMICIDE|MURDER|RAPE|SODOMY|PENETRATION|ROBBERY|AGGRAVATED|SHOOT|BRANDISH|BURGLAR|"
                            r"LARCENY|THEFT|SHOPLIFT|STOLEN|ARSON|CARJACK|SNATCH|POCKET")

# Our count against the FBI's for Norfolk Police Department (ORI VA1170000, Crime Data Explorer summarized counts,
# "actuals", api.usa.gov/crime/fbi/cde/summarized/agency/VA1170000/<offence>?from=01-YYYY&to=12-YYYY; the city's file
# by date of occurrence, all incidents placed or not; read 2026-12-12). The FBI counts an assault per victim, the
# city's file per incident. Aggravated assault 2023 without the shootings and brandishing: 404 (0.46 of the FBI's).
# Larceny runs 0.87 for 2023, and about 0.75 for 2024 by a secondary source quoting the FBI's data (plaincrime.com,
# not checked against the FBI directly): the file classes each incident under one offence, so a theft filed under
# another first offence is not seen. Norfolk Police Department's own 2024 year-end count of aggravated assaults, 532
# (as reported in the audit of 2026-12-13), is close to the file's aggravated assaults and shootings into occupied
# dwellings and vehicles without brandishing: 519 in 2024 by date of occurrence in the CSV export of 2026-12-12 (0.98).
# The FBI's count (per victim) includes brandishing, an assault with a displayed weapon, as this reader does.
# 2024 by offence and 2025 could not be read (the public demo key's hourly limit).
OFFICIAL = {
    # offence group: {year: (our count, FBI count)}
    "homicide": {2023: (42, 43), 2024: (34, 36)},
    "rape": {2023: (121, 116), 2024: (114, 106)},
    "robbery": {2023: (222, 209)},
    "aggravated_assault": {2023: (778, 885)},
    "violent": {2023: (1163, 1253), 2024: (1006, 1105)},
    "burglary": {2023: (573, 590)},
    "larceny": {2023: (5857, 6767)},
    "vehicle_theft": {2023: (1588, 1516)},
    "arson": {2023: (17, 19)},
}


def classify(offence):
    """(offence group, property kind) of a counted offence name, else None."""
    return COUNTED.get((offence or "").strip())


def unknown_counted(names):
    """Offence names neither list holds that read like a counted offence."""
    return sorted(n for n in names if n and n not in COUNTED and n not in NOT_COUNTED and _LOOKS_COUNTED.search(n.upper()))


# ---- street names and blocks --------------------------------------------------------------------------------------
SUFFIX = {
    "STREET": "ST", "ST": "ST", "AVENUE": "AVE", "AVE": "AVE", "AV": "AVE", "ROAD": "RD", "RD": "RD",
    "DRIVE": "DR", "DR": "DR", "BOULEVARD": "BLVD", "BLVD": "BLVD", "BL": "BLVD", "COURT": "CT", "CT": "CT", "CRT": "CT",
    "CIRCLE": "CIR", "CIR": "CIR", "CI": "CIR", "CRESCENT": "CRES", "CRES": "CRES", "CR": "CRES", "PLACE": "PL", "PL": "PL",
    "LANE": "LN", "LN": "LN", "TERRACE": "TER", "TER": "TER", "TE": "TER", "WAY": "WAY", "WY": "WAY",
    "PARKWAY": "PKWY", "PKWY": "PKWY", "PKY": "PKWY", "PW": "PKWY", "ARCH": "ARCH", "ARC": "ARCH",
    "HIGHWAY": "HWY", "HWY": "HWY", "HY": "HWY", "HW": "HWY", "GARDENS": "GDNS", "GDNS": "GDNS",
    "SQUARE": "SQ", "SQ": "SQ", "TRAIL": "TRL", "TRL": "TRL", "TR": "TRL", "POINT": "PT", "PT": "PT",
    "LANDING": "LNDG", "LNDG": "LNDG", "CHASE": "CHASE", "CHAS": "CHASE", "QUARTER": "QTR", "QTR": "QTR",
    "TUNNEL": "TUNL", "TUNL": "TUNL", "BRIDGE": "BRDG", "BRDG": "BRDG", "EXTENSION": "EXT", "EXT": "EXT", "EX": "EXT",
}
DIRECTION = {"N": "N", "S": "S", "E": "E", "W": "W", "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W"}


def street_key(text):
    """(direction or "", street) in one written form: "E LITTLE CREEK ROAD ROAD" -> ("E", "LITTLE CREEK RD")."""
    words = [SUFFIX.get(w, w) for w in re.sub(r"[^A-Z0-9 ]", " ", str(text or "").upper()).split()]
    while len(words) > 1 and words[-1] == words[-2]:
        words.pop()
    direction = ""
    if len(words) > 2 and words[0] in DIRECTION:          # "WEST AVE" is a street called West
        direction, words = DIRECTION[words[0]], words[1:]
    if len(words) > 2 and words[-1] in DIRECTION:
        direction, words = direction or DIRECTION[words[-1]], words[:-1]
    return direction, " ".join(words)


def block_number(value):
    """The hundred block of a house or block number ("400", 412.0 -> 4), or None."""
    m = re.match(r"\s*(\d+)", str(value or ""))
    return int(m.group(1)) // 100 if m else None


def build_blocks(rows):
    """{(hundred block, street): [(lat, lon, district, direction)]} from Address Information rows; one entry per
    distinct point, so a building with many units counts once."""
    blocks = defaultdict(set)
    for r in rows:
        num = block_number(r.get("house_number"))
        direction, street = street_key(r.get("full_street_name"))
        try:
            lat, lon = float(r.get("parcel_centroid_latitude")), float(r.get("parcel_centroid_longitude"))
        except (TypeError, ValueError):
            continue
        if num is None or not street:
            continue
        blocks[(num, street)].add((round(lat, 6), round(lon, 6), str(r.get("police_car_district") or "").strip(), direction))
    return {k: sorted(v) for k, v in blocks.items()}


def _metres(a, b):
    dy = (a[0] - b[0]) * 111200
    dx = (a[1] - b[1]) * 111200 * 0.80     # cos(36.9 degrees)
    return (dx * dx + dy * dy) ** 0.5


def _centre(points):
    return statistics.median(p[0] for p in points), statistics.median(p[1] for p in points)


def place(blocks, number, street, zone):
    """((lat, lon), None) for an incident at its block's centre, or (None, why) when it is left out."""
    if not str(street or "").strip():
        return None, "no street"
    num = block_number(number)
    if num is None:
        return None, "no block number"
    direction, name = street_key(street)
    points = blocks.get((num, name))
    if not points:
        return None, "block not in the address file"
    if direction and any(p[3] == direction for p in points):
        points = [p for p in points if p[3] == direction]
    zone = str(zone or "").strip()
    same = [p for p in points if p[2] == zone]
    if same:
        return _centre(same), None
    centre = _centre(points)
    if all(_metres(centre, p) <= COMPACT_M for p in points):
        return centre, None
    return None, "district not on a long block"


# ---- reading ------------------------------------------------------------------------------------------------------
def _robots(client):
    done = client.__dict__.setdefault("robots_done", set())
    if HOST not in done:
        obey_robots(client, HOST, [f"/resource/{DATASET}.json", f"/resource/{ADDRESSES}.json"], ROBOTS_AGENT, PACE)
        done.add(HOST)


def address_blocks(client):
    """The address file's blocks, read once per run (held on the client)."""
    held = client.__dict__.get("norfolk_blocks")
    if held is None:
        rows = socrata_pages(client, BASE, ADDRESSES, "house_number, full_street_name, parcel_centroid_latitude, "
                             "parcel_centroid_longitude, police_car_district", "parcel_centroid_latitude is not null")
        held = client.__dict__["norfolk_blocks"] = build_blocks(rows)
        if not held:
            raise FetchError(f"{ADDRESSES}: no address points")
    return held


def incidents(client, start, end):
    """The counted incidents dated in [start, end): (offence, block number, street, district)."""
    names = ", ".join("'" + n.replace("'", "''") + "'" for n in sorted(COUNTED))
    where = f"date_occu >= '{sql_date(start)}' and date_occu < '{sql_date(end)}'"
    seen = [r.get("offense") for r in client.get_json(f"{BASE}/resource/{DATASET}.json", {
        "$query": f"select offense, count(*) as n where {where} group by offense limit 1000"})]
    odd = unknown_counted(seen)
    if odd:
        raise FormatChanged(f"{DATASET}: offence names not classed: {', '.join(odd)[:200]}")
    for r in socrata_pages(client, BASE, DATASET, "inci_id, offense, streetno, street, zone",
                           f"{where} and offense in ({names})"):
        yield r.get("offense"), r.get("streetno"), r.get("street"), r.get("zone")


def tally(rows, blocks, cell):
    """(grid rows {la, lo, o, k, n}, Counter of placed / left-out reasons) for (offence, number, street, zone) rows.
    A left-out incident gives a row with no point and its reason ("why")."""
    counts, why, left = Counter(), Counter(), Counter()
    for offence, number, street, zone in rows:
        cls = classify(offence)
        if cls is None:
            continue
        group, kind = cls
        point, reason = place(blocks, number, street, zone)
        if point is None:
            why[reason] += 1
            left[(group, kind or "theft_other", reason)] += 1
            continue
        why["placed"] += 1
        counts[(round(point[0] * cell) / cell, round(point[1] * cell) / cell, group, kind or "theft_other")] += 1
    out = [{"la": la, "lo": lo, "o": o, "k": k, "n": n} for (la, lo, o, k), n in counts.items()]
    # left out: no point, and the reason (context.harvest_crime counts them as rejected, so the run report gives the
    # placed share)
    out += [{"la": None, "lo": None, "o": o, "k": k, "n": n, "why": f"not placed: {r}"} for (o, k, r), n in left.items()]
    return out, why


def cells(client, spec, start, end, cell):
    """Grid rows of Norfolk's counted incidents in [start, end), and a row per reason for those left out."""
    _robots(client)
    out, why = tally(incidents(client, start, end), address_blocks(client), cell)
    total = sum(why.values())
    if total and why["placed"] < 0.85 * total:       # far below the ~95% checked: the file or the address match changed
        raise FormatChanged(f"{DATASET}: only {why['placed']:,} of {total:,} incidents placed by block")
    return out


def latest(client):
    _robots(client)
    rows = client.get_json(f"{BASE}/resource/{DATASET}.json", {"$query": "select max(date_occu) as d"})
    return str(rows[0]["d"])
