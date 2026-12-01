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
