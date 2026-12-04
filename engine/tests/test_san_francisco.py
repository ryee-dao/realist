"""San Francisco: sale prices inferred from the assessor's tax rolls (engine/sources/san_francisco.py).

Hand-made rolls only: each test builds a few parcels on two consecutive rolls."""
import datetime as dt
import re
import tempfile
import unittest

from engine.http import FetchError
from engine.schema import CONDO, ROLL_PRICE, SINGLE, Normalizer
from engine.sources import Context
from engine.sources import san_francisco as sf
from engine.store import Store

TODAY = dt.date(2026, 12, 2)


def rec(total, date="", own=1.0, cls="D", area="Mission", location="0000 0748 NORTH POINT         ST0000"):
    return {"total": total, "date": date, "own": own, "class": cls, "location": location, "area": area,
            "sqft": "1500", "yb": "1925", "beds": "3", "lat": 37.76, "lon": -122.42}


def judged(prev, cur, year=2025, factor=1.02, require_date=True, held=None):
    return dict(sf.detect(prev, cur, year, factor, require_date, held=held))


class FactorTests(unittest.TestCase):
    def test_modal_ratio_among_unchanged_parcels(self):
        ratios = [1.02] * 50 + [1.0199, 1.0201] * 5 + [1.35, 0.8, 1.6, 1.0]
        self.assertEqual(sf.lien_factor(ratios), 1.02)

    def test_a_low_year_is_read_from_the_data(self):
        # 2021's factor was 1.01036: rounding to whole dollars splits the ratios between 1.0103 and 1.0104
        ratios = [1.01036 + d for d in (-0.00004, -0.00002, 0, 0.00001, 0.00003)] * 20 + [1.02, 1.5]
        self.assertAlmostEqual(sf.lien_factor(ratios), 1.01036, places=5)

    def test_factor_from_two_rolls(self):
        prev = {str(i): rec(100_000 + i * 1000) for i in range(20)}
        cur = {k: rec(round(v["total"] * 1.02)) for k, v in prev.items()}
        cur["0"] = rec(900_000)                 # one sale does not move the factor
        self.assertEqual(sf.roll_factor(prev, cur), 1.02)

    def test_no_parcels_no_factor(self):
        self.assertIsNone(sf.lien_factor([]))


class DetectionTests(unittest.TestCase):
    def test_value_change_and_sale_date_in_the_year_is_a_sale(self):
        got = judged({"1": rec(500_000)}, {"1": rec(1_200_000, "2024-08-15")})
        self.assertEqual(got, {"1": None})

    def test_unchanged_parcels_are_not_yielded(self):
        # within the 0.2% tolerance of the factor, with an old sale date
        got = judged({"1": rec(500_000, "2010-01-01"), "2": rec(500_000)},
                     {"1": rec(510_500, "2010-01-01"), "2": rec(510_000)})
        self.assertEqual(got, {})

    def test_value_change_without_the_date_is_not_a_sale(self):
        prev, cur = {"1": rec(500_000, "2015-03-01")}, {"1": rec(700_000, "2015-03-01")}   # remodel or appeal
        self.assertEqual(judged(prev, cur), {"1": sf.R_NO_DATE})
        # without the date condition the same parcel would count: the rule's reason for the date
        self.assertEqual(judged(prev, cur, require_date=False), {"1": None})

    def test_sale_date_without_a_new_value_is_not_a_sale(self):
        self.assertEqual(judged({"1": rec(500_000)}, {"1": rec(510_000, "2024-05-01")}), {"1": sf.R_NO_CHANGE})

    def test_partial_ownership_is_kept(self):
        # percent_of_ownership says how the parcel is held, not what share changed hands: every value is a sale,
        # priced like any other
        got = judged({"1": rec(500_000), "2": rec(500_000), "3": rec(500_000), "4": rec(500_000)},
                     {"1": rec(918_000, "2024-05-01", own=0.5), "2": rec(918_000, "2024-05-01", own=0.0),
                      "3": rec(918_000, "2024-05-01", own=None), "4": rec(918_000, "2024-05-01", own=0.33333)})
        self.assertEqual(got, {"1": None, "2": None, "3": None, "4": None})
        row = sf.normalize(Normalizer(TODAY), "1", rec(918_000, "2024-05-01", own=0.5), 1.02)
        self.assertEqual(row["price"], 900_000)

    def test_missing_sale_dates(self):
        # no date on either roll: a value change is not a sale (no year), nor a late one; no change yields nothing
        prev = {"1": rec(500_000), "2": rec(500_000), "3": rec(500_000, "2023-04-01")}
        cur = {"1": rec(800_000), "2": rec(510_000), "3": rec(800_000)}
        held = {"1": "", "2": "", "3": ""}
        self.assertEqual(judged(prev, cur, held=held), {"1": sf.R_NO_DATE, "3": sf.R_NO_DATE})
        # a missing date is never taken as a date after the lien date
        self.assertEqual(judged({"1": rec(500_000)}, {"1": rec(800_000, "")}, year=2024), {"1": sf.R_NO_DATE})
        norm = Normalizer(TODAY)
        self.assertIsNone(sf.normalize(norm, "1", rec(800_000), 1.02, sf.R_NO_DATE))
        self.assertEqual(norm.rejected[sf.R_NO_DATE], 1)

    def test_new_parcel_is_left_out(self):
        self.assertEqual(judged({}, {"1": rec(900_000, "2024-05-01")}), {"1": sf.R_NEW_PARCEL})


class RefreshedRollTests(unittest.TestCase):
    """The 2024 roll was snapshotted in mid-2025: some sale dates there are later than its 1 January 2024 lien date."""

    def test_a_date_after_the_lien_date_is_not_taken_as_a_sale_that_year(self):
        # sold in 2023 and again in March 2024: the 2024 roll shows the 2023 sale's value but the 2024 date
        got = judged({"1": rec(500_000)}, {"1": rec(900_000, "2024-03-10")}, year=2024)
        self.assertEqual(got, {"1": sf.R_REFRESHED})

    def test_a_later_sale_with_no_new_value_yet_waits_for_the_next_roll(self):
        roll23, roll24, roll25 = {"1": rec(500_000)}, {"1": rec(510_000, "2024-03-10")}, {"1": rec(950_000, "2024-03-10")}
        self.assertEqual(judged(roll23, roll24, year=2024), {})               # nothing on the refreshed roll
        self.assertEqual(judged(roll24, roll25, year=2025), {"1": None})      # counted once, from the next roll

    def test_two_sales_in_one_year_are_left_out(self):
        # the previous (refreshed) roll already shows a sale in the same year, on a different day
        got = judged({"1": rec(510_000, "2024-02-01")}, {"1": rec(990_000, "2024-09-30")}, year=2025)
        self.assertEqual(got, {"1": sf.R_TWICE})
        same = judged({"1": rec(510_000, "2024-02-01")}, {"1": rec(990_000, "2024-02-01")}, year=2025)
        self.assertEqual(same, {"1": None})


class RefreshedLateTests(unittest.TestCase):
    """A re-extracted roll (snapshot taken months after its lien date) carries sale dates after the lien date."""

    def test_refreshed_dates_on_the_later_roll_are_neither_a_sale_nor_a_late_one(self):
        # sold in 2023, value only on the 2025 roll, but that roll was re-extracted after a second sale in 2025
        held = {"1": "2001-01-01"}
        got = judged({"1": rec(510_000, "2001-01-01")}, {"1": rec(990_000, "2025-03-01")}, year=2025, held=held)
        self.assertEqual(got, {"1": sf.R_REFRESHED})

    def test_refreshed_roll_does_not_hide_a_sale_of_the_year_before(self):
        # the 2024 roll (refreshed) shows a sale of March 2024 and the 2023 sale's new value: left out on 2024
        # (R_REFRESHED); the March 2024 sale counts from the 2025 roll as an ordinary sale, not a late one
        roll23, roll24, roll25 = {"1": rec(500_000)}, {"1": rec(900_000, "2024-03-10")}, {"1": rec(1_300_000, "2024-03-10")}
        self.assertEqual(judged(roll23, roll24, year=2024), {"1": sf.R_REFRESHED})
        self.assertEqual(judged(roll24, roll25, year=2025, held=sf.steady(roll23, roll24, 1.02)), {"1": None})


def three_rolls(r23, r24, r25, f24=1.02, f25=1.02):
    """Judge roll 2025 (sales of 2024, late sales of 2023) as the harvest does."""
    return judged(r24, r25, year=2025, factor=f25, held=sf.steady(r23, r24, f24))


class LateSaleTests(unittest.TestCase):
    """Sales of 2023 that reach the roll a year late, on the 2025 roll."""

    def test_value_a_roll_late(self):
        # 2024 roll: the 2023 date, old value (factored); 2025 roll: same date, new value
        got = three_rolls({"1": rec(500_000)}, {"1": rec(510_000, "2023-09-15")}, {"1": rec(1_020_000, "2023-09-15")})
        self.assertEqual(got, {"1": sf.LATE_VALUE})

    def test_date_and_value_a_roll_late(self):
        # 2024 roll: neither the date nor the value; 2025 roll: both
        got = three_rolls({"1": rec(500_000, "2010-01-01")}, {"1": rec(510_000, "2010-01-01")},
                          {"1": rec(1_020_000, "2023-09-15")})
        self.assertEqual(got, {"1": sf.LATE_DATE})
        got = three_rolls({"1": rec(500_000)}, {"1": rec(510_000)}, {"1": rec(1_020_000, "2023-02-01")})
        self.assertEqual(got, {"1": sf.LATE_DATE})

    def test_late_prices_take_each_years_own_factor(self):
        norm = Normalizer(TODAY)
        # January-June: two factors (2025's and 2024's); July-December: 2025's only
        spring = sf.normalize(norm, "1", rec(1_030_200, "2023-04-01"), 1.01, sf.LATE_VALUE, prev_factor=1.02)
        autumn = sf.normalize(norm, "2", rec(1_010_000, "2023-10-01"), 1.01, sf.LATE_DATE, prev_factor=1.02)
        self.assertEqual((spring["price"], autumn["price"]), (1_000_000, 1_000_000))
        self.assertEqual((spring["valued_late"], autumn["valued_late"]), (sf.LATE_VALUE, sf.LATE_DATE))
        self.assertEqual(sf.inferred_price(1_030_200, "2023-06-30", 1.02, later=1.01), 1_000_000)
        self.assertEqual(sf.inferred_price(1_010_000, "2023-07-01", 1.02, later=1.01), 1_000_000)
        on_time = sf.normalize(norm, "3", rec(1_020_000, "2024-04-01"), 1.02)
        self.assertEqual((on_time["price"], on_time["valued_late"]), (1_000_000, ""))

    def test_a_sale_found_on_time_is_not_found_again(self):
        # 2024 roll already took the new value (an ordinary 2023 sale): not steady, so the 2025 roll adds nothing,
        # even when its value moves again (an appeal) with the same date
        r23, r24 = {"1": rec(500_000)}, {"1": rec(1_000_000, "2023-09-15")}
        self.assertEqual(judged(r23, r24, year=2024), {"1": None})
        self.assertEqual(three_rolls(r23, r24, {"1": rec(900_000, "2023-09-15")}), {"1": sf.R_NO_DATE})

    def test_a_later_sale_is_a_sale_of_its_own_year(self):
        # 2025 roll shows a 2024 date: an ordinary 2024 sale, never a late 2023 one
        got = three_rolls({"1": rec(500_000)}, {"1": rec(510_000, "2023-09-15")}, {"1": rec(1_020_000, "2024-02-01")})
        self.assertEqual(got, {"1": None})

    def test_two_dates_in_the_late_year_are_left_out(self):
        got = three_rolls({"1": rec(500_000)}, {"1": rec(510_000, "2023-03-01")}, {"1": rec(1_020_000, "2023-11-01")})
        self.assertEqual(got, {"1": sf.R_TWICE})

    def test_no_late_sales_without_the_roll_before(self):
        # the first roll pair of a pull has no earlier roll to show the value was held: no late sale is looked for
        got = judged({"1": rec(510_000, "2023-09-15")}, {"1": rec(1_020_000, "2023-09-15")}, year=2025)
        self.assertEqual(got, {"1": sf.R_NO_DATE})

    def test_steady_holds_only_unchanged_parcels(self):
        prev = {"1": rec(500_000, "2001-01-01"), "2": rec(500_000), "3": rec(0)}
        cur = {"1": rec(510_000, "2001-01-01"), "2": rec(800_000), "3": rec(510_000), "4": rec(510_000)}
        self.assertEqual(sf.steady(prev, cur, 1.02), {"1": "2001-01-01"})


class PriceTests(unittest.TestCase):
    def test_january_to_june_sales_lose_one_factor(self):
        self.assertEqual(sf.inferred_price(1_020_000, "2024-03-10", 1.02), 1_000_000)
        self.assertEqual(sf.inferred_price(1_020_000, "2024-06-30", 1.02), 1_000_000)

    def test_july_to_december_sales_stand_as_they_are(self):
        self.assertEqual(sf.inferred_price(1_020_000, "2024-07-01", 1.02), 1_020_000)
        self.assertEqual(sf.inferred_price(1_020_000, "2024-12-31", 1.01036), 1_020_000)

    def test_a_year_under_two_percent_uses_its_own_factor(self):
        self.assertEqual(sf.inferred_price(1_010_360, "2020-04-01", 1.01036), 1_000_000)

    def test_record_is_marked_as_inferred(self):
        norm = Normalizer(TODAY)
        row = sf.normalize(norm, "3512041", rec(1_020_000, "2024-02-01", cls="Z",
                                                  location="0000 0870 NORTH POINT         ST0302"), 1.02)
        self.assertEqual((row["price"], row["type"], row["price_source"]), (1_000_000, CONDO, ROLL_PRICE))
        self.assertEqual(row["address"], "870 North Point St #302")
        self.assertIsNone(row["assessed"])     # the roll value is the price here: no price-to-assessment ratio

    def test_left_out_parcel_is_counted(self):
        norm = Normalizer(TODAY)
        self.assertIsNone(sf.normalize(norm, "1", rec(900_000, "2024-05-01"), 1.02, sf.R_TWICE))
        self.assertEqual(norm.rejected[sf.R_TWICE], 1)

    def test_locations(self):
        self.assertEqual(sf.parse_location("0000 0025 BRET HARTE          TE0000"), "25 Bret Harte Te")
        self.assertEqual(sf.parse_location("0818 0816 NORTH POINT         ST0000"), "816 North Point St")
        self.assertEqual(sf.parse_location("0000 0836ANORTH POINT         ST0000"), "836A North Point St")
        self.assertEqual(sf.parse_location("0000 0650 CHESTNUT            ST0101B"), "650 Chestnut St #101B")
        self.assertEqual(sf.parse_location("0000 0411 FRANCISCO           ST110 F"), "411 Francisco St #110F")
        self.assertEqual(sf.parse_location("0000 0555 04TH                ST0635"), "555 4th St #635")
        self.assertEqual(sf.parse_location(""), "")


ROLL_ROWS = {   # roll year -> rows as the API returns them (only the columns read)
    2023: [{"parcel_number": "A", "property_class_code": "D", "assessed_land_value": "300000", "assessed_improvement_value": "200000",
            "percent_of_ownership": "1.0", "current_sales_date": "2001-01-01T00:00:00.000", "analysis_neighborhood": "Mission",
            "property_location": "0000 0100 VALENCIA            ST0000", "the_geom": {"type": "Point", "coordinates": [-122.42, 37.76]}},
           {"parcel_number": "B", "property_class_code": "Z", "assessed_land_value": "100000", "assessed_improvement_value": "100000",
            "percent_of_ownership": "1.0", "analysis_neighborhood": "Mission"}],
    2024: [{"parcel_number": "A", "property_class_code": "D", "assessed_land_value": "306000", "assessed_improvement_value": "204000",
            "percent_of_ownership": "1.0", "current_sales_date": "2001-01-01T00:00:00.000", "analysis_neighborhood": "Mission",
            "property_location": "0000 0100 VALENCIA            ST0000", "the_geom": {"type": "Point", "coordinates": [-122.42, 37.76]}},
           {"parcel_number": "B", "property_class_code": "Z", "assessed_land_value": "400000", "assessed_improvement_value": "620000",
            "percent_of_ownership": "1.0", "current_sales_date": "2023-04-02T00:00:00.000", "analysis_neighborhood": "Mission"}],
}


class FakeClient:
    rolls, latest = ROLL_ROWS, 2024

    def __init__(self, robots="User-agent: *\nCrawl-delay: 1\n"):
        self.robots, self.stats, self.slowed = robots, {"requests": 0}, {}

    def slow_host(self, host, seconds):
        self.slowed[host] = seconds

    def get_bytes(self, url):
        return self.robots.encode()

    def get_json(self, url, params):
        self.stats["requests"] += 1
        if "/api/views/" in url:
            return {"rowsUpdatedAt": 1}
        q = params["$query"]
        if "max(closed_roll_year)" in q:
            return [{"y": str(self.latest), "as_of": "2025-06-09T00:00:00.000"}]
        year = int(re.search(r"closed_roll_year = (\d+)", q).group(1))
        return self.rolls.get(year, []) if "offset 0" in q else []


class HarvestTests(unittest.TestCase):
    def ctx(self, root, client):
        return Context(client=client, store=Store(root), state={}, since="2023-01-01", full=True, today=TODAY, log=lambda m: None)

    def test_harvest_stores_marked_sales_and_the_years_factor(self):
        with tempfile.TemporaryDirectory() as root:
            client = FakeClient()
            ctx = self.ctx(root, client)
            sf.harvest(ctx)
            rows = list(ctx.store.iter_rows("san-francisco"))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["parcel"], rows[0]["price"], rows[0]["price_source"], rows[0]["area"]),
                             ("B", "1000000", ROLL_PRICE, "Mission"))
            self.assertEqual(ctx.state["rolls"]["2024"]["factor"], 1.02)
            self.assertEqual(client.slowed[sf.HOST], 1.0)

    def test_robots_refusal_stops_the_harvest(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(FetchError):
                sf.harvest(self.ctx(root, FakeClient(robots="User-agent: *\nDisallow: /resource/\n")))


def row(parcel, total, date=None, own="1.0", cls="D"):
    out = {"parcel_number": parcel, "property_class_code": cls, "assessed_land_value": str(total), "assessed_improvement_value": "0",
           "percent_of_ownership": own, "analysis_neighborhood": "Mission"}
    if date:
        out["current_sales_date"] = f"{date}T00:00:00.000"
    return out


class LateClient(FakeClient):
    """Three rolls (factor 1.02 each year): A an ordinary 2023 sale held by a half owner, B a 2023 sale valued a roll
    late (January-June), C a 2023 sale dated and valued a roll late (July-December), D an ordinary 2023 sale whose
    value moved again on 2025 with the same date (not a second sale), E unchanged."""
    latest = 2025
    rolls = {
        2023: [row("A", 500000), row("B", 500000), row("C", 500000, "2001-01-01"), row("D", 500000), row("E", 500000)],
        2024: [row("A", 1020000, "2023-05-01", own="0.5"), row("B", 510000, "2023-04-01"), row("C", 510000, "2001-01-01"),
               row("D", 800000, "2023-08-01"), row("E", 510000)],
        2025: [row("A", 1040400, "2023-05-01", own="0.5"), row("B", 1061208, "2023-04-01"), row("C", 1020000, "2023-10-01"),
               row("D", 700000, "2023-08-01"), row("E", 520200)],
    }


class HarvestLateTests(unittest.TestCase):
    def test_late_sales_are_stored_once_flagged_and_priced(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = Context(client=LateClient(), store=Store(root), state={}, since="2023-01-01", full=True, today=TODAY,
                          log=lambda m: None)
            sf.harvest(ctx)
            rows = {r["parcel"]: r for r in ctx.store.iter_rows("san-francisco")}
            self.assertEqual(sorted(rows), ["A", "B", "C", "D"])          # each sale once; E never sold
            got = {p: (r["date"], r["price"], r["valued_late"]) for p, r in rows.items()}
            self.assertEqual(got, {"A": ("2023-05-01", "1000000", ""), "B": ("2023-04-01", "1020000", sf.LATE_VALUE),
                                   "C": ("2023-10-01", "1000000", sf.LATE_DATE), "D": ("2023-08-01", "800000", "")})
            self.assertEqual(ctx.state["rolls"]["2025"]["late"], {"saleYear": 2023, "value": 1, "dateAndValue": 1})
            self.assertEqual(ctx.state["provisional_year"], 2024)


if __name__ == "__main__":
    unittest.main()
