"""Pure helpers of tools/own_index.py and tools/own_index_phl.py: ranks, pooled/partial correlation, name matching,
the within-cell hedonic solution, repeat-sales levels, periods."""
import math
import random
import sys
import unittest
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import own_index as oi  # noqa: E402
import own_index_phl as op  # noqa: E402


class Stats(unittest.TestCase):
    def test_ranks_ties(self):
        self.assertEqual(oi.pct_ranks([3, 1, 3, 2]), [0.75, 0.125, 0.75, 0.375])

    def test_pooled_rho_ignores_origin_levels(self):
        cells = [oi.Cell([[1, 2, 3], [100, 200, 300]]), oi.Cell([[1000, 2000, 3000], [-5, -4, -3]])]
        self.assertAlmostEqual(oi.rho(cells), 1.0)

    def test_partial_removes_control(self):
        rng = random.Random(1)
        C = [rng.gauss(0, 1) for _ in range(4000)]
        X = [c + rng.gauss(0, 1) for c in C]
        Y = [c + rng.gauss(0, 1) for c in C]           # X and Y related only through C
        cell = oi.Cell([C, X, Y])
        self.assertGreater(oi.rho([cell], 1, 2), 0.3)
        self.assertLess(abs(oi.partial([cell], 1, 2, 0)), 0.06)

    def test_sim_cells_partial(self):
        rng = random.Random(2)
        cells = oi.sim_cells([5000], 0.3, rng, (0.7, 0.3))
        self.assertAlmostEqual(oi.partial(cells, 1, 2, 0), 0.3, delta=0.05)
        self.assertAlmostEqual(oi.rho(cells, 0, 1), 0.7, delta=0.05)

    def test_holm(self):
        h = oi.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(h["a"], 0.03)
        self.assertAlmostEqual(h["c"], 0.06)
        self.assertAlmostEqual(h["b"], 0.06)

    def test_tb(self):
        y = [0, 0, 5, 5, 5, 5, 5, 5, 10, 10]
        c = oi.Cell([list(range(10)), y], y)
        self.assertAlmostEqual(c.tb, 10.0)


class Matching(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(oi.norm("O'Hare"), "ohare")
        self.assertEqual(oi.norm("The Loop"), "loop")
        self.assertEqual(oi.norm("Germantown - Morton"), "germantown morton")

    def test_tiers(self):
        z = ["Germantown Morton", "Mount Airy East", "Upper East Side", "Flushing", "Fishtown", "Bedford Park",
             "Norwood", "East Harlem", "Harlem"]
        site = {"Germantown - Morton|": "Germantown - Morton", "East Mount Airy|": "East Mount Airy",
                "Upper East Side (59-79)|M": "Upper East Side (59-79)", "Flushing-North|Q": "Flushing-North",
                "Fishtown - Lower Kensington|": "Fishtown - Lower Kensington",
                "Bedford Park/Norwood|B": "Bedford Park/Norwood", "Harlem-East|M": "Harlem-East",
                "Harlem-Upper|M": "Harlem-Upper", "Kingsessing|": "Kingsessing"}
        m = oi.match_names(site, z)
        self.assertEqual(m["Germantown - Morton|"]["tier"], "exact")
        self.assertEqual(m["East Mount Airy|"]["tier"], "words")
        self.assertEqual(m["Upper East Side (59-79)|M"], {"tier": "part", "zillow": ["Upper East Side"]})
        self.assertEqual(m["Flushing-North|Q"]["tier"], "part")
        self.assertEqual(m["Fishtown - Lower Kensington|"]["tier"], "ambiguous")
        self.assertEqual(m["Bedford Park/Norwood|B"]["tier"], "ambiguous")
        self.assertEqual(m["Harlem-East|M"], {"tier": "words", "zillow": ["East Harlem"]})
        self.assertEqual(m["Harlem-Upper|M"], {"tier": "part", "zillow": ["Harlem"]})
        self.assertEqual(m["Kingsessing|"]["tier"], "none")


class Hedonic(unittest.TestCase):
    def test_within_beta_recovers_truth(self):
        rng = random.Random(3)

        class D:
            pass
        d = D()
        d.k = 2
        d.sales = []
        true = {("a", 0): 0.0, ("a", 1): 0.1, ("b", 0): 0.5, ("b", 1): 0.4}
        for i in range(6000):
            u = "a" if i % 2 else "b"
            p = (i // 2) % 2
            size = rng.gauss(0, 1) + (0.5 if u == "b" else 0)     # composition differs by unit
            cat = rng.random() < 0.3
            y = true[(u, p)] + 0.8 * size + 0.2 * cat + rng.gauss(0, 0.05)
            x = ((1,) if cat else (), ((0, size),))
            d.sales.append(("p%d" % i, 2019 * 12 + 12 * p, y, u, u, "Single family", "", x))
        keep = [True] * len(d.sales)
        G, h = op.gram(d, keep)[0]
        cs = op.cell_sums(d, keep, "area", "annual")
        beta = op.within_beta(G, h, cs, d.k)
        self.assertAlmostEqual(beta[0], 0.8, delta=0.01)
        self.assertAlmostEqual(beta[1], 0.2, delta=0.01)
        lev = op.levels_from(cs, beta)
        self.assertAlmostEqual(lev[("a", 1)][0] - lev[("a", 0)][0], 0.1, delta=0.01)
        self.assertAlmostEqual(lev[("b", 1)][0] - lev[("b", 0)][0], -0.1, delta=0.01)

    def test_bmn(self):
        pairs = [(0, 1, 0.1), (1, 2, 0.2), (0, 2, 0.3), (0, 1, 0.1)]
        lv, half = op.bmn(pairs, 3)
        self.assertAlmostEqual(lv[1] - lv[0], 0.1, places=6)
        self.assertAlmostEqual(lv[2] - lv[0], 0.3, places=6)
        self.assertEqual(half, [3, 3, 2])

    def test_periods(self):
        m = oi.mi("2020-07")
        self.assertEqual(op.period_of(m, "annual"), 1)
        self.assertEqual(op.period_of(m, "half"), 3)
        self.assertEqual(oi.mstr(op.period_end(3, "half")), "2020-12")
        self.assertEqual(oi.mstr(op.period_end(1, "annual")), "2020-12")

    def test_changes_need_cells(self):
        lev = {("u", 0): (0.0, 30), ("u", 1): (0.1, 30), ("v", 0): (0.0, 5), ("v", 1): (0.2, 30)}
        ch = op.changes(lev, "annual", 2, 20)
        self.assertEqual(set(ch[1]), {"u"})
        self.assertAlmostEqual(ch[1]["u"], 10.0)


if __name__ == "__main__":
    unittest.main()
