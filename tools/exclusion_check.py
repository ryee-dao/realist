#!/usr/bin/env python3
"""Independent check of the "leave out sales just before a likely renovation" rule in engine/model.py.

    python3 tools/exclusion_check.py                 # Philadelphia, store/, everything (~1 h)
    python3 tools/exclusion_check.py --quick         # main split, a few variants only

Audit only: reads the store; writes only to --out (default /home/node/.devstate/realist-training/analysis/exclusion):
exclusion_check.json (every number) and exclusion_check.txt (readable). Nothing in the repository is changed.

It rebuilds the backtest's "features + neighborhood" and "+ nearby sales" fits with its own loop (same engine
functions: Design, fit, residuals, nearby_feature, predict, forecast_level), so any rule for leaving training sales
out can be swapped in:
  none      every sale (the old model)
  jump      the engine's rule: the parcel resold within D days for >= J x the market-adjusted price
  mirror    the opposite: resold within D days for <= 1/J x (drops a HIGH earlier price; a placebo for the
            mechanical effect of dropping a low one)
  both      jump or mirror (symmetric: removes big moves either way, so the pure-noise part roughly cancels)
  any       the parcel resold within D days at any price (does not look at price at all)
  notlast   keep only each parcel's last sale before the cut-off (does not look at price)
  jumpL     the engine's rule applied only to homes rated L (e.g. Average) - a placebo
"""
import argparse
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import model as M  # noqa: E402

OUT = "/home/node/.devstate/realist-training/analysis/exclusion"
INTERIOR = "Interior condition"
LOG15 = math.log(1.5)


# ---- pure helpers (tested in tools/tests/test_exclusion_check.py) -------------------------------------------------

def pairs_of(records, adj, until=None):
    """Consecutive same-parcel sale pairs (i0, i1, days, change in market-adjusted log price), resales up to `until`."""
    by = defaultdict(list)
    for i, r in enumerate(records):
        if r.get("parcel") and (until is None or r["date"] <= until):
            by[r["parcel"]].append((r["ord"], adj[i], i))
    out = []
    for lst in by.values():
        lst.sort()
        for (d0, a0, i0), (d1, a1, i1) in zip(lst, lst[1:]):
            if d1 > d0:
                out.append((i0, i1, d1 - d0, a1 - a0))
    return out


def flags(records, adj, mode, until=None, jump=LOG15, days=3 * 365, level=None):
    """Indices of training sales a rule leaves out (see the module docstring for the modes)."""
    if mode == "none":
        return set()
    pr = pairs_of(records, adj, until)
    if mode == "notlast":
        return {i0 for i0, _, _, _ in pr}
    out = set()
    for i0, _, dd, ch in pr:
        if dd > days:
            continue
        if mode == "any" or (mode in ("jump", "jumpL") and ch >= jump) or (mode == "mirror" and ch <= -jump) \
                or (mode == "both" and abs(ch) >= jump):
            if mode == "jumpL" and records[i0]["f"].get(INTERIOR) != level:
                continue
            out.add(i0)
    return out


def assess_flags(records, history, ratio=1.5):
    """Sales whose parcel's certified value later grew >= `ratio` x the median growth of sales from the same year
    (latest certified year vs the sale year's): a renovation signal that does not use any sale price."""
    from engine.characteristics import value_for_year  # noqa: F401  (format reference)
    grow = {}
    for i, r in enumerate(records):
        hv = {}
        for part in (history.get(r.get("parcel") or "") or {}).get("mv", "").split(";"):
            y, _, v = part.partition(":")
            try:
                hv[int(y)] = float(v)
            except ValueError:
                pass
        y = int(r["date"][:4])
        if hv and y < max(hv) and hv.get(y, 0) >= 10000:
            grow[i] = hv[max(hv)] / hv[y]
    cohort = defaultdict(list)
    for i, g in grow.items():
        cohort[records[i]["date"][:4]].append(g)
    med = {y: M.median(v) for y, v in cohort.items()}
    return {i for i, g in grow.items() if g / med[records[i]["date"][:4]] >= ratio}


def mdape(errs):
    return M.score(errs)["mdape"] if errs else None


def bias(errs):
    """Median estimate vs price, % (+ = estimate too high)."""
    return M.score(errs)["bias"] if errs else None


def area_spread(design, beta):
    """The page's neighbourhood spread: upper vs lower quartile area level, sales-weighted, areas with >= MIN_AREA."""
    raw = {a: (beta[c] if c is not None else 0.0) for a in design.area_n for c in [design.area_column(a)]}
    total = sum(design.area_n.values())
    mean = sum(raw[a] * n for a, n in design.area_n.items()) / total
    w = [(raw[a] - mean, n) for a, n in design.area_n.items() if n >= M.MIN_AREA]
    return M.pct(M.weighted_quantile(w, 0.75) - M.weighted_quantile(w, 0.25))


SHOWN = [(INTERIOR, "New construction"), (INTERIOR, "Rehabbed"), (INTERIOR, "Above average"),
         (INTERIOR, "Below average"), (INTERIOR, "Vacant or damaged"), ("Exterior condition", "Rehabbed"),
         ("Exterior condition", "Below average"), ("Stories", "3+"), ("Age at sale", "Under 5 yrs")]


def shown(fitted):
    d, b = fitted["design"], fitted["beta"]
    out = {f"{g}: {lv}": (M.pct(b[d.levels[g][lv]]) if lv in d.levels.get(g, {}) else None) for g, lv in SHOWN}
    out["Neighborhood spread"] = area_spread(d, b)
    return out


# ---- data -------------------------------------------------------------------------------------------------------

HISTORY = {}


def load(store_dir, log):
    from engine import analytics
    from engine.characteristics import CITIES, lookup_name
    from engine.store import Store
    cfg = CITIES["philadelphia"]
    store = Store(str(store_dir))
    rows = analytics.load(store, "philadelphia")
    lookup = store.read_lookup(lookup_name("philadelphia"))
    history = store.read_lookup(cfg["history"]) if cfg.get("history") else None
    records, _ = M.records_from(rows, lookup, cfg, history or None)
    records.sort(key=lambda r: r["date"])
    HISTORY.update(history or {})
    log(f"{len(records):,} modelled sales")
    return cfg, records


# ---- one backtest -----------------------------------------------------------------------------------------------

class Split:
    """Training sales through `train_end`, test sales after it up to `test_to`; the all-sales first fit is cached."""

    def __init__(self, records, comps, spec, train_end, test_to, log):
        self.spec, self.log = spec, log
        self.train_end = train_end
        n_tr = sum(1 for r in records if r["date"] <= train_end)
        n_te = sum(1 for r in records if r["date"] <= test_to)
        self.recs, self.comps, self.n_tr = records[:n_te], comps[:n_te], n_tr
        self.train, self.test = self.recs[:n_tr], self.recs[n_tr:]
        t = time.time()
        self.first = M.fit(M.Design(spec, self.train), self.train, robust=False)
        te = M.time_effects(self.first)
        self.adj = [r["y"] - te.get(r["period"], 0.0) for r in self.train]
        ppsf = M.ppsf_baseline(self.train, self.test, f"{self.first['design'].periods[-1][:4]}-01-01")
        self.idx = [i for i, r in enumerate(self.test) if ppsf[i] is not None and r["value"] and r["prior"]]
        log(f"  split {train_end}: {n_tr:,} train, {len(self.test):,} test, {len(self.idx):,} scored "
            f"({time.time() - t:.0f}s first fit)")

    def run(self, mode, **kw):
        t = time.time()
        fl = flags(self.train, self.adj, mode, until=self.train_end, **kw)
        kept = [i for i in range(self.n_tr) if i not in fl]
        base = self.first if not fl else M.fit(M.Design(self.spec, [self.train[i] for i in kept]),
                                               [self.train[i] for i in kept], robust=False)
        near = M.nearby_feature(self.comps, M.residuals(base, self.recs))
        rec_nb = M.with_features(self.recs, **{M.NEARBY["name"]: near})
        spec_nb = self.spec + [M.NEARBY]
        nb_fit = [rec_nb[i] for i in kept]
        nb = M.fit(M.Design(spec_nb, nb_fit), nb_fit, robust=False)
        p_model = M.predict(base, self.test, period_effect=M.forecast_level(base))
        p_near = M.predict(nb, rec_nb[self.n_tr:], period_effect=M.forecast_level(nb))
        out = {"flagged": len(fl), "share": round(len(fl) / self.n_tr * 100, 1),
               "err_model": [p_model[i] - self.test[i]["y"] for i in self.idx],
               "err_near": [p_near[i] - self.test[i]["y"] for i in self.idx],
               "est_near": [p_near[i] for i in self.idx],
               "flag_set": fl, "effects": shown(nb), "effects_base": shown(base)}
        out["mdape_near"], out["mdape_model"] = mdape(out["err_near"]), mdape(out["err_model"])
        self.log(f"    {mode} {kw}: left out {len(fl):,}; nearby {out['mdape_near']}%, model {out['mdape_model']}%, "
                 f"Rehabbed {out['effects']['Interior condition: Rehabbed']}% ({time.time() - t:.0f}s)")
        return out


def full_effects(records, comps, spec, mode, log, history=None, since=None, **kw):
    """The published fit (every sale, resales up to today) under a rule: features + nearby sales. `since` fits only
    sales from that date (the rating is closest in time to recent sales)."""
    t = time.time()
    if since:
        n0 = sum(1 for r in records if r["date"] < since)
        records = records[n0:]
        comps = [[j - n0 for j in c if j >= n0] for c in comps[n0:]]
    first = M.fit(M.Design(spec, records), records, robust=False)
    te = M.time_effects(first)
    adj = [r["y"] - te.get(r["period"], 0.0) for r in records]
    fl = assess_flags(records, history) if mode == "assess" else flags(records, adj, mode, **kw)
    kept = [i for i in range(len(records)) if i not in fl]
    base = first if not fl else M.fit(M.Design(spec, [records[i] for i in kept]), [records[i] for i in kept],
                                      robust=False)
    near = M.nearby_feature(comps, M.residuals(base, records))
    rec_nb = M.with_features(records, **{M.NEARBY["name"]: near})
    nb_fit = [rec_nb[i] for i in kept]
    nb = M.fit(M.Design(spec + [M.NEARBY], nb_fit), nb_fit, robust=False)
    eff = shown(nb)
    log(f"  full {mode} {since or ''} {kw}: left out {len(fl):,}; Rehabbed {eff['Interior condition: Rehabbed']}%, "
        f"New {eff['Interior condition: New construction']}%, spread {eff['Neighborhood spread']}% ({time.time() - t:.0f}s)")
    return {"flagged": len(fl), "effects": eff}, fl, adj


# ---- breakdowns -------------------------------------------------------------------------------------------------

def grouped(split, a, b, key_of):
    """mdape/bias of variant a vs b on the same test homes, grouped by key_of(test index j into split.idx)."""
    g = defaultdict(list)
    for j in range(len(split.idx)):
        g[key_of(j)].append(j)
    out = {}
    for k, js in sorted(g.items(), key=lambda kv: str(kv[0])):
        ea = [a["err_near"][j] for j in js]
        eb = [b["err_near"][j] for j in js]
        out[str(k)] = {"n": len(js), "before": mdape(ea), "after": mdape(eb), "biasBefore": bias(ea),
                       "biasAfter": bias(eb)}
    return out


def contribution(split, a, b, key_of):
    """Share of the improvement in median-absolute error by group: change in each group's count of test homes within
    the overall 'after' median error threshold is not additive, so use mean absolute log error instead."""
    g = defaultdict(lambda: [0.0, 0])
    for j in range(len(split.idx)):
        k = key_of(j)
        g[k][0] += abs(a["err_near"][j]) - abs(b["err_near"][j])
        g[k][1] += 1
    total = sum(v[0] for v in g.values()) or 1e-9
    return {str(k): {"n": v[1], "gainShare": round(v[0] / total * 100, 1)} for k, v in g.items()}


def run(args, log=print):
    t0 = time.time()
    cfg, records = load(args.store, log)
    spec = cfg["spec"]
    t = time.time()
    comps = M.nearby_sales(records)
    log(f"nearby sales {time.time() - t:.0f}s")
    rep = {"records": len(records)}

    # ---- main split: the page's backtest
    main = Split(records, comps, spec, M.TRAIN_END, "9999", log)
    rep["main"] = {"train": main.n_tr, "test": len(main.test), "scored": len(main.idx)}
    v = {}
    v["none"] = main.run("none")
    v["jump"] = main.run("jump")
    rep["main"]["reproduce"] = {"before": v["none"]["mdape_near"], "after": v["jump"]["mdape_near"],
                                "modelBefore": v["none"]["mdape_model"], "modelAfter": v["jump"]["mdape_model"],
                                "leftOut": v["jump"]["flagged"]}
    # leakage: the engine's own flagger, given the training sales and the training cut-off, must flag exactly what
    # this loop flags; and given ALL sales with until=cut-off it must flag the same training sales (no later resale used)
    te = M.time_effects(main.first)
    eng = M.resale_flags(main.train, te, until=main.train_end, jump=LOG15)
    eng_all = {i for i in M.resale_flags(records, te, until=main.train_end, jump=LOG15) if i < main.n_tr}
    eng_today = {i for i in M.resale_flags(records, te, jump=LOG15) if i < main.n_tr}
    rep["main"]["leak"] = {"engineEqualsMine": eng == v["jump"]["flag_set"], "untilBlocksLaterResales": eng_all == eng,
                           "wouldFlagWithLaterResales": len(eng_today), "flaggedAtCutoff": len(eng),
                           "testSetSize": len(main.idx)}

    extra = [("any", {}), ("notlast", {}), ("mirror", {}), ("both", {}), ("jumpL", {"level": "Average"}),
             ("jumpL", {"level": "Rehabbed"}), ("jumpL", {"level": "New construction"})]
    grid = [(j, d) for j in (1.25, 1.5, 2.0) for d in (2, 3, 5)]
    if args.quick:
        extra, grid = [("any", {}), ("mirror", {}), ("both", {})], [(1.25, 3), (2.0, 3), (1.5, 5)]
    for mode, kw in extra:
        v[mode + (kw.get("level", "") and ":" + kw["level"])] = main.run(mode, **kw)
    for j, d in grid:
        if (j, d) != (1.5, 3):
            v[f"jump {j}x {d}y"] = main.run("jump", jump=math.log(j), days=d * 365)
    v["jump 1.5x 3y"] = v["jump"]
    rep["main"]["variants"] = {k: {"leftOut": x["flagged"], "share": x["share"], "nearby": x["mdape_near"],
                                   "model": x["mdape_model"], "effects": x["effects"],
                                   "effectsNoNearby": x["effects_base"]} for k, x in v.items()}

    # ---- decomposition of the gain (none -> jump), same test homes
    a, b = v["none"], v["jump"]
    test = [main.test[i] for i in main.idx]
    later_flag, adj_all = None, None
    full = {}
    full["none"], _, adj_all = full_effects(records, comps, spec, "none", log)
    full["jump"], later_flag, _ = full_effects(records, comps, spec, "jump", log)
    if not args.quick:
        for mode, kw in [("any", {}), ("notlast", {}), ("both", {}), ("mirror", {}), ("jumpL", {"level": "Average"}),
                         ("assess", {}), ("jump", {"jump": math.log(1.25)}), ("jump", {"jump": math.log(2.0)}),
                         ("jump", {"days": 5 * 365})]:
            name = mode + (kw.get("level", "") and ":" + kw["level"]) + "".join(f" {k}={v:.3g}" for k, v in kw.items()
                                                                                if k != "level")
            full[name] = full_effects(records, comps, spec, mode, log, history=HISTORY, **kw)[0]
        for since in ("2023-01-01", "2024-07-01"):
            for mode in ("none", "jump"):
                full[f"{mode} since {since}"] = full_effects(records, comps, spec, mode, log, since=since)[0]
        # assessment flag rate by rating, and overlap with the resale flag
        af = assess_flags(records, HISTORY)
        rep["assessFlag"] = {"n": len(af), "overlapWithResaleRule": len(af & later_flag)}
    rep["full"] = full
    n_tr = main.n_tr
    pre_reno = {i - n_tr for i in later_flag if i >= n_tr}     # test sales later resold for >= 1.5x (seen today)
    area_flag = Counter(main.train[i]["area"] for i in b["flag_set"])
    area_n = Counter(r["area"] for r in main.train)
    share = {k: area_flag[k] / n for k, n in area_n.items()}
    cuts = sorted(share[r["area"]] for r in test if r["area"] in share)
    t1, t2 = cuts[len(cuts) // 3], cuts[2 * len(cuts) // 3]
    flip_band = lambda r: ("high-flip areas" if share.get(r["area"], 0) >= t2 else
                           "middle areas" if share.get(r["area"], 0) >= t1 else "low-flip areas")
    rehab = lambda r: (r["f"].get(INTERIOR) if r["f"].get(INTERIOR) in ("Rehabbed", "New construction")
                       else "all other ratings")
    unren = lambda r: r["f"].get(INTERIOR) in ("Average", "Below average", "Vacant or damaged", "Sealed or compromised")
    keys = {
        "interior": lambda j: test[j]["f"].get(INTERIOR) or "Not recorded",
        "rehabOrNot": lambda j: rehab(test[j]),
        "estimateBandBefore": lambda j: M.band_of(math.exp(a["est_near"][j])),
        "flipArea": lambda j: flip_band(test[j]),
        "flipAreaUnrenovated": lambda j: flip_band(test[j]) + (" / average or worse" if unren(test[j]) else " / other"),
        "laterResoldFor1.5x": lambda j: "yes" if main.idx[j] in pre_reno else "no",
        "quarter": lambda j: test[j]["period"],
        "type": lambda j: test[j]["type"],
    }
    rep["main"]["breakdown"] = {k: grouped(main, a, b, f) for k, f in keys.items()}
    rep["main"]["gainShare"] = {k: contribution(main, a, b, keys[k]) for k in ("rehabOrNot", "flipArea")}
    rep["main"]["flipCuts"] = [round(t1 * 100, 1), round(t2 * 100, 1)]
    # how much of the gain comes from Rehabbed/New test homes: score all others alone
    other = [j for j in range(len(test)) if rehab(test[j]) == "all other ratings"]
    rep["main"]["withoutRehabTestHomes"] = {"n": len(other), "before": mdape([a["err_near"][j] for j in other]),
                                            "after": mdape([b["err_near"][j] for j in other])}
    # hybrid: old model for every test home except Rehabbed/New, new model for those
    hyb = [b["err_near"][j] if rehab(test[j]) != "all other ratings" else a["err_near"][j] for j in range(len(test))]
    rep["main"]["hybridOnlyRehabChanged"] = mdape(hyb)

    # ---- who is flagged, repeat sales by rating (all sales, resales up to today)
    by_lv = defaultdict(Counter)
    for i, r in enumerate(records):
        lv = r["f"].get(INTERIOR) or "Not recorded"
        by_lv[lv]["n"] += 1
        by_lv[lv]["flagged"] += i in later_flag
    rep["flaggedByInterior"] = {k: {"n": c["n"], "flaggedPct": round(c["flagged"] / c["n"] * 100, 1)}
                                for k, c in sorted(by_lv.items(), key=lambda kv: -kv[1]["n"])}
    by_year = defaultdict(Counter)
    for i, r in enumerate(records):
        by_year[r["date"][:4]]["n"] += 1
        by_year[r["date"][:4]]["f"] += i in later_flag
    rep["flaggedByYear"] = {y: round(c["f"] / c["n"] * 100, 1) for y, c in sorted(by_year.items())}
    rs = defaultdict(list)
    for i0, i1, dd, ch in pairs_of(records, adj_all):
        if dd <= 3 * 365:
            rs[records[i0]["f"].get(INTERIOR) or "Not recorded"].append(ch)
    rep["repeatSales3y"] = {k: {"pairs": len(x), "medianChangePct": M.pct(M.median(x)),
                                "upHalfPct": round(sum(1 for c in x if c >= LOG15) / len(x) * 100, 1),
                                "downThirdPct": round(sum(1 for c in x if c <= -LOG15) / len(x) * 100, 1)}
                            for k, x in sorted(rs.items(), key=lambda kv: -len(kv[1])) if len(x) >= 30}
    # interior x exterior overlap
    ie = Counter((r["f"].get(INTERIOR), r["f"].get("Exterior condition")) for r in records)
    ri = sum(n for (i, _), n in ie.items() if i == "Rehabbed")
    rep["rehabbedInteriorByExterior"] = {str(e): round(n / ri * 100, 1) for (i, e), n in ie.most_common() if i == "Rehabbed"}
    re_ = sum(n for (_, e), n in ie.items() if e == "Rehabbed")
    rep["rehabbedExteriorByInterior"] = {str(i): round(n / re_ * 100, 1) for (i, e), n in ie.most_common() if e == "Rehabbed"}

    # ---- a split the rule never saw: fit through 2023, test 2024
    if not args.quick:
        alt = Split(records, comps, spec, "2023-12-31", "2024-12-31", log)
        av = {"none": alt.run("none")}
        for j, d in grid:
            av[f"jump {j}x {d}y"] = alt.run("jump", jump=math.log(j), days=d * 365)
        av["any"] = alt.run("any")
        av["notlast"] = alt.run("notlast")
        av["both"] = alt.run("both")
        rep["alt2024"] = {"train": alt.n_tr, "scored": len(alt.idx),
                          "variants": {k: {"leftOut": x["flagged"], "nearby": x["mdape_near"], "model": x["mdape_model"],
                                           "rehabbed": x["effects"]["Interior condition: Rehabbed"]}
                                       for k, x in av.items()}}
    rep["seconds"] = round(time.time() - t0)
    return rep


def text_report(rep):
    L = []
    m = rep["main"]
    L.append(f"Main split: {m['train']:,} train, {m['scored']:,} scored test sales")
    L.append(f"Reproduce: nearby {m['reproduce']['before']}% -> {m['reproduce']['after']}%, left out "
             f"{m['reproduce']['leftOut']:,}; leak check {m['leak']}")
    L.append("\nVariants (main split): left out, nearby mdape, model mdape, effects")
    for k, x in m["variants"].items():
        e = x["effects"]
        L.append(f"  {k:<22} {x['leftOut']:>6} {x['nearby']:>5} {x['model']:>5}  "
                 + ", ".join(f"{n.split(': ')[-1]} {e[n]}" for n in e))
    L.append("\nFull (published-style) fits")
    for k, x in rep["full"].items():
        L.append(f"  {k:<16} {x['flagged']:>6}  " + ", ".join(f"{n} {v}" for n, v in x["effects"].items()))
    for k, g in m["breakdown"].items():
        L.append(f"\nBy {k}: n, mdape before->after, bias before->after")
        for lab, s in g.items():
            L.append(f"  {lab:<44} {s['n']:>6} {s['before']}->{s['after']}  bias {s['biasBefore']}->{s['biasAfter']}")
    L.append(f"\nGain share {m['gainShare']}\nflip cuts {m['flipCuts']}")
    L.append(f"Without Rehabbed/New test homes {m['withoutRehabTestHomes']}; hybrid {m['hybridOnlyRehabChanged']}")
    L.append(f"\nFlagged by interior {rep['flaggedByInterior']}\nFlagged by year {rep['flaggedByYear']}")
    L.append(f"Repeat sales within 3y by rating {json.dumps(rep['repeatSales3y'], indent=1)}")
    L.append(f"Rehabbed interior by exterior {rep['rehabbedInteriorByExterior']}")
    L.append(f"Rehabbed exterior by interior {rep['rehabbedExteriorByInterior']}")
    if "alt2024" in rep:
        L.append(f"\nAlt split (fit through 2023, test 2024): {rep['alt2024']['scored']:,} scored")
        for k, x in rep["alt2024"]["variants"].items():
            L.append(f"  {k:<16} {x['leftOut']:>6} nearby {x['nearby']} model {x['model']} Rehabbed {x['rehabbed']}")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", default=str(ROOT / "store"))
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args(argv)
    rep = run(args, log=lambda s: print(s, flush=True))
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "exclusion_check.json"), "w") as f:
        json.dump(rep, f, indent=1, default=lambda o: sorted(o) if isinstance(o, set) else str(o))
    with open(os.path.join(args.out, "exclusion_check.txt"), "w") as f:
        f.write(text_report(rep))
    print(text_report(rep))


if __name__ == "__main__":
    main()
