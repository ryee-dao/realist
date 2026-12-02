import math
import time
import unittest
import urllib.robotparser

from engine.photo_hold import Robots
from engine.robots import RobotsFile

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


if __name__ == "__main__":
    unittest.main()
