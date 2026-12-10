import math
import time
import unittest
import urllib.robotparser

from engine.photo_hold import Robots
from engine.http import FetchError
from engine.robots import GOVERNMENT_DATA_HOSTS, RobotsFile, obey_robots

AGENT = "Realist"


class RfcRobotsTests(unittest.TestCase):
    def test_blank_line_after_user_agent_keeps_the_group(self):
        text = "User-agent: *\n\nDisallow: /private/\n"
        self.assertFalse(RobotsFile(text).allowed(AGENT, "/private/x"))
        # the standard-library parser drops the rule (the weakness this module fixes)
        old = urllib.robotparser.RobotFileParser()
        old.parse(text.splitlines())
        self.assertTrue(old.can_fetch(AGENT, "https://h.test/private/x"))

    def test_blank_lines_and_comments_between_rules(self):
        text = "User-agent: *\nDisallow: /a/\n\n# note\n\nDisallow: /b/\nSitemap: https://h.test/s.xml\nDisallow: /c/\n"
        robots = RobotsFile(text)
        for path in ("/a/1", "/b/1", "/c/1"):
            self.assertFalse(robots.allowed(AGENT, path), path)
        self.assertTrue(robots.allowed(AGENT, "/d/1"))

    def test_wildcards_and_end_anchor(self):
        robots = RobotsFile("User-agent: *\nDisallow: */mls_\nDisallow: /*?sort=\nDisallow: /*.pdf$\n")
        self.assertFalse(robots.allowed(AGENT, "/pa/philadelphia/mls_123/"))
        self.assertFalse(robots.allowed(AGENT, "/search/?sort=new"))
        self.assertFalse(robots.allowed(AGENT, "/files/plan.pdf"))
        self.assertTrue(robots.allowed(AGENT, "/files/plan.pdf?x=1"))   # "$" anchors the end
        self.assertTrue(robots.allowed(AGENT, "/pa/philadelphia/rentals/p_2/"))

    def test_longest_match_wins_and_allow_wins_a_tie(self):
        robots = RobotsFile("User-agent: *\nDisallow: /homes/\nAllow: /homes/rentals/\nDisallow: /x\nAllow: /x\n")
        self.assertTrue(robots.allowed(AGENT, "/homes/rentals/p_2/"))
        self.assertFalse(robots.allowed(AGENT, "/homes/sale/"))
        self.assertTrue(robots.allowed(AGENT, "/x"))
        # order does not matter (robotparser applies the first match)
        robots = RobotsFile("User-agent: *\nAllow: /homes/rentals/\nDisallow: /homes/\n")
        self.assertTrue(robots.allowed(AGENT, "/homes/rentals/"))

    def test_named_group_replaces_star_and_groups_combine(self):
        text = ("User-agent: *\nDisallow: /\n\nUser-agent: realist/2.0\nDisallow: /a/\n\n"
                "User-agent: Other\nUser-agent: REALIST\nDisallow: /b/\nCrawl-delay: 7\n")
        robots = RobotsFile(text)
        self.assertTrue(robots.allowed(AGENT, "/c/"))
        self.assertFalse(robots.allowed(AGENT, "/a/1"))
        self.assertFalse(robots.allowed(AGENT, "/b/1"))
        self.assertFalse(robots.allowed("SomeoneElse", "/c/"))
        self.assertEqual(robots.crawl_delay(AGENT), 7)
        self.assertIsNone(robots.crawl_delay("SomeoneElse"))

    def test_consecutive_user_agents_share_rules_and_new_group_after_rule(self):
        robots = RobotsFile("User-agent: a\nUser-agent: Realist\nDisallow: /x/\nUser-agent: b\nDisallow: /y/\n")
        self.assertFalse(robots.allowed(AGENT, "/x/"))
        self.assertTrue(robots.allowed(AGENT, "/y/"))

    def test_empty_disallow_percent_encoding_and_robots_txt(self):
        self.assertTrue(RobotsFile("User-agent: *\nDisallow:\n").allowed(AGENT, "/anything"))
        robots = RobotsFile("User-agent: *\nDisallow: /~joe/\nDisallow: /\n")
        self.assertFalse(robots.allowed(AGENT, "/%7Ejoe/index.html"))
        self.assertTrue(robots.allowed(AGENT, "/robots.txt"))
        self.assertTrue(RobotsFile("").allowed(AGENT, "/x"))

    def test_crawl_delay_from_star_group(self):
        robots = RobotsFile("User-agent: *\n\nCrawl-delay: 10\nDisallow: /x\n")
        self.assertEqual(robots.crawl_delay(AGENT), 10)
        self.assertFalse(robots.allowed(AGENT, "/x"))

    def test_hosted_reader_uses_rfc_rules_and_reports_crawl_delay(self):
        robots = Robots(read=lambda url: "User-agent: *\n\nDisallow: */mls_\nCrawl-delay: 4\n")
        self.assertFalse(robots.allowed("https://h.test/pa/mls_9/"))
        self.assertTrue(robots.allowed("https://h.test/pa/rentals/"))
        self.assertEqual(robots.crawl_delay("https://h.test/"), 4)

        def broken(url):
            raise OSError("down")
        self.assertIsNone(Robots(read=broken).crawl_delay("https://h.test/"))


    def test_listing_readers_wait_for_the_crawl_delay(self):
        from engine import live_listings as feed

        class Delay:
            def crawl_delay(self, url):
                return 9 if "slow" in url else None
        self.assertEqual(feed.gap(Delay(), "https://slow.test/x", 1), 9)
        self.assertEqual(feed.gap(Delay(), "https://fast.test/x", 5), 5)
        self.assertEqual(feed.gap(None, "https://slow.test/x", 1), 1)
        self.assertEqual(feed.gap(object(), "https://slow.test/x", 1), 1)   # a robots stand-in without crawl_delay


    def test_byte_order_mark_and_crawl_delay_inside_the_user_agent_run(self):
        self.assertFalse(RobotsFile("\ufeffUser-agent: *\r\nDisallow: /private\r\n").allowed(AGENT, "/private/x"))
        text = "User-agent: realist\nCrawl-delay: 5\nUser-agent: other\nDisallow: /\n"
        robots = RobotsFile(text)                 # Crawl-delay does not end the run: both agents share the rules
        self.assertFalse(robots.allowed(AGENT, "/x"))
        self.assertEqual(robots.crawl_delay(AGENT), 5)
        self.assertEqual(robots.crawl_delay("other"), 5)

    def test_crawl_delay_values_are_read_defensively(self):
        def delay(value):
            return RobotsFile(f"User-agent: *\nCrawl-delay: {value}\n").crawl_delay(AGENT)
        self.assertEqual(delay("inf"), math.inf)
        self.assertEqual(delay("1e400"), math.inf)
        self.assertEqual(delay("10,5"), 10)
        self.assertIsNone(delay("nan"))
        self.assertIsNone(delay("soon"))
        self.assertEqual(delay("2.5"), 2.5)

    def test_wildcard_matching_stays_fast_on_hostile_patterns(self):
        robots = RobotsFile("User-agent: *\nDisallow: /" + "*a" * 30 + "$\n")
        start = time.monotonic()
        self.assertTrue(robots.allowed(AGENT, "/" + "a" * 28 + "b"))
        self.assertFalse(robots.allowed(AGENT, "/" + "a" * 40))
        self.assertLess(time.monotonic() - start, 0.5)


class HostStub:
    """robots.txt answers per host: text, or an HTTP status the fetch fails with."""

    def __init__(self, answers):
        self.answers, self.slowed = answers, {}

    def get_bytes(self, url):
        host = url.split("/")[2]
        answer = self.answers[host]
        if isinstance(answer, int):
            raise FetchError(f"{host} returned {answer}: refused")
        return answer.encode()

    def slow_host(self, host, seconds):
        self.slowed[host] = seconds


class GovernmentDataExceptionTests(unittest.TestCase):
    GOV = "services5.arcgis.com"
    ALAMEDA = "/ROBnTHSNjoZ2Wm1P/arcgis/rest/services/Parcels/FeatureServer/0/query"
    OTHER_ORG = "/SomeOtherOrg12345/arcgis/rest/services/Parcels/FeatureServer/0/query"

    def test_the_exception_list_is_explicit_and_small(self):
        self.assertEqual({h: set(p) for h, p in GOVERNMENT_DATA_HOSTS.items()}, {
            "services5.arcgis.com": {"/ROBnTHSNjoZ2Wm1P/"},
            "services7.arcgis.com": {"/vIHhVXjE1ToSg0Fz/"},
            "media.api.sf.gov": {"/documents/"},
            "gisshare.norfolk.gov": {"/pubserver/rest/services/OpenData/", "/server/rest/services/NORFOLKAIR/"}})

    def test_an_unserved_robots_file_on_a_listed_government_folder_lets_the_data_be_read(self):
        for status in (401, 403, 404):
            stub = HostStub({self.GOV: status})
            self.assertIsNone(obey_robots(stub, self.GOV, [self.ALAMEDA], AGENT, 1.0))
            self.assertEqual(stub.slowed[self.GOV], 1.0)
        stub = HostStub({"services7.arcgis.com": 403, "media.api.sf.gov": 403})
        obey_robots(stub, "services7.arcgis.com", ["/vIHhVXjE1ToSg0Fz/arcgis/rest/services/"], AGENT, 1.0)
        obey_robots(stub, "media.api.sf.gov", ["https://media.api.sf.gov/documents/Secured_Roll_Data_2025-2026.xlsx"],
                    AGENT, 1.0)

    def test_another_organisation_on_a_listed_host_is_refused(self):
        for path in (self.OTHER_ORG, "/", "/ROBnTHSNjoZ2Wm1P", "/ROBnTHSNjoZ2Wm1Px/arcgis/",
                     "/ROBnTHSNjoZ2Wm1P/../SomeOtherOrg12345/arcgis/", "https://evil.test/ROBnTHSNjoZ2Wm1P/arcgis/"):
            stub = HostStub({self.GOV: 403})
            with self.assertRaises(FetchError, msg=path):
                obey_robots(stub, self.GOV, [path], AGENT, 1.0)
            self.assertNotIn(self.GOV, stub.slowed)
        with self.assertRaises(FetchError):     # a listed prefix on the wrong host
            obey_robots(HostStub({"services7.arcgis.com": 403}), "services7.arcgis.com", [self.ALAMEDA], AGENT, 1.0)
        with self.assertRaises(FetchError):     # no paths: nothing to vouch for
            obey_robots(HostStub({self.GOV: 403}), self.GOV, [], AGENT, 1.0)

    def test_one_unlisted_path_among_listed_ones_is_refused(self):
        with self.assertRaises(FetchError):
            obey_robots(HostStub({self.GOV: 403}), self.GOV, [self.ALAMEDA, self.OTHER_ORG], AGENT, 1.0)

    def test_the_naming_tools_list_is_its_own(self):
        from tools.alameda_area_names import NAMING_DATA_HOSTS
        self.assertEqual(set(NAMING_DATA_HOSTS), {"services1.arcgis.com", "services2.arcgis.com",
                                                  "services3.arcgis.com", "services.arcgis.com"})
        self.assertFalse(set(NAMING_DATA_HOSTS) & set(GOVERNMENT_DATA_HOSTS))
        berkeley = "/IYiCpZoSIq9lAxi8/arcgis/rest/services/Neighborhoods/FeatureServer/8/query"
        with self.assertRaises(FetchError):     # the engine's default list does not cover it
            obey_robots(HostStub({"services1.arcgis.com": 403}), "services1.arcgis.com", [berkeley], AGENT, 1.0)
        self.assertIsNone(obey_robots(HostStub({"services1.arcgis.com": 403}), "services1.arcgis.com", [berkeley],
                                      AGENT, 1.0, exceptions=NAMING_DATA_HOSTS))

    def test_an_unserved_robots_file_anywhere_else_stops(self):
        for host in ("www.example-listings.test", "arcgis.com", "services6.arcgis.com", "api.sf.gov",
                     "services1.arcgis.com", "services.arcgis.com"):
            with self.assertRaises(FetchError, msg=host):
                obey_robots(HostStub({host: 403}), host, ["/"], AGENT, 1.0)

    def test_busy_or_unreachable_stops_even_a_listed_host(self):
        for status in (429, 500, 503):
            with self.assertRaises(FetchError):
                obey_robots(HostStub({self.GOV: status}), self.GOV, [self.ALAMEDA], AGENT, 1.0)

    def test_a_readable_file_is_always_obeyed(self):
        with self.assertRaises(FetchError):
            obey_robots(HostStub({self.GOV: "User-agent: *\nDisallow: /ROBnTHSNjoZ2Wm1P/\n"}), self.GOV,
                        [self.ALAMEDA], AGENT, 1.0)
        with self.assertRaises(FetchError):
            obey_robots(HostStub({self.GOV: "User-agent: *\nCrawl-delay: 61\n"}), self.GOV, [self.ALAMEDA], AGENT, 1.0)
        stub = HostStub({self.GOV: "User-agent: *\nCrawl-delay: 7\nDisallow: /b/\n"})
        obey_robots(stub, self.GOV, [self.ALAMEDA], AGENT, 1.0)
        self.assertEqual(stub.slowed[self.GOV], 7)


if __name__ == "__main__":
    unittest.main()
