"""Buyer attention by ZIP: streaming parse of the national file, the lookup rows, the area mapping and the levels."""
import datetime as dt
import tempfile
import types
import unittest

from engine import analytics, context
from engine.http import FetchError
from engine.store import Store

HEAD = ("month_date_yyyymm,postal_code,zip_name,hh_rank,hotness_rank,demand_score,"
        "page_view_count_per_property_vs_us,quality_flag\r\n")


def line(month, z, demand, views="0.5", name='"philadelphia, pa"'):
    return f"{month},{z},{name},1,1,{demand},{views},0\r\n"


FILE = [HEAD,
        line(202610, 19103, 40), line(202609, 19103, 50), line(202608, 19103, 60), line(202607, 19103, 99),
        line(202610, 19104, 10, ""), line(202609, 19104, 11, ""), line(202608, 19104, 12, ""),
        line(202610, 19105, 5), line(202609, 19105, 5),                        # missing 2026-08: left out
        line(202610, 28315, 70, name='"aberdeen, nc"'), line(202609, 28315, 70, name='"aberdeen, nc"'),
        line(202610, 19106, ""), line(202609, 19106, 1), line(202608, 19106, 1),   # no figure in the latest month
        line(202605, 19103, 1)]


class ParseTest(unittest.TestCase):
    def test_keeps_city_zips_and_latest_three_months(self):
        labels, parsed = context.parse_attention(iter(FILE), ("191",))
        self.assertEqual(labels, ["2026-08", "2026-09", "2026-10"])
        self.assertNotIn("28315", parsed)
        self.assertEqual(parsed["19103"]["2026-10"], (40.0, 0.5))
        self.assertNotIn("2026-07", parsed["19103"])

    def test_order_does_not_matter(self):
        labels, parsed = context.parse_attention(iter([FILE[0]] + FILE[:0:-1]), ("191",))
        self.assertEqual(labels, ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(parsed["19103"]["2026-08"][0], 60.0)

    def test_rows_need_every_month(self):
        labels, parsed = context.parse_attention(iter(FILE), ("191",))
        month, rows = context.attention_rows(labels, parsed, ("191",))
        self.assertEqual(month, "2026-10")
        self.assertEqual(rows["19103"]["demand"], 50.0)
        self.assertEqual(rows["19104"]["demand"], 11.0)
        self.assertEqual(rows["19104"]["views_vs_us"], "")
        self.assertNotIn("19105", rows)
        self.assertNotIn("19106", rows)

    def test_empty(self):
        self.assertEqual(context.parse_attention(iter([HEAD]), ("191",)), ([], {}))
        self.assertEqual(context.attention_rows([], {}, ("191",)), (None, {}))


class HarvestTest(unittest.TestCase):
    def ctx(self, store, lines):
        client = types.SimpleNamespace(head=lambda url: {"etag": "v1"}, get_lines=lambda url, consume: consume(iter(lines)))
        return types.SimpleNamespace(client=client, store=store, state={}, full=False, today=dt.date(2026, 12, 1))

    def report(self):
        return {"fetched": 0, "kept": 0, "rejected": {}, "skipped": None}

    def test_writes_lookup_then_skips_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            ctx = self.ctx(store, FILE)
            r = self.report()
            context.harvest_attention(ctx, "philadelphia", r, {})
            self.assertEqual(r["kept"], 2)
            self.assertEqual(set(store.read_lookup("philadelphia_attention")), {"19103", "19104"})
            self.assertEqual(ctx.state["attention_month"], "2026-10")
            r2 = self.report()
            context.harvest_attention(ctx, "philadelphia", r2, {})
            self.assertEqual(r2["skipped"], "unchanged since the last pull")

    def test_no_figures_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FetchError):
                context.harvest_attention(self.ctx(Store(d), [HEAD]), "chicago", self.report(), {})


class MappingTest(unittest.TestCase):
    att = {"19103": {"demand": "50"}, "19104": {"demand": "10"}, "19105": {"demand": ""}}

    def test_sales_weighted(self):
        self.assertAlmostEqual(analytics.attention_value({"19103": 3, "19104": 1}, self.att), 40.0)

    def test_coverage_rule(self):
        # 6 of 10 sales covered: kept, over the covered ZIPs only
        self.assertAlmostEqual(analytics.attention_value({"19103": 6, "19999": 4}, self.att), 50.0)
        # 5 of 10 (a blank figure does not count): left out
        self.assertIsNone(analytics.attention_value({"19103": 5, "19105": 5}, self.att))
        self.assertIsNone(analytics.attention_value({}, self.att))
        self.assertIsNone(analytics.attention_value({"19103": 1}, {}))


class LevelsTest(unittest.TestCase):
    def test_fifths(self):
        values = {str(i): float(i) for i in range(10)}
        values["x"] = None
        lv = analytics.attention_levels(values)
        self.assertEqual([lv[str(i)] for i in range(10)], ["low"] * 2 + ["typical"] * 6 + ["high"] * 2)
        self.assertIsNone(lv["x"])

    def test_thirds_shown_on_the_site(self):
        lv = analytics.attention_levels({str(i): float(i) for i in range(9)}, analytics.ATTENTION_SHARE)
        self.assertEqual([lv[str(i)] for i in range(9)], ["low"] * 3 + ["typical"] * 3 + ["high"] * 3)

    def test_ties_share_a_level(self):
        lv = analytics.attention_levels({"a": 1, "b": 1, "c": 2, "d": 3, "e": 4, "f": 5, "g": 6, "h": 7, "i": 8, "j": 8})
        self.assertEqual(lv["a"], lv["b"])
        self.assertEqual(lv["i"], "high")
        self.assertEqual(lv["j"], "high")

    def test_too_few_areas(self):
        self.assertEqual(analytics.attention_levels({"a": 1, "b": 2, "c": None}), {"a": None, "b": None, "c": None})


class StreamTest(unittest.TestCase):
    def test_lines_plain_and_gzipped(self):
        import gzip
        import io
        from engine.http import _stream_lines

        class Resp(io.BytesIO):
            def __init__(self, body, enc=None):
                super().__init__(body)
                self.headers = {"Content-Encoding": enc} if enc else {}

        body = "".join(FILE).encode("utf-8")
        for resp in (Resp(body), Resp(gzip.compress(body), "gzip")):
            stats = {"bytes": 0}
            labels, parsed = context.parse_attention(_stream_lines(resp, stats), ("191",))
            self.assertEqual(labels[-1], "2026-10")
            self.assertEqual(stats["bytes"], len(body))


if __name__ == "__main__":
    unittest.main()
