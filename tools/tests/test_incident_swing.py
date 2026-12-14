"""tools/incident_swing.py: the robust usual swing, the rules it compares, the planted-change and persistence checks."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import incident_swing as s  # noqa: E402


def city_of(n_areas, tau, seed=3, change=0.0, sizes=(50, 3000)):
    """Areas whose counts move by chance (normal approximation) plus a normal extra swing tau, the city by `change`."""
    rnd = random.Random(seed)
    pop, cur, prev = {}, {}, {}
    for i in range(n_areas):
        k = f"a{i}"
        lam = rnd.uniform(*sizes)
        pop[k] = 5000
        prev[k] = max(10, round(rnd.gauss(lam, math.sqrt(lam))))
        mu = lam * math.exp(change + rnd.gauss(0, tau))
        cur[k] = max(10, round(rnd.gauss(mu, math.sqrt(mu))))
    return pop, cur, prev


class RobustSwing(unittest.TestCase):
    def test_recovers_a_planted_swing_and_ignores_the_citys_change(self):
        pop, cur, prev = city_of(600, 0.12, change=-0.2)
        self.assertAlmostEqual(s.pair_tau(pop, cur, prev), 0.12, delta=0.02)

    def test_chance_alone_gives_zero(self):
        pop, cur, prev = city_of(600, 0.0)
        self.assertLess(s.pair_tau(pop, cur, prev), 0.03)

    def test_a_few_real_changes_hardly_move_it_but_lead_the_mean(self):
        pop, cur, prev = city_of(300, 0.1)
        before_tau, before_mean = s.pair_tau(pop, cur, prev), s.pair_swing(pop, cur, prev)
        for k in list(cur)[:10]:          # ten areas really double
            cur[k] *= 2
        self.assertLess(abs(s.pair_tau(pop, cur, prev) - before_tau), 0.01)
        self.assertGreater(s.pair_swing(pop, cur, prev), 1.3 * before_mean)

    def test_too_few_areas(self):
        pop, cur, prev = city_of(5, 0.1)
        self.assertIsNone(s.pair_tau(pop, cur, prev))
        self.assertIsNone(s.pair_swing(pop, cur, prev))


class Rules(unittest.TestCase):
    def test_old_rule_tests_the_raw_change_new_takes_the_city_out(self):
        city = math.log(0.8)          # the city fell 20%; this area fell with it
        self.assertEqual(s.shows(800, 1000, 1.0, city, "old"), -1)
        self.assertEqual(s.shows(800, 1000, 1.0, city, "robustMult"), 0)
        self.assertEqual(s.shows(800, 1000, 0.1, city, "new"), 0)
        self.assertEqual(s.shows(1300, 1000, 0.1, city, "new"), 1)
        self.assertEqual(s.shows(9, 100, 0.0, 0.0, "new"), 0)      # under 10 on a side

    def test_planted_change_needs_less_with_less_noise(self):
        cities = [0.0]
        quiet = s.planted([0.0] * 50, cities, 400, 0.1, "new", sims=200)
        noisy = s.planted([-0.3, 0.3] * 25, cities, 400, 0.1, "new", sims=200)
        self.assertEqual(quiet["noChangeShown"], 0.0)
        self.assertLess(quiet["rise50"], noisy["rise50"])
        self.assertLessEqual(quiet["rise50"], quiet["rise80"])

    def test_false_show_near_one_in_twenty_when_the_model_fits(self):
        rate = s.false_show_model(300, 0.12, 0.12, "new", [0.0, -0.1], sims=20000)
        self.assertAlmostEqual(rate, 0.05, delta=0.01)


class Persistence(unittest.TestCase):
    def test_noise_keeps_its_sign_about_half_the_time_real_steps_keep_it(self):
        rnd = random.Random(5)
        pop = {f"a{i}": 5000 for i in range(400)}
        lam = {k: rnd.uniform(200, 2000) for k in pop}
        step = {k: (math.log(2) if i < 40 else 0.0) for i, k in enumerate(pop)}
        draw = lambda k, after: max(10, round(lam[k] * math.exp((step[k] if after else 0) + rnd.gauss(0, 0.1))))  # noqa: E731
        before, b, a, after = ({k: draw(k, t) for k in pop} for t in (False, False, True, True))
        out = s.persistence(pop, a, b, after, before, 0.1, "new")
        self.assertGreaterEqual(out["shown"], 35)
        self.assertGreater(out["keptAdjusted"], 0.75)
        # with no real steps at all, whatever is shown keeps its sign only by chance
        flat = {k: draw(k, False) for k in pop}
        noise = s.persistence(pop, flat, b, {k: draw(k, False) for k in pop}, before, 0.0, "new")
        self.assertLess(noise["keptAdjusted"], 0.65)
        self.assertGreater(noise["shown"], 50)


if __name__ == "__main__":
    unittest.main()


class ChangeCounts(unittest.TestCase):
    """The earlier windows count what the change test is applied to: less a kind the city's change leaves out."""

    def test_fetched_cells_keep_a_change_count_without_the_left_out_kind(self):
        import tempfile
        from unittest import mock
        from engine import context as C
        import context_stress as CS
        rows = [{"la": 36.85, "lo": -76.29, "o": "larceny", "k": "retail", "n": 5},
                {"la": 36.85, "lo": -76.29, "o": "robbery", "k": "theft_other", "n": 2}]
        spec = {**C.CRIME["norfolk"], "change_without": ["retail"]}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(C.CRIME, {"norfolk": spec}), \
                mock.patch.object(C, "_crime_cells", lambda client, sp, a, b: rows):
            fetcher = CS.Fetcher(d, False, lambda *a: None)
            cells = CS.fetch_cells(fetcher, "norfolk", "2026-11", 2)
        self.assertEqual(cells["36.85000,-76.29000"], {"violent": 2, "property": 5, "change": 2})


class ChangeWindows(unittest.TestCase):
    """Norfolk's swing is measured on windows ending in the month its shown change ends (crime_change_through);
    the other lagged cities keep the latest-month windows they were measured on."""

    def totals(self, city, change_windows=None):
        from unittest import mock
        raw = {"36.85000,-76.29000": {"violent_cur": 3, "property_cur": 20, "violent_prev": 2, "property_prev": 18,
                                      "retail_cur": 5, "retail_prev": 1, "change_cur": 11, "change_prev": 12}}
        store = mock.Mock()
        store.read_lookup.side_effect = lambda name: ({"g": {"lat": 36.85, "lon": -76.29, "pop": 3000}}
                                                      if name.endswith("_population") else raw)
        store.read_state.return_value = {city: {"crime_through": "2026-11", "crime_change_through": "2026-08"}}
        asked = []
        catch = mock.Mock(side_effect=lambda p: "A|", kind="outlines")
        with mock.patch.object(s.A, "load", lambda st, c: []), mock.patch.object(s.CS, "through_month", lambda r: "2026-11"), \
                mock.patch.object(s.CS, "build_geo", lambda r, t: {"A|": {}}), \
                mock.patch.object(s.A, "make_catchment", lambda *a: catch), \
                mock.patch.object(s.CS, "fetch_cells", lambda f, c, through, k: asked.append(through) or None):
            pop, totals, latest, info = s.city_totals(store, city, None, change_windows)
        return totals, latest, info, asked

    def test_norfolk_uses_its_change_windows(self):
        self.assertEqual(s.CHANGE_WINDOW_CITIES, ("norfolk",))
        totals, latest, info, asked = self.totals("norfolk")
        self.assertEqual(info["through"], "2026-08")
        self.assertEqual(asked, ["2026-08"] * 3)
        self.assertEqual((totals[0]["A|"], totals[1]["A|"]), (11, 12))       # Y0, Y1 = the change's own counts
        self.assertEqual((latest[0]["A|"], latest[1]["A|"]), (11, 12))

    def test_other_lagged_cities_keep_the_latest_month(self):
        totals, _, info, asked = self.totals("nyc")
        self.assertEqual(info["through"], "2026-11")
        self.assertEqual(asked, ["2026-11"] * 3)
        self.assertEqual(totals[0]["A|"], 23)                                 # every incident, latest window
        _, _, info, asked = self.totals("nyc", change_windows=True)          # --change-windows measures it the new way
        self.assertEqual((info["through"], asked[0]), ("2026-08", "2026-08"))
