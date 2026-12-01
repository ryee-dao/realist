#!/usr/bin/env python3
"""Fetch building-permit counts' raw rows (non-personal fields only) from the three cities' official portals.

    python3 tools/short_term_fetch.py --city philadelphia --out DIR

Audit tool for tools/short_term.py. Writes DIR/permits_<city>.csv.gz with columns
date, kind, cost, units, boro, block, area, lat, lon  and DIR/permits_<city>.meta.json (query, row count, newest date,
fetch time). Only these fields are requested: never owner, applicant, contractor or permittee names, addresses or
phone numbers. Standard library only. One request at a time, at least 1.5 s apart; any HTTP refusal (4xx) stops the
run and is reported with the URL pattern (no retry in another form). Timeouts and 5xx are retried at most twice.
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "housing-research-script/1.0 (python urllib; analysis)"
PAUSE = 1.5
PAGE = 20000
_last = [0.0]


class Refused(RuntimeError):
    pass


def get_json(url, params):
    full = url + "?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        wait = _last[0] + PAUSE - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            req = urllib.request.Request(full, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                body = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            _last[0] = time.monotonic()
            return json.loads(body)
        except urllib.error.HTTPError as e:
            _last[0] = time.monotonic()
            if 400 <= e.code < 500:
                raise Refused(f"{e.code} from {url} ({e.read()[:200]!r})") from e
            err = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            _last[0] = time.monotonic()
            err = repr(e)
        print(f"  transient error ({err}), retry {attempt + 1}/2", flush=True)
        time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"{url} failed three times")


def carto_rows(sql_base):
    offset = 0
    while True:
        sql = f"{sql_base} order by cartodb_id limit {PAGE} offset {offset}"
        rows = get_json("https://phl.carto.com/api/v2/sql", {"q": sql}).get("rows")
        if not isinstance(rows, list):
            raise RuntimeError("unexpected Carto response")
        yield from rows
        print(f"  {offset + len(rows):,} rows", flush=True)
        if len(rows) < PAGE:
            return
        offset += PAGE


def socrata_rows(base, dataset, select, where, order):
    offset = 0
    while True:
        q = f"select {select} where {where} order by {order} limit {PAGE} offset {offset}"
        rows = get_json(f"{base}/resource/{dataset}.json", {"$query": q})
        if not isinstance(rows, list):
            raise RuntimeError(f"unexpected Socrata response {str(rows)[:200]}")
        yield from rows
        print(f"  {dataset}: {offset + len(rows):,} rows", flush=True)
        if len(rows) < PAGE:
            return
        offset += PAGE


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def philadelphia():
    sql = ("select cartodb_id, permitissuedate d, permittype pt, typeofwork tw, commercialorresidential cr, numberofunits u, "
           "st_y(the_geom) lat, st_x(the_geom) lon from permits where permitissuedate >= '2020-01-01' "
           "and permittype in ('Residential Building','Building') and (typeofwork = 'Addition and/or Alteration' "
           "or typeofwork like 'New Construction%')")
    for r in carto_rows(sql):
        tw, pt = r["tw"] or "", r["pt"]
        if pt == "Residential Building" and tw == "Addition and/or Alteration":
            kind = "reno"
        elif tw.startswith("New Construction"):
            kind = "new"
        elif pt == "Building" and tw == "Addition and/or Alteration":
            kind = "comm_alt"
        else:
            continue
        yield {"date": (r["d"] or "")[:10], "kind": kind, "cost": "", "units": r["u"] if r["u"] is not None else "",
               "lat": r["lat"], "lon": r["lon"]}, sql


BORO = {"MANHATTAN": "1", "BRONX": "2", "BROOKLYN": "3", "QUEENS": "4", "STATEN ISLAND": "5"}


def nyc():
    base = "https://data.cityofnewyork.us"
    sel = ("first_permit_date, job_type, general_construction_work_type_ as gc, existing_dwelling_units as du, "
           "initial_cost, borough, block, latitude, longitude")
    where = ("first_permit_date >= '2022-01-01' and job_filing_number like '%-I1' and (job_type in ('New Building', "
             "'ALT-CO - New Building with Existing Elements to Remain', 'Alteration CO') or (job_type = 'Alteration' "
             "and general_construction_work_type_ = 'YES'))")
    for r in socrata_rows(base, "w9ak-ipjd", sel, where, "job_filing_number"):
        du = fnum(r.get("du"))
        jt = r.get("job_type")
        if jt == "Alteration":
            kind = "alt_res" if du and du > 0 else "alt_other"
        elif jt == "Alteration CO":
            kind = "altco_res" if du and du > 0 else "altco_other"
        else:
            kind = "new"
        yield {"date": (r.get("first_permit_date") or "")[:10], "kind": kind, "cost": r.get("initial_cost", ""),
               "units": r.get("du", ""), "boro": BORO.get((r.get("borough") or "").upper(), ""),
               "block": r.get("block", ""), "lat": r.get("latitude", ""), "lon": r.get("longitude", "")}, "w9ak-ipjd: " + where
    # old system (BIS) residual rows: text dates MM/DD/YYYY
    sel = "issuance_date, job_type, permit_type, residential, borough, block, gis_latitude, gis_longitude"
    for year in range(2022, dt.date.today().year + 1):
        where = (f"issuance_date like '%/{year}' and filing_status = 'INITIAL' and ((job_type in ('A1','A2') and permit_type = 'AL' "
                 f"and residential = 'YES') or (job_type = 'NB' and permit_type = 'NB'))")
        for r in socrata_rows(base, "ipu4-2q9a", sel, where, "issuance_date, block"):
            d = r.get("issuance_date") or ""
            if len(d) != 10:
                continue
            kind = "bis_new" if r.get("job_type") == "NB" else "bis_alt_res"
            yield {"date": f"{d[6:10]}-{d[0:2]}-{d[3:5]}", "kind": kind, "cost": "", "units": "",
                   "boro": BORO.get((r.get("borough") or "").upper(), ""), "block": r.get("block", ""),
                   "lat": r.get("gis_latitude", ""), "lon": r.get("gis_longitude", "")}, "ipu4-2q9a: " + where


def chicago():
    base = "https://data.cityofchicago.org"
    sel = "id, issue_date, permit_type, reported_cost, community_area, latitude, longitude"
    where = ("issue_date >= '2018-01-01' and permit_type in ('PERMIT - RENOVATION/ALTERATION', 'PERMIT - NEW CONSTRUCTION')")
    for r in socrata_rows(base, "ydr8-5enu", sel, where, "id"):
        kind = "reno" if "RENOVATION" in (r.get("permit_type") or "") else "new"
        yield {"date": (r.get("issue_date") or "")[:10], "kind": kind, "cost": r.get("reported_cost", ""), "units": "",
               "area": r.get("community_area", ""), "lat": r.get("latitude", ""), "lon": r.get("longitude", "")}, "ydr8-5enu: " + where


COLUMNS = ["date", "kind", "cost", "units", "boro", "block", "area", "lat", "lon"]
SOURCES = {"philadelphia": philadelphia, "nyc": nyc, "chicago": chicago}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True, choices=sorted(SOURCES))
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"permits_{a.city}.csv.gz")
    n, newest, queries = 0, "", []
    try:
        with gzip.open(path + ".tmp", "wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, COLUMNS, extrasaction="ignore", lineterminator="\n")
            w.writeheader()
            for row, query in SOURCES[a.city]():
                if query not in queries:
                    queries.append(query)
                if not row["date"]:
                    continue
                w.writerow({c: ("" if row.get(c) is None else row.get(c)) for c in COLUMNS})
                n += 1
                newest = max(newest, row["date"])
    except Refused as e:
        print(f"REFUSED: {e}", flush=True)
        with open(os.path.join(a.out, f"permits_{a.city}.refused.txt"), "w") as f:
            f.write(str(e) + "\n")
        return 2
    os.replace(path + ".tmp", path)
    meta = {"city": a.city, "rows": n, "newest": newest, "fetched": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "queries": queries, "user_agent": UA}
    with open(os.path.join(a.out, f"permits_{a.city}.meta.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print(json.dumps(meta), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
