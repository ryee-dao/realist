"""Per-area figures over time, written next to areas.json.

area-series.json  monthly sales and rolling medians per area, for the Market page's area picker
sold.json         what homes in each area sold for in recent complete months, for the Sold prices page

Both use only recorded sales up to the city's last complete month (analytics.last_complete_month),
except each area's latest individual sales, which are shown as recorded even while a month fills in.
Every change between two periods compares like with like (analytics.PriceBasis: Alameda County's changes across the
day recorded prices begin use tax-roll estimates at both ends).
"""
from collections import defaultdict

from . import stats
from .analytics import nice_step, pct_change, quantile, shift

SERIES_MONTHS = 60   # five years of monthly figures per area
ROLL = 3             # medians run over the 3 months to each month, so one thin month does not swing the line
FEW_POINT = 5        # a chart point with fewer sales behind it is published but flagged as few sales
THIN = 24            # a 12-month figure resting on fewer sales than this is flagged as few sales
KPI_YOY_MIN = 20     # a change in median with fewer sales than this on either side is flagged as few sales
YOY_FLOOR = 20       # below this on either side, no change is published at all (fewer is mostly luck)
SOLD_MONTHS = 6      # Sold prices looks at the latest 6 complete months...
SOLD_MIN = 10        # ...and needs this many sales in them for a typical price
SOLD_YOY_MIN = 20    # each side, for "vs a year earlier"
LATEST_N = 5         # individual sales listed under each area


def _q(sorted_values, q):
    v = quantile(sorted_values, q)
    return None if v is None else round(v)


def _by_month(group):
    out = defaultdict(list)
    for r in group:
        out[r["month"]].append(r)
    return out


def _window(by_month, end, months):
    return [r for k in range(months) for r in by_month.get(shift(end, -k), [])]


def _stats(rows, min_n):
    prices = sorted(r["price"] for r in rows)
    ppsf = sorted(r["ppsf"] for r in rows if r["ppsf"])
    ok = len(prices) >= min_n
    return {
        "n": len(prices),
        "median": _q(prices, 0.5) if ok else None,
        "p25": _q(prices, 0.25) if ok else None,
        "p75": _q(prices, 0.75) if ok else None,
        "ppsf": _q(ppsf, 0.5) if len(ppsf) >= min_n else None,
        "nPpsf": len(ppsf),
    }


def _pair(basis, now_rows, was_rows, wins, key):
    """The rows behind a change (analytics.PriceBasis.pair); without a basis, the shown ones."""
    return basis.pair([now_rows, was_rows], wins, key=key) if basis is not None else [now_rows, was_rows]


def _counts_ok(basis, wins):
    """A change in the number of sold homes is published only between windows on one side of the switch."""
    return basis is None or basis.counts_comparable(*wins)


def area_series(rows, areas, months, through, no_volume=False, counts_hidden=False, basis=None):
    """Monthly sales count and rolling 3-month median price and price per sq ft for every listed area,
    with the number of sales behind each point, plus 12-month headline figures. Levels are never withheld for being
    thin: each figure and point carries its sales count, and `few` flags those resting on few sales. A change on a
    year needs YOY_FLOOR sales on each side. `no_volume` (counts that are not market volume): no monthly count series
    and no change in the number of sales; `counts_hidden` (the 12 months lie in a provisional year): no 12-month counts."""
    months = [m for m in months if m <= through][-SERIES_MONTHS:]
    groups = defaultdict(list)
    for r in rows:
        if r["key"] and r["month"] <= through:
            groups[r["key"]].append(r)
    out = {}
    for a in areas:
        by_month = _by_month(groups.get(a["key"], []))
        count, med, med_n, ppsf, ppsf_n = [], [], [], [], []
        for m in months:
            s = _stats(_window(by_month, m, ROLL), 1)
            count.append(len(by_month.get(m, [])))
            med.append(s["median"])
            med_n.append(s["n"])
            ppsf.append(s["ppsf"])
            ppsf_n.append(s["nPpsf"])
        now_rows = _window(by_month, through, 12)
        now = _stats(now_rows, 1)
        wins = ((shift(through, -11), through), (shift(through, -23), shift(through, -12)))
        pair = _pair(basis, now_rows, _window(by_month, shift(through, -12), 12), wins, a["key"])
        counts_ok = pair is not None and _counts_ok(basis, wins)
        cnow, was = (_stats(pair[0], 1), _stats(pair[1], 1)) if pair else ({"n": 0, "nPpsf": 0}, {"n": 0, "nPpsf": 0})
        both = min(cnow["n"], was["n"])
        both_ppsf = min(cnow["nPpsf"], was["nPpsf"])
        prices12 = sorted(r["price"] for r in _window(by_month, through, 12))
        step = nice_step((quantile(prices12, 0.95) or 1) / 14)
        hist = [0] * 16
        for p in prices12:
            hist[min(15, p // step)] += 1
        out[a["key"]] = {
            "count": [] if no_volume else count, "median": med, "medianN": med_n, "ppsf": ppsf, "ppsfN": ppsf_n,
            "kpi": {
                "sales12": None if counts_hidden else now["n"],
                # the year before as counted for the change (estimates where it spans the switch: PriceBasis)
                "salesBefore": None if counts_hidden or not counts_ok else was["n"],
                "salesYoY": pct_change(cnow["n"], was["n"]) if counts_ok and was["n"] >= YOY_FLOOR and not no_volume else None,
                "median12": now["median"], "medianYoY": pct_change(cnow["median"], was["median"]) if both >= YOY_FLOOR else None,
                "medianYoYWhy": a.get("medianYoYWhy"),     # engine/price_why.py: few / mix / similar
                "ppsf12": now["ppsf"], "ppsfN12": now["nPpsf"],
                "ppsfYoY": pct_change(cnow["ppsf"], was["ppsf"]) if both_ppsf >= YOY_FLOOR else None,
                "p25": now["p25"], "p75": now["p75"],
                "few": {
                    "median": now["n"] < THIN, "medianYoY": both < KPI_YOY_MIN,
                    "ppsf": now["nPpsf"] < THIN, "ppsfYoY": both_ppsf < KPI_YOY_MIN,
                    "salesYoY": was["n"] < 10, "range": now["n"] < THIN,
                },
            },
            "hist": {"step": step, "counts": hist},
        }
    return {"months": months, "rollMonths": ROLL, "fewBelow": FEW_POINT, "areas": out}


def sold_summary(rows, areas, through, no_volume=False, counts_hidden=False, basis=None):
    """Per area: typical sold price, price per sq ft and middle half over the latest complete months,
    the change from the same months a year earlier, whether sales are speeding up or slowing, and the
    latest few recorded sales. `no_volume`: no sales change or pace; `counts_hidden`: no counts either."""
    start, prev_end = shift(through, -(SOLD_MONTHS - 1)), shift(through, -12)
    prev_start = shift(prev_end, -(SOLD_MONTHS - 1))
    groups = defaultdict(list)
    for r in rows:
        if r["key"]:
            groups[r["key"]].append(r)
    out = []
    for a in areas:
        group = groups.get(a["key"], [])
        now_rows = [r for r in group if start <= r["month"] <= through]
        now = _stats(now_rows, SOLD_MIN)
        wins = ((start, through), (prev_start, prev_end))
        pair = _pair(basis, now_rows, [r for r in group if prev_start <= r["month"] <= prev_end], wins, a["key"])
        counts_ok = pair is not None and _counts_ok(basis, wins)
        cnow, was = (_stats(pair[0], SOLD_MIN), _stats(pair[1], SOLD_MIN)) if pair else ({"n": 0, "median": None}, {"n": 0, "median": None})
        pace, _ = stats.count_trend(cnow["n"], was["n"]) if counts_ok else (None, None)
        latest = sorted(group, key=lambda r: r["date"], reverse=True)[:LATEST_N]
        out.append({
            "key": a["key"],
            "n": None if counts_hidden else now["n"], "nBefore": None if counts_hidden or not counts_ok else was["n"],
            "salesChange": pct_change(cnow["n"], was["n"]) if counts_ok and was["n"] >= 5 and not no_volume else None,
            "pace": pace if counts_ok and cnow["n"] + was["n"] >= 20 and not no_volume else None,   # 'up' / 'down' only when unlikely to be chance
            "median": now["median"], "p25": now["p25"], "p75": now["p75"], "ppsf": now["ppsf"],
            "medianYoY": pct_change(cnow["median"], was["median"]) if pair and min(cnow["n"], was["n"]) >= SOLD_YOY_MIN else None,
            "latestSale": latest[0]["date"] if latest else None,
            "latest": [{"date": r["date"], "price": r["price"], "type": r["type"], "address": r["address"], "sqft": r["sqft"]}
                       for r in latest],
        })
    return {"from": start, "through": through, "months": SOLD_MONTHS, "before": [prev_start, prev_end], "areas": out}
