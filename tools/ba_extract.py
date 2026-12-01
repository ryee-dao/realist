#!/usr/bin/env python3
"""Buyer-attention study, step 1: stream the national hotness history and keep the three cities' ZIPs.

  python3 -I tools/ba_extract.py <hotness_zip_history.csv> <zhvi_zip_3cities.csv.gz> <out_dir>

Writes <out_dir>/hot_3cities.csv (rows for ZIPs in Zillow's city ZIP sets) and <out_dir>/national_month.json
(per month: row count, max hotness_rank, quality_flag counts) so we can tell whether ranks are national.
Reads the input as data only (csv module); nothing in it is executed.
"""
import csv
import gzip
import json
import os
import sys
from collections import Counter, defaultdict

ZCITY = {("PA", "Philadelphia"): "philadelphia", ("IL", "Chicago"): "chicago", ("NY", "New York"): "nyc"}
KEEP = ("month_date_yyyymm", "postal_code", "hotness_rank", "hotness_rank_yy", "hotness_score", "supply_score",
        "demand_score", "median_days_on_market", "median_days_on_market_yy", "page_view_count_per_property_mm",
        "page_view_count_per_property_yy", "page_view_count_per_property_vs_us", "median_listing_price",
        "median_listing_price_yy", "quality_flag")


def city_zips(path):
    out = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        cs, cc, cn = head.index("State"), head.index("City"), head.index("RegionName")
        for row in r:
            c = ZCITY.get((row[cs], row[cc]))
            if c:
                out[row[cn].zfill(5)] = c
    return out


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def main(hot, zhvi, outdir):
    zc = city_zips(zhvi)
    os.makedirs(outdir, exist_ok=True)
    nat = defaultdict(lambda: {"rows": 0, "max_rank": 0, "flags": Counter(), "zips": set()})
    kept = 0
    with open(hot, encoding="utf-8", newline="") as f, \
            open(os.path.join(outdir, "hot_3cities.csv"), "w", encoding="utf-8", newline="") as g:
        r = csv.DictReader(f)
        missing = [k for k in KEEP if k not in r.fieldnames]
        if missing:
            raise SystemExit(f"missing columns {missing}")
        w = csv.writer(g)
        w.writerow(("city",) + KEEP)
        for row in r:
            m = (row.get("month_date_yyyymm") or "").strip()
            if not (len(m) == 6 and m.isdigit()):
                continue
            z = (row.get("postal_code") or "").strip().zfill(5)
            n = nat[m]
            n["rows"] += 1
            n["zips"].add(z)
            rk = num(row.get("hotness_rank"))
            if rk is not None and rk > n["max_rank"]:
                n["max_rank"] = rk
            n["flags"][row.get("quality_flag", "")] += 1
            c = zc.get(z)
            if c:
                w.writerow((c,) + tuple(z if k == "postal_code" else (row.get(k) or "") for k in KEEP))
                kept += 1
    out = {m: {"rows": d["rows"], "distinct_zips": len(d["zips"]), "max_rank": d["max_rank"], "flags": dict(d["flags"])}
           for m, d in sorted(nat.items())}
    with open(os.path.join(outdir, "national_month.json"), "w", encoding="utf-8") as f:
        json.dump({"city_zip_counts": dict(Counter(zc.values())), "months": out}, f, indent=1)
    print(f"kept {kept} rows; months {len(out)} ({min(out)}..{max(out)}); city ZIPs {dict(Counter(zc.values()))}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
