import datetime as dt
import math
import unittest

from tools import exclusion_check as X


def rec(parcel, date, interior="Average"):
    return {"parcel": parcel, "date": date, "ord": dt.date.fromisoformat(date).toordinal(), "f": {X.INTERIOR: interior}}


class FlagTest(unittest.TestCase):
    def setUp(self):
        self.r = [rec("a", "2020-01-01", "Rehabbed"), rec("a", "2021-01-01", "Rehabbed"), rec("b", "2020-01-01"),
                  rec("b", "2022-06-01"), rec("c", "2020-01-01"), rec("c", "2026-01-01")]
        self.adj = [10.0, 10.0 + math.log(2), 11.0, 11.0 - math.log(2), 12.0, 13.0]

    def test_modes(self):
        self.assertEqual(X.flags(self.r, self.adj, "none"), set())
        self.assertEqual(X.flags(self.r, self.adj, "jump"), {0})
        self.assertEqual(X.flags(self.r, self.adj, "mirror"), {2})
        self.assertEqual(X.flags(self.r, self.adj, "both"), {0, 2})
        self.assertEqual(X.flags(self.r, self.adj, "any"), {0, 2})
        self.assertEqual(X.flags(self.r, self.adj, "notlast"), {0, 2, 4})
        self.assertEqual(X.flags(self.r, self.adj, "jumpL", level="Average"), set())
        self.assertEqual(X.flags(self.r, self.adj, "jumpL", level="Rehabbed"), {0})

    def test_until_hides_later_resales(self):
        self.assertEqual(X.flags(self.r, self.adj, "notlast", until="2021-12-31"), {0})
        self.assertEqual(X.flags(self.r, self.adj, "jump", until="2020-12-31"), set())


if __name__ == "__main__":
    unittest.main()
