"""Police-recorded incidents in Alameda County, from the two departments whose open data reconcile with the state's
counts (audit 2026-12-03, against the California DOJ's Crimes and Clearances per agency): the Oakland Police
Department (CrimeWatch, data.oaklandca.gov ppgh-7dqv) and the Berkeley Police Department (cases with locations,
ArcGIS Online). Property incidents only (burglary, larceny-theft, motor vehicle theft, arson):
  * Oakland's violent incidents do not reconcile (2023-2025 at 0.71, 0.67 and 0.63 of the state's count: the state
    counts per victim and moved domestic-violence injuries into aggravated assault in 2023; no defensible mapping of
    the city's file gets within 15%), and the "HOMICIDE" rows are mostly death investigations ("SC UNEXPLAINED
    DEATH"): violent incidents are not published for the county.
  * Berkeley's violent incidents reconcile (0.90-1.13), but they would cover 8 areas only, and a sixth of them carry no
    location (withheld for domestic violence and sexual assault): not published either.
  * Property reconciles: Oakland 1.05, 0.90, 0.99 and Berkeley 1.00, 0.98, 0.99 of the state's count for 2023-2025.
  * The Sheriff's Office file (Crime_Reports_Jul2022_Present) lists arrests, not reported crimes (about a tenth of the
    state's property count for the unincorporated areas): not used. Hayward publishes 180 rolling days only (would
    need daily archiving): not used. The other cities publish no open incident data.
Each case is counted once (the files hold one row per charge), violent before property (the FBI hierarchy, as the
other cities' files are): a case with any violent charge is not a property incident. Rows are read with their case
number, type, description or statute, date and point only; no address field is ever requested. Points are counted on
the engine's grid (context.CELL); nothing else is kept.
"""
import datetime as dt
import re

from ..http import FetchError
from ..robots import obey_robots

ROBOTS_AGENT = "Realist"
PACE = 1.0
PROPERTY = ["burglary", "larceny", "vehicle_theft", "arson"]

# ---- Oakland: CrimeWatch, one row per charge (paste from the audit's oak_mapping.py) ----
OAK_VIOLENT_TYPES = ['HOMICIDE', 'FORCIBLE RAPE', 'ATTEMPTED RAPE', 'ROBBERY', 'FELONY ASSAULT']
OAK_DEATH_ONLY = ['SC UNEXPLAINED DEATH', 'CONCL/ETC ACCIDENTL DEATH']  # a HOMICIDE row with one of these is not counted
OAK_PROPERTY_TYPES = ['BURG - RESIDENTIAL', 'BURG - COMMERCIAL', 'BURG - OTHER', 'BURG - AUTO', 'STOLEN VEHICLE', 'STOLEN AND RECOVERED VEHICLE', 'PETTY THEFT', 'GRAND THEFT', 'ARSON']
OAK_KINDS = {'burglary_home': ['BURG - RESIDENTIAL'], 'burglary_other': ['BURG - COMMERCIAL', 'BURG - OTHER'], 'vehicle_theft': ['STOLEN VEHICLE', 'STOLEN AND RECOVERED VEHICLE'], 'from_vehicle': ['BURG - AUTO'], 'arson': ['ARSON']}  # by crimetype; retail not separable (blank)
OAK_HOMICIDE_DESCRIPTIONS = ['MURDER', 'MURDER:FIRST DEGREE', 'MURDER:FIRST DEGREE:SHOOT FROM VEHICLE', 'MURDER:SECOND DEGREE']
OAK_RAPE_DESCRIPTIONS = ['ASSUALT: W/INTENT TO RAPE', 'ATTEMPT SODOMY IN CONCERT/FORCE', 'ATTEMPTED RAPE', 'ORAL COPULATION', 'ORAL COPULATION IN CONCERT BY THREAT OF RETALIATION', 'ORAL COPULATION IN CONCERT W/FORCE ETC', 'ORAL COPULATION IN CONCERT W/FORCE/ETC', 'ORAL COPULATION WHEN THE ACT IS ACCOMPLISHED AGAINST THE VICTIM’S WILL BY MEANS OF FORCE, VIOLENCE, DURESS, MENACE, OR FEAR OF IMMEDIATE AND UNLAWFUL BODILY INJURY ON THE VICTIM OR ANOTHER PERSON', 'ORAL COPULATION WITH PERSON UNDER 14/ETC OR BY FORCE/ETC', 'ORAL COPULATION:VICTIM BELIEVES PERSON IS SPOUSE', 'ORAL COPULATION:VICTIM INCAPABLE OF CONSENT', 'ORAL COPULATION:VICTIM INTOXICATED/ETC', 'ORAL COPULATION:VICTIM UNCONSCIOUS OF THE NATURE OF THE ACT', 'RAPE BY FORCE/FEAR/ETC', 'RAPE BY THREAT OF RETALIATION', 'RAPE OF DRUGGED VICTIM', 'RAPE OF SPOUSE BY THREAT OF RETALIATION', 'RAPE OF SPOUSE UNDER CONTROLLED SUB/ETC', 'RAPE SPOUSE BY FORCE/FEAR/ETC', 'RAPE/ETC IN CONCERT W/FORCE/VIOLENCE', 'RAPE:SPOUSE UNCONSCIOUS OF NATURE OF ACT', 'RAPE:VICTIM INCAPABLE OF GIVING CONSENT', 'RAPE:VICTIM UNCONSCIOUS OF THE NATURE OF THE ACT', 'SC ATTEMPT RAPE', 'SC PENETRATION W/FOREIGN OBJECT', 'SC RAPE', 'SEX PENETRATION W/FOREIGN OBJ:AUTHORITY THREAT ARREST/ETC', 'SEX PENETRATION WITH FOREIGN OBJECT:VICTIM DRUGGED/ETC', 'SEX PENETRATION:FORCE/ETC', 'SEX PENETRATION:FOREIGN OBJ:VICTIM UNAWARE OF NATURE OF ACT', 'SEXUAL PENETRATION W/FORCE/FEAR/ETC', 'SEXUAL PENETRATION W/FOREIGN OBJ:VICTIM BELIEVES IS SPOUSE', 'SEXUAL PENETRATION W/FOREIGN OBJ:VICTIM INCAPABLE ON CONS', 'SEXUAL PENETRATION W/FOREIGN OBJECT W/FORCE', 'SEXUAL PENETRATION W/FOREIGN OBJECT:VICTIM UNDER 14', 'SODOMY', 'SODOMY BY THREAT', 'SODOMY IN CONCERT WITH FORCE', 'SODOMY W/PERSON UNDER 14 YEARS OR W/FORCE', 'SODOMY:PERSON UNDER 14', 'SODOMY:USE FORCE/INJURY', 'SODOMY:VICTIM BELIEVES PERSON IS SPOUSE', 'SODOMY:VICTIM INCAPABLE OF GIVING CONSENT', 'SODOMY:VICTIM UNCONSCIOUS OF THE NATURE OF THE ACT', 'SODOMYW/O CONSENT:DRUGGED VICTIM & DEFENDANT IN MENTAL FAC']
OAK_ROBBERY_DESCRIPTIONS = ['ATT ROBBERY/ATM - FIREARM', 'ATT ROBBERY/ATM - KNIFE OR CUTTING INSTRUMENT', 'ATT ROBBERY/ATM - OTHER DANGEROUS WEAPON', 'ATT ROBBERY/ATM - STRONGARM (HANDS, FISTS, FEET, ETC)', 'ATT ROBBERY/INHABITED DWELLING - FIREARM', 'ATT ROBBERY/INHABITED DWELLING - KNIFE OR CUTTING INSTRUMENT', 'ATT ROBBERY/INHABITED DWELLING - OTHER DANGEROUS WEAPON', 'ATT ROBBERY/INHABITED DWELLING - STRONGARM (HANDS, FISTS, FEET, ETC)', 'ATTEMPTED ROBBERY-FIREARM', 'ATTEMPTED ROBBERY-KNIFE', 'ATTEMPTED ROBBERY-OTHER DANGEROUS WEAPON', 'ATTEMPTED ROBBERY-STRONG-ARM', 'BANK ROBBERY', 'CARJACKING - STRONGARM', 'CARJACKING WITH FIREARM', 'CARJACKING WITH KNIFE', 'CARJACKING WITH OTHER DANGEROUS WEAPON', 'FEAR AS AN ELEMENT IN ROBBERY', 'KIDNAPPING DURING COMMISSION OF CARJACKING', 'KIDNAPPING TO COMMIT ROBBERY', 'ROBBERY', 'ROBBERY - STRONG ARM (HANDS, FISTS, FEET, ETC.)', 'ROBBERY-FIREARM', 'ROBBERY-KNIFE OR CUTTING INSTRUMENT', 'ROBBERY-OTHER DANGEROUS WEAPON', 'ROBBERY/ATM - FIREARM', 'ROBBERY/ATM - KNIFE OR CUTTING INSTRUMENT', 'ROBBERY/ATM - OTHER DANGEROUS INSTRUMENT', 'ROBBERY/ATM - STRONGARM (HANDS, FISTS, FEET)', 'ROBBERY/INHABITED DWELLING - FIREARM', 'ROBBERY/INHABITED DWELLING - KNIFE OR CUTTING INSTRUMENT', 'ROBBERY/INHABITED DWELLING - OTHER DANGEROUS INSTRUMENT', 'ROBBERY/INHABITED DWELLING - STRONGARM (HANDS, FISTS, FEET)', 'SC CARJACKING - FIREARM', 'SC CARJACKING - KNIFE', 'SC CARJACKING - OTHER DANGEROUS WEAPON', 'SC CARJACKING - STRONGARM', 'SC ROBBERY - FIREARM', 'SC ROBBERY - HANDS, FISTS, FEET, ETC, - AGGRAVATED', 'SC ROBBERY - KNIFE OR CUTTING INSTRUMENT', 'SC ROBBERY - OTHER DANGEROUS WEAPON', 'KIDNAP TO COMMIT ROBBERY/RAPE/289)C/ETC']
OAK_AGG_ASSAULT_DESCRIPTIONS = ['ADW NOT F/ARM:PO/FIRE:GBI', 'ADW WITH FORCE: POSSIBLE GBI', 'ADW WITH FORCE:POSSIBLE GBI', 'ADW/ETC ON SCHOOL EMPLOYEE-OTHER DANGEROUS WEAPON', 'AGGRAVATED MAYHEM', 'ASLT W/FIREARM ON PERSON', 'ASSAULT PEACE OFFICER/FIREMAN WITH STUN GUN/TASER', 'ASSAULT PERSON WITH A SEMIAUTOMATIC FIREARM', 'ASSAULT PERSON WITH A SEMIAUTOMATIC FIREARM - PISTOL WHIP', 'ASSAULT TO COMMIT MAYHEM', 'ASSAULT W/SEMIAUTOMATIC FIREARM ON PEACE OFFICER/FIREFIGHTER', 'ASSAULT WITH CAUSTIC CHEMICAL/ETC', 'ASSAULT WITH FIREARM ON PERSON', 'ASSAULT WITH FIREARM ON PERSON - PISTOL WHIP', 'ASSAULT WITH STUN GUN OR LESS LETHAL WEAPON', 'ASSAULT WITH STUN GUN/TASER', 'ATTEMPTED MURDER-FIREARM', 'ATTEMPTED MURDER-KNIFE', 'ATTEMPTED MURDER-OTHER DANGEROUS WEAPON', 'ATTEMPTED MURDER-STRONG-ARM', 'ATTEMPTED MURDER:FIRST DEGREE', 'BAT W/SERIOUS BODILY INJ', 'BATTERY W/SERIOUS BODILY INJURY', 'BATTERY:SERIOUS BODILY INJ', 'CRUELTY TO ELDER/DEPENDANT ADULT:GBI/DEATH LIKELY', 'CRUELTY TO ELDER/DEPENDENT ADULT WITH LIKELY GBI OR DEATH', 'EXHIBIT DEADLY WEAPON:SERIOUS BODILY INJURY INTENT', 'FORCE/ADW-HANDS, FISTS, FEET: GBI', 'FORCE/ADW-HANDS, FISTS, FEET:GBI', 'FORCE/ADW-KNIFE:GBI', 'FORCE/ADW-OTHER DANGEROUS WEAPON:GBI', 'MAYHEM', 'SC ADW - FIREARM', 'SC ADW - KNIFE OR CUTTING INSTRUMENT', 'SC ADW - OTHER DANGEROUS WEAPON', 'SC ADW - STRONGARM', 'SHOOT AT INHABITED DWELLING/VEHICLE/ETC', 'SHOOT AT UNOCCUPIED DWELLING/VEHICLE/ETC', 'SHOOT:INHAB DWELL/VEH/ETC', 'TORTURE']
OAK_VIOLENT_DESCRIPTIONS = OAK_HOMICIDE_DESCRIPTIONS + OAK_RAPE_DESCRIPTIONS + OAK_ROBBERY_DESCRIPTIONS + OAK_AGG_ASSAULT_DESCRIPTIONS
OAK_OFFENCE = {"BURG - RESIDENTIAL": "burglary", "BURG - COMMERCIAL": "burglary", "BURG - OTHER": "burglary",
               "BURG - AUTO": "larceny", "STOLEN VEHICLE": "vehicle_theft", "STOLEN AND RECOVERED VEHICLE": "vehicle_theft",
               "PETTY THEFT": "larceny", "GRAND THEFT": "larceny", "ARSON": "arson"}
OAK_KIND = {t: k for k, types in OAK_KINDS.items() for t in types}
OAK_BASE, OAK_DATASET = "https://data.oaklandca.gov", "ppgh-7dqv"


def oak_violent(crimetype, description):
    """True for a charge the audit counts as violent (homicide, rape, robbery, aggravated assault)."""
    if crimetype in OAK_VIOLENT_TYPES:
        return not (crimetype == "HOMICIDE" and description in OAK_DEATH_ONLY)
    return description in _OAK_VIOLENT_DESC


_OAK_VIOLENT_DESC = set(OAK_VIOLENT_DESCRIPTIONS)


def _robots(client, host, path):
    done = client.__dict__.setdefault("robots_done", set())
    if host not in done:
        obey_robots(client, host, [path], ROBOTS_AGENT, PACE)
        done.add(host)


def oakland_cases(client, start, end, page=50000):
    """{casenumber: (violent?, crimetype of its property charge or None, lat, lon)} for cases dated in [start, end)."""
    _robots(client, "data.oaklandca.gov", f"/resource/{OAK_DATASET}.json")
    cases, offset = {}, 0
    while True:
        rows = client.get_json(f"{OAK_BASE}/resource/{OAK_DATASET}.json", {
            "$select": "casenumber,crimetype,description,location", "$order": ":id", "$limit": page, "$offset": offset,
            "$where": f"datetime >= '{start}' and datetime < '{end}'"})
        if not isinstance(rows, list):
            raise FetchError(f"{OAK_DATASET}: unexpected response {str(rows)[:200]}")
        for r in rows:
            case = r.get("casenumber")
            if not case:
                continue
            ct, desc = (r.get("crimetype") or "").strip(), (r.get("description") or "").strip()
            pt = (r.get("location") or {}).get("coordinates") or [None, None]
            v, prop, lat, lon = cases.get(case, (False, None, None, None))
            v = v or oak_violent(ct, desc)
            prop = prop or (ct if ct in OAK_OFFENCE else None)
            if lat is None and pt[1] is not None:
                lat, lon = float(pt[1]), float(pt[0])
            cases[case] = (v, prop, lat, lon)
        if len(rows) < page:
            return cases
        offset += page


def oakland_cells(client, spec, start, end, cell):
    """Grid rows ({la, lo, o, k, n}) of Oakland's property incidents: one per case, none with a violent charge."""
    counts = {}
    for violent, ct, lat, lon in oakland_cases(client, start, end).values():
        if violent or ct is None or lat is None or not lat:
            continue
        key = (round(lat * cell) / cell, round(lon * cell) / cell, OAK_OFFENCE[ct], OAK_KIND.get(ct, "theft_other"))
        counts[key] = counts.get(key, 0) + 1
    return [{"la": la, "lo": lo, "o": o, "k": k, "n": n} for (la, lo, o, k), n in counts.items()]


# ---- Berkeley: cases with locations, one row per statute (the audit's bk_classify.py) ----
BK_LAYER = "https://services7.arcgis.com/vIHhVXjE1ToSg0Fz/arcgis/rest/services/cases_latlon/FeatureServer/0"
BK_FIELDS = "Case_Number,Occurred_Datetime,Incident_Type,Statute,Statute_Description,lat,lon"   # never Full_Address
BK_VIOLENT_TYPES = {"Homicide", "Robbery", "Assault/Battery Felony"}
BK_OFFENCE = {"Burglary Residential": "burglary", "Burglary Commercial": "burglary", "Vehicle Stolen": "vehicle_theft",
              "Burglary Auto": "larceny", "Theft Misdemeanor (Under $950)": "larceny", "Theft Felony (over $950)": "larceny",
              "Theft from Auto": "larceny", "Theft from Person": "larceny", "Arson": "arson"}
BK_KIND = {"Burglary Residential": "burglary_home", "Burglary Commercial": "burglary_other", "Vehicle Stolen": "vehicle_theft",
           "Burglary Auto": "from_vehicle", "Theft from Auto": "from_vehicle", "Arson": "arson"}
BK_VIOLENT_STATUTE = [
    re.compile(r"^PC ?187\b|^PC ?192 ?\(A\)"),
    re.compile(r"^PC ?(261 ?\(A\)|262|264\.1|286 ?\((A|C)\)|287 ?\((A|C)\)|287$|288A|289 ?\(A\)|220 ?\(A\))"),
    re.compile(r"^PC ?(211|212\.5|213|215)\b"),
]
BK_AGG = re.compile(r"^PC ?(245|246(?!\.3)|243 ?\(D\)|203|205|206|664 ?/ ?187|220-MAYHEM|368 ?\(B\)(?!.*- ?M))|AGG|HOSPITAL REQUIRED")
BK_SIMPLE = re.compile(r"SIMPLE|SIMP\b|SIMP\.|NO HOSPITAL|- ?M\b")
BK_ALWAYS_AGG = re.compile(r"^PC ?(245 ?\(A\)\((2|4)\)|246(?!\.3)|243 ?\(D\))")
NO_LOCATION = -361          # the department's mark for a withheld location


def bk_violent_statute(statute, description):
    s = (statute or "").upper().strip()
    if any(p.search(s) for p in BK_VIOLENT_STATUTE):
        return True
    full = s + " | " + (description or "").upper()
    return bool(BK_AGG.search(full)) and (not BK_SIMPLE.search(full) or bool(BK_ALWAYS_AGG.search(s)))


def _epoch(day):
    """Midnight Pacific time of an ISO day, in the layer's epoch milliseconds (dates are stored as UTC instants)."""
    d = dt.date.fromisoformat(day[:10])
    # Pacific is UTC-8 in winter, UTC-7 in summer (second Sunday of March to first Sunday of November)
    march = dt.date(d.year, 3, 8 + (6 - dt.date(d.year, 3, 8).weekday()) % 7)
    nov = dt.date(d.year, 11, 1 + (6 - dt.date(d.year, 11, 1).weekday()) % 7)
    offset = 7 if march <= d < nov else 8
    return int(dt.datetime(d.year, d.month, d.day, offset, tzinfo=dt.timezone.utc).timestamp() * 1000)


def berkeley_cases(client, start, end, page=1000):
    from ..http import arcgis_json
    _robots(client, "services7.arcgis.com", "/vIHhVXjE1ToSg0Fz/arcgis/rest/services/")
    cases, offset = {}, 0
    where = f"Occurred_Datetime >= TIMESTAMP '{_ts(start)}' AND Occurred_Datetime < TIMESTAMP '{_ts(end)}'"
    while True:
        data = arcgis_json(client, f"{BK_LAYER}/query", {
            "where": where,
            "outFields": BK_FIELDS, "returnGeometry": "false", "orderByFields": "ObjectId", "resultOffset": offset,
            "resultRecordCount": page, "f": "json"})
        feats = data.get("features") or []
        for f in feats:
            a = f.get("attributes") or {}
            case = a.get("Case_Number")
            if not case:
                continue
            v, typ, lat, lon = cases.get(case, (False, None, None, None))
            v = v or a.get("Incident_Type") in BK_VIOLENT_TYPES or bk_violent_statute(a.get("Statute"), a.get("Statute_Description"))
            typ = typ or a.get("Incident_Type")
            la, lo = a.get("lat"), a.get("lon")
            if lat is None and la not in (None, NO_LOCATION) and lo not in (None, NO_LOCATION):
                lat, lon = float(la), float(lo)
            cases[case] = (v, typ, lat, lon)
        offset += len(feats)
        if not feats or not data.get("exceededTransferLimit"):
            return cases


def _ts(day):
    """The UTC instant of midnight Pacific on an ISO day, as an ArcGIS SQL timestamp."""
    return dt.datetime.fromtimestamp(_epoch(day) / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def berkeley_cells(client, spec, start, end, cell):
    counts = {}
    for violent, typ, lat, lon in berkeley_cases(client, start, end).values():
        if violent or typ not in BK_OFFENCE or lat is None:
            continue
        key = (round(lat * cell) / cell, round(lon * cell) / cell, BK_OFFENCE[typ], BK_KIND.get(typ, "theft_other"))
        counts[key] = counts.get(key, 0) + 1
    return [{"la": la, "lo": lo, "o": o, "k": k, "n": n} for (la, lo, o, k), n in counts.items()]


def oakland_latest(client):
    rows = client.get_json(f"{OAK_BASE}/resource/{OAK_DATASET}.json", {"$select": "max(datetime) as d"})
    return str(rows[0]["d"])


def berkeley_latest(client):
    from ..http import arcgis_json
    data = arcgis_json(client, f"{BK_LAYER}/query", {"where": "1=1", "outStatistics":
                       '[{"statisticType":"max","onStatisticField":"Occurred_Datetime","outStatisticFieldName":"d"}]', "f": "json"})
    ms = data["features"][0]["attributes"]["d"]
    return (dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc) - dt.timedelta(hours=8)).date().isoformat()
