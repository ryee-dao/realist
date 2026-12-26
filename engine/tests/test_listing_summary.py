import contextlib
import io
import json
import re
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from engine import listing_summary as ls
from engine.listing_analysis import BackendUnavailable, UsageLimit

# Hand-made descriptions only: nothing here comes from a publisher.
TEXT = ("Sold strictly as-is. New roof installed in 2023 and a newer gas furnace. Tenant in place paying $1,450 a "
        "month, lease runs to June 2027. Two-car garage off the rear alley. HOA fee of $210 per month. Stunning "
        "home on a quiet, family-friendly street, steps to the Route 15 trolley. Call Pat at 215-555-0100 today!")
NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def main_at_now(argv, **kw):
    """``ls.main`` on the tests' clock (NOW). By the real clock a fixture's fixed list dates pass the headline window
    (30 days), then the keep (180 days), and the test fails from that day on."""
    run = ls.CityRun
    with mock.patch.object(ls, "CityRun", lambda *a, **k: run(*a, now=NOW, **k)):
        return ls.main(argv, **kw)


def item(fact, quote, kind="feature"):
    return {"fact": fact, "kind": kind, "quote": quote}


class Checks(unittest.TestCase):
    def test_good_facts_are_kept_in_kind_order(self):
        kept, dropped, spans = ls.check_facts([
            item("Two-car garage", "Two-car garage"),
            item("New roof 2023", "New roof installed in 2023", "update"),
            item("Sold as-is", "Sold strictly as-is", "issue"),
            item("HOA $210/month", "HOA fee of $210 per month", "terms")], TEXT)
        self.assertEqual([f["text"] for f in kept], ["Sold as-is", "New roof 2023", "HOA $210/month", "Two-car garage"])
        self.assertEqual(dropped, [])
        self.assertEqual(len(spans), 4)
        # nearby places are not facts about the house
        _, dropped, _ = ls.check_facts([item("Near Route 15 trolley", "steps to the Route 15 trolley", "location")], TEXT)
        self.assertEqual(dropped[0]["why"], "trivia or vague")

    def test_quote_check_ignores_case_whitespace_and_quote_marks(self):
        text = "Seller’s   estate sale.\nNO  access to the interior."
        kept, _, _ = ls.check_facts([item("Estate sale", "seller's estate SALE", "issue"),
                                     item("No interior access", "no access to the interior", "issue")], text)
        self.assertEqual(len(kept), 2)

    def test_a_fact_without_a_real_quote_is_dropped(self):
        kept, dropped, _ = ls.check_facts([item("Basement waterproofed", "basement was waterproofed", "update"),
                                           item("Fire damage", "", "issue"), item("Garage", "ga")], TEXT)
        self.assertEqual(kept, [])
        self.assertEqual({d["why"] for d in dropped}, {"quote not in description"})

    def test_numbers_must_come_from_the_quote(self):
        kept, dropped, _ = ls.check_facts([item("New roof 2022", "New roof installed in 2023", "update"),
                                           item("Rent $1,450/month", "paying $1,450 a month", "terms"),
                                           item("2-car garage", "Two-car garage")], TEXT)
        self.assertEqual([f["text"] for f in kept], ["Rent $1,450/month", "2-car garage"])
        self.assertEqual(dropped[0]["why"], "number not in quote")

    def test_articles_in_a_quote_do_not_matter(self):
        text = "Its best feature is the finished basement."
        kept, _, _ = ls.check_facts([item("Finished basement", "a finished basement")], text)
        self.assertEqual(len(kept), 1)
        kept, _, _ = ls.check_facts([item("Basement", "the a an")], text)
        self.assertEqual(kept, [])

    def test_spelled_numbers_count(self):
        text = "Tenant has twenty-four months left on the lease. The unit is on the ninth floor."
        kept, _, _ = ls.check_facts([item("Lease has 24 months left", "twenty-four months left on the lease", "terms"),
                                     item("9th floor", "the ninth floor")], text)
        self.assertEqual(len(kept), 2)

    def test_claims_must_be_in_the_description(self):
        text = "Three-unit building, sold AS IS. Detached garage."
        kept, dropped, _ = ls.check_facts([item("Three legal units", "Three-unit", "terms"),
                                           item("Vacant at closing", "Three-unit building", "issue"),
                                           item("Sold as-is", "sold AS IS", "issue"),
                                           item("Detached garage", "Detached garage")], text)
        self.assertEqual([f["text"] for f in kept], ["Sold as-is", "Detached garage"])
        self.assertEqual({d["why"] for d in dropped}, {"claim not in description"})

    def test_home_types_and_rooms_are_not_people(self):
        kept, dropped, _ = ls.check_facts([item("Legal two-family", "legal two-family"), item("Family room", "family room"),
                                           item("Great room", "great room"), item("Gated community", "gated community")],
                                          "A legal two-family in a gated community, with a family room and a great room.")
        self.assertEqual([f["text"] for f in kept], ["Legal two-family"])
        self.assertEqual({d["why"] for d in dropped}, {"trivia or vague"})     # rooms and amenities, never "people"

    def test_copies_long_facts_opinions_and_contacts_are_dropped(self):
        copy = "Tenant in place paying $1,450 a month lease"           # 8 words straight from the text
        kept, dropped, _ = ls.check_facts([
            item(copy, "Tenant in place paying $1,450 a month", "terms"),
            item("Roof " + "very " * 12 + "new", "New roof", "update"),
            item("Stunning home", "Stunning home"),
            item("Family-friendly street", "family-friendly street", "location"),
            item("Quiet street", "quiet", "location"),
            item("Call Pat 215-555-0100", "Call Pat at 215-555-0100")], TEXT)
        self.assertEqual(kept, [])
        self.assertEqual([d["why"] for d in dropped], ["copied words", "too long", "opinion or people",
                                                       "opinion or people", "opinion or people",
                                                       "contact or call to action"])

    def test_copy_run_counts_consecutive_words_only(self):
        self.assertTrue(ls.copy_run("x new roof installed in 2023 and a newer y", TEXT))
        self.assertFalse(ls.copy_run("new roof 2023 and newer gas furnace installed", TEXT))

    def test_near_duplicates(self):
        self.assertTrue(ls._same("Two-car garage", "Attached two-car garage"))
        self.assertTrue(ls._same("Large new deck", "New large deck"))
        self.assertFalse(ls._same("Apt 3: 3 bedrooms", "Apt 2: 3 bedrooms"))
        self.assertFalse(ls._same("In Ravenswood", "Near Ravenswood Metra station"))
        self.assertFalse(ls._same("First floor: 3 bedrooms", "Second floor: 3 bedrooms"))

    def test_duplicates_and_unknown_kinds(self):
        kept, _, _ = ls.check_facts([item("Two-car garage", "Two-car garage", "bogus"),
                                     item("two-car garage", "Two-car garage"), "junk"], TEXT)
        self.assertEqual(kept, [{"text": "Two-car garage", "kind": "feature"}])


class Importance(unittest.TestCase):
    def test_trivia_and_vague_facts_are_dropped(self):
        for f in ("GE Cafe appliances", "Significant system upgrades throughout", "Hardwood floors throughout",
                  "Primary suite covers 4th level", "Stainless steel appliances", "Many updates", "Walk-in closet"):
            self.assertTrue(ls.is_trivia(f), f)
        for f in ("New roof 2023", "Two-car garage", "Updated kitchen with quartz counters", "Sold as-is",
                  "Finished basement with new carpet", "Tenant pays $1,450 a month"):
            self.assertFalse(ls.is_trivia(f), f)
        text = "GE Cafe appliances. New roof in 2023."
        kept, dropped, _ = ls.check_facts([item("GE Cafe appliances", "GE Cafe appliances"),
                                           item("New roof 2023", "New roof in 2023", "update")], text)
        self.assertEqual(([f["text"] for f in kept], dropped[0]["why"]), (["New roof 2023"], "trivia or vague"))


class SummaryChecks(unittest.TestCase):
    FACTS = [{"text": "Sold as-is", "kind": "issue"}, {"text": "New roof 2023", "kind": "update"},
             {"text": "Tenant in place, lease to June 2027", "kind": "terms"}, {"text": "Two-car garage", "kind": "feature"}]
    HOME = {"beds": 3, "baths": 2, "type": "Row/Townhouse", "price": 250000}

    def check(self, s):
        return ls.check_summary(s, TEXT, self.HOME, self.FACTS)

    def test_a_plain_summary_passes(self):
        s = "Three-bedroom row house sold as-is with a tenant in place until June 2027. The roof was replaced in 2023, and there is a two-car garage."
        self.assertEqual(self.check(s), (s, None))
        self.assertEqual(self.check("3-bed, 2-bath home sold as-is."), ("3-bed, 2-bath home sold as-is.", None))  # known fields

    def test_failures_are_dropped_not_repaired(self):
        cases = {
            "": "empty",
            "Sold as-is. " * 4 + "Fine.": "too long",
            " ".join(["word"] * 56): "too long",
            "Sold as-is with a new roof from 2019.": "number not in description",
            "Sold as-is; the basement unit is legal.": "claim not in description",
            "A home on a quiet street with a new roof in 2023.": "opinion, advice or people",
            "Sold as-is, a good opportunity for investors.": "opinion, advice or people",
            "Sold as-is. Call Pat to see it.": "contact or call to action",
            "Tenant in place paying $1,450 a month, lease runs to June 2027.": "copied words",
        }
        for s, why in cases.items():
            self.assertEqual(self.check(s), (None, why), s)
        # a claim the description makes is allowed even when no kept fact carries it
        self.assertEqual(ls.check_summary("Sold as-is.", TEXT, self.HOME, self.FACTS[1:]), ("Sold as-is.", None))
        # sale terms that name the buyer or seller are terms, not people or advice
        text = "Cash buyers only. Sold as-is. Buyer pays transfer tax."
        facts = [{"text": "Cash buyers only", "kind": "issue"}, {"text": "Sold as-is", "kind": "issue"}]
        self.assertEqual(ls.check_summary("Sold as-is to cash buyers only; the buyer pays transfer tax.", text, {}, facts)[1], None)


class Accuracy(unittest.TestCase):
    """Hand-made cases for the v10 checks: what a listing really says, read tolerantly; nothing added to it."""
    TEXT = ("Sold uninsured; eligible for FHA 203K renovation loan. R6 ZOINING for apartments. Sewer Lateral and Sidewalk Certs complete. "
            "Garage space available for an additional $35K. Bring your updates and make it your own! The housing "
            "authority payment standard for this zip code is $1,848 per month. Delivered vacant. On-street parking. "
            "Third floor could be a 2-bedroom. Unit 1 is a 4-bedroom, 2.5-bath duplex-down; units 2 and 3 are "
            "two bedrooms and two-and-a-half baths. Central air. New roof 2021. Doorman building. Tenant pays "
            "$1,450 a month. Gas fireplace.")

    def check(self, fact, quote, kind="feature"):
        return ls.check_fact(item(fact, quote, kind), self.TEXT)[:2]

    def test_codes_typos_and_shorthand_in_the_listing_do_not_drop_a_true_fact(self):
        for fact, quote in (("Renovation loan (FHA 203k) eligible", "eligible for FHA 203(k) renovation loan"),
                            ("Zoned for apartments (R6)", "R6 ZONING for apartments"),
                            ("Sewer lateral and sidewalk certificates complete", "Sewer Lateral and Sidewalk Certs complete"),
                            ("Garage space costs extra $35,000", "Garage space available for an additional $35K"),
                            ("Units 2 and 3: 2 bedrooms, 2.5 baths each", "units 2 and 3 are two bedrooms")):
            self.assertIsNotNone(self.check(fact, quote, "terms")[0], fact)

    def test_added_or_strengthened_words_are_dropped(self):
        self.assertEqual(self.check("Street parking only", "On-street parking"), (None, "strengthening word not in text"))
        self.assertEqual(self.check("Parking never included", "On-street parking")[1], "strengthening word not in text")

    def test_possibilities_are_not_done_facts(self):
        self.assertEqual(self.check("Updated", "Bring your updates", "update"), (None, "possibility stated as fact"))
        self.assertEqual(self.check("Third floor is a 2-bedroom", "Third floor could be a 2-bedroom"),
                         (None, "possibility stated as fact"))
        self.assertIsNotNone(self.check("Unit 1: 4 bedrooms, 2.5 baths", "Unit 1 is a 4-bedroom, 2.5-bath")[0])

    def test_a_payment_standard_is_not_the_rent(self):
        self.assertEqual(self.check("Rent $1,848 a month", "$1,848 per month", "terms"), (None, "amount tied to another thing"))
        self.assertIsNotNone(self.check("Tenant pays $1,450 a month", "Tenant pays $1,450 a month", "terms")[0])
        self.assertEqual(self.check("HOA $1,450 a month", "$1,450 a month", "terms")[1], "amount tied to another thing")

    def test_equipment_and_amenities_need_an_age_or_a_replacement(self):
        for fact, quote in (("Central air", "Central air"), ("Doorman building", "Doorman building"),
                            ("Gas fireplace", "Gas fireplace")):
            self.assertEqual(self.check(fact, quote)[1], "trivia or vague", fact)
        self.assertIsNotNone(self.check("New roof 2021", "New roof 2021", "update")[0])
        self.assertTrue(ls.is_trivia("Renovated"))
        self.assertTrue(ls.is_trivia("Fully renovated"))                  # says nothing about what was redone
        self.assertFalse(ls.is_trivia("Fully renovated, including kitchen and baths", "update"))
        self.assertTrue(ls.is_trivia("Updated bathroom fixtures"))
        self.assertTrue(ls.is_trivia("Extra storage unit included"))
        self.assertTrue(ls.is_trivia("Garage across from building"))
        self.assertTrue(ls.is_trivia("If rented, tenant pays all utilities"))
        self.assertFalse(ls.is_trivia("Roof leaks", "issue"))

    def test_jargon_is_written_out_or_dropped(self):
        self.assertEqual(ls.expand("Sold uninsured; FHA 203b loans not allowed"),
                         "Sold uninsured; standard government-insured (FHA) loans not allowed")
        self.assertEqual(ls.expand("HUD-owned; new AC"), "government-owned (HUD); new air conditioning")
        self.assertEqual(ls.expand("FHA standard FHA loans not allowed"), "standard government-insured (FHA) loans not allowed")
        self.assertEqual(ls.jargon("Zoned for apartments (R6)"), [])
        self.assertEqual(ls.jargon("Zoned R6"), ["R6"])
        self.assertEqual(ls.jargon("Junior 4 with pied-a-terre allowed"), ["Junior 4", "pied-a-terre"])
        self.assertEqual(self.check("BMR unit", "duplex-down")[1], "jargon")
        self.assertEqual(ls.jargon("Zoned CMX-2, mixed commercial and residential"), [])
        self.assertEqual(ls.expand("Unit 1 is a duplex-down"), "Unit 1 is a two-level unit")

    def test_claim_words_allow_aliases_and_typos_in_the_text(self):
        self.assertEqual(ls._claims_missing("Zoned for apartments", "R6 ZOINING"), set())
        self.assertEqual(ls._claims_missing("Buyer pays use-and-occupancy certificate", "Buyer pays U&O"), set())
        self.assertEqual(ls._claims_missing("Legal units", "three units"), {"legal"})
        self.assertEqual(ls._claims_missing("Delivered vacant", "currently fully vacant"), {"deliver"})

    def test_reworded_duplicates(self):
        self.assertTrue(ls._same("Condo conversion in 2012", "Converted to condos 2012"))
        self.assertFalse(ls._same("Roof replaced 2020", "Furnace replaced 2020"))


class SummaryAccuracy(unittest.TestCase):
    TEXT = ("Sold as-is. New roof 2023. Central air, gorgeous patio. Garage parking may be rented. Owned by one family "
            "for 40 years; bring your updates. Located on Conlyn St in Germantown.")
    FACTS = [{"text": "Sold as-is", "kind": "issue"}, {"text": "New roof 2023", "kind": "update"},
             {"text": "Garage parking can be rented", "kind": "feature"}]
    HOME = {"address": "1641 Conlyn St, Philadelphia, PA 19141", "_places": ["Germantown", "Philadelphia"],
            "_city": "philadelphia", "type": "Row/Townhouse"}

    def test_failures_name_the_words_to_avoid(self):
        cases = {"Row house sold as-is; garage parking is for rent only.": ("strengthening word", ["only"]),
                 "Row house with central air and a patio, sold as-is.": ("amenities", ["central air", "patio"]),
                 "Row house in Germantown sold as-is.": ("repeats the address", ["Germantown"]),
                 "Row house on Conlyn sold as-is.": ("repeats the address", ["conlyn"]),
                 "Row house; the listing gives no details on condition.": ("about what is missing",
                                                                           ["the listing gives", "no details"]),
                 "Sold as-is; the seller's family owned it for 40 years.": ("opinion, advice or people",
                                                                            ["family", "seller's"]),
                 "Row house sold as-is, suits multi-generational living.": ("opinion, advice or people",
                                                                            ["suits", "multi-generational"])}
        for s, (why, words) in cases.items():
            self.assertEqual(ls.check_summary_detail(s, self.TEXT, self.HOME, self.FACTS), (None, why, words), s)
        ok = "Row house sold as-is with a new roof from 2023 and garage parking that can be rented."
        self.assertEqual(ls.check_summary(ok, self.TEXT, self.HOME, self.FACTS), (ok, None))
        msg = ls.summary_problem("repeats the address", ["Germantown"])
        self.assertTrue(msg.endswith('Do not use: "Germantown".'))

    def test_a_failed_summary_keeps_its_passing_sentences(self):
        raw = "Row house sold as-is with a new roof from 2023. It has central air and a patio."
        self.assertEqual(ls.check_summary(raw, self.TEXT, self.HOME, self.FACTS)[1], "amenities")
        self.assertEqual(ls.salvage_summary(raw, self.TEXT, self.HOME, self.FACTS), "Row house sold as-is with a new roof from 2023.")
        self.assertIsNone(ls.salvage_summary("It has central air and a patio.", self.TEXT, self.HOME, self.FACTS))

    def test_sentences_start_upper_case(self):
        s = "Row house sold as-is. new roof from 2023."
        self.assertEqual(ls.check_summary(s, self.TEXT, self.HOME, self.FACTS)[0], "Row house sold as-is. New roof from 2023.")

    def test_updates_need_an_update_fact(self):
        s = "Row house with recent updates, sold as-is."
        self.assertEqual(ls.check_summary(s, self.TEXT, self.HOME, self.FACTS[:1]), (None, "possibility stated as fact"))

    def test_a_rewrite_joins_the_facts_in_sentences_and_adds_nothing(self):
        ok = "This row house is sold as-is. It also had a new roof in 2023, and its garage parking can be rented."
        self.assertEqual(ls.check_rewrite_detail(ok, self.FACTS, self.HOME, self.TEXT), (ok, None, []))
        cases = {"Key facts for this row house: sold as-is; new roof 2023.": "a list, not sentences",
                 "This row house is sold as-is; it had a new roof in 2023.": "a list, not sentences",
                 "This row house is sold as-is. It had a new roof in 2024.": "number not in facts",
                 "This row house is sold as-is. It had a sturdy new roof in 2023.": "added words",
                 "This row house is sold as-is but had a new roof in 2023.": "added words",
                 "This row house is only sold as-is.": "added words",
                 "This row house is not sold as-is.": "added words",
                 "This row house in Germantown is sold as-is.": "added words",
                 "": "empty"}
        for s, why in cases.items():
            self.assertEqual(ls.check_rewrite_detail(s, self.FACTS, self.HOME, self.TEXT)[1], why, s)
        self.assertEqual(ls.check_rewrite_detail(cases and "This row house had a sturdy roof.", self.FACTS, self.HOME,
                                                 self.TEXT)[2], ["sturdy"])
        # the card-summary checks still apply (here: an amenity no fact names is not added, a place is never named)
        facts = self.FACTS + [{"text": "Two blocks from Germantown Ave", "kind": "location"}]
        self.assertEqual([f["text"] for f in ls.rewrite_facts(facts, self.HOME)], [f["text"] for f in self.FACTS])
        # spelled numbers count as the facts' numbers; word endings may change ("rented" for "rent")
        facts = [{"text": "Two units, rent $1,200 each", "kind": "terms"}]
        self.assertEqual(ls.check_rewrite_detail("This home has two units, each rented for $1,200.", facts, {},
                                                 "Two units, rent $1,200 each.")[1], None)
        self.assertEqual(ls.check_rewrite_detail("This home has three units, rented for $1,200.", facts, {},
                                                 "Two units, rent $1,200 each.")[1], "added words")

    def test_a_rewrite_keeps_the_neutral_and_absent_filters(self):
        facts = [{"text": "Asphalt roof (type stated, no age given)", "kind": "update"},
                 {"text": "Condo described as beautifully renovated", "kind": "update"}]
        self.assertEqual(ls.check_rewrite_detail("This house has an asphalt roof with no age given.", facts[:1], {"type": "House"},
                                                 "Asphalt roof.")[1], "about what is missing")
        self.assertEqual(ls.check_rewrite_detail("This condo is described as beautifully renovated.", facts[1:],
                                                 {"type": "Condo"}, "Beautifully renovated condo.")[1:],
                         ("opinion, advice or people", ["beautifully"]))

    def test_a_rewrite_sees_only_the_home_word_and_the_facts(self):
        msg = json.loads(ls.rewrite_message([(self.HOME, self.FACTS)], ["ABCD"], {"ABCD": "It was a list."}))
        self.assertEqual(msg, {"listings": [{"id": "ABCD", "home": "row house", "problem": "It was a list.",
                                             "facts": ["Sold as-is", "New roof 2023", "Garage parking can be rented"]}]})


class FakeHeadlineAsker:
    """Answers the headline pass from a function of (home, facts, problem); records what each call was given. An
    answer of None leaves the listing unanswered (a spent budget or a failed call)."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def ask(self, group, checks=None, depth=0, problems=None, rejected=None, rewrite=False, headline=False):
        assert headline and not rewrite
        self.calls.append((group, dict(problems or {})))
        out = {j: self.answer(home, facts, (problems or {}).get(j)) for j, (home, facts, _) in enumerate(group)}
        return {j: {"headline": h} for j, h in out.items() if h is not None}


def fact_list(*texts, kind="feature"):
    return [{"text": t, "kind": kind} for t in texts]


class HeadlineChecks(unittest.TestCase):
    """``check_headline_detail``, one scenario per test. ``must`` is built from the facts as ``headline_pending``
    builds it unless given."""
    FACTS = [{"text": "Sold as-is", "kind": "issue"}, {"text": "Three units", "kind": "terms"},
             {"text": "New roof 2023", "kind": "update"}, {"text": "Garage", "kind": "feature"}]
    HOME = {"address": "1641 Conlyn St, Philadelphia, PA 19141", "_places": ["Germantown", "Philadelphia"],
            "_city": "philadelphia", "type": "Townhouse"}

    def check(self, h, facts=None, must=None):
        facts = self.FACTS if facts is None else facts
        must = ls.headline_must(facts) if must is None else must
        return ls.check_headline_detail(h, facts, self.HOME, must)

    def assertRejected(self, h, facts=None, why=None):
        got = self.check(h, facts)
        self.assertIsNone(got[0], h)
        if why:
            self.assertEqual(got[1], why, h)

    def test_brief_cases(self):
        ok = lambda h, must=(): ls.check_headline_detail(h, self.FACTS, self.HOME, must)
        self.assertEqual(ok("Three units, sold as-is")[0], "Three units, sold as-is")
        self.assertEqual(ok("Three units with a new roof and a garage too")[1], "too long")
        self.assertEqual(ok("Four units, sold as-is")[1], "number not in facts")      # "four" is not in the facts
        self.assertEqual(ok("Charming townhouse with garage")[1] is not None, True)   # opinion / added word
        self.assertEqual(ok("Townhouse with garage.")[1], "a sentence")
        self.assertEqual(ok("Townhouse with garage", must=("as_is",))[1], "must-not-miss term absent")
        self.assertEqual(ok("Townhouse sold as-is", must=("as_is",))[0], "Townhouse sold as-is")

    def test_unhyphenated_as_is_passes(self):
        self.assertEqual(self.check("Sold as is, three units")[0], "Sold as is, three units")

    def test_facts_joined_by_and_or_with_pass(self):
        self.assertEqual(self.check("Garage and new roof 2023", must=())[1], None)

    def test_trailing_comma_rejected(self):
        self.assertRejected("Three units, sold as-is,", why="a sentence")

    def test_ellipsis_rejected(self):
        self.assertRejected("Three units, sold as-is…", why="a sentence")

    def test_opinion_keeps_its_reason(self):
        self.assertEqual(self.check("Charming townhouse with garage")[1:], ("opinion, advice or people", ["Charming"]))

    def test_place_keeps_its_reason(self):
        self.assertEqual(self.check("Germantown townhouse, sold as-is")[1:], ("repeats the address", ["Germantown"]))

    def test_contact_keeps_its_reason(self):
        self.assertEqual(self.check("Sold as-is, call now")[1], "contact or call to action")

    def test_an_added_word_is_named(self):
        self.assertEqual(self.check("Sold as-is with sturdy garage")[1:], ("added words", ["sturdy garage"]))

    def test_number_not_in_facts(self):
        self.assertEqual(self.check("Sold as-is, new roof 2024")[1:], ("number not in facts", ["2024"]))

    def test_claim_not_in_facts(self):
        self.assertRejected("Sold as-is, three units", facts=fact_list("Three units", "Garage"), why="claim not in facts")

    def test_word_moved_to_another_fact(self):
        self.assertRejected("Sold as-is with new garage", why="added words")

    def test_year_moved_to_another_fact(self):
        self.assertRejected("Units sold as-is 2023", why="added words")

    def test_a_lone_number_is_rejected(self):
        self.assertRejected("Sold as-is, garage, 2023", why="added words")

    def test_negated_fact_cannot_be_flipped(self):
        self.assertRejected("New roof, two units", facts=fact_list("Roof is not new", "Two units"))

    def test_negated_word_on_its_own_is_rejected(self):
        self.assertRejected("Two units, new", facts=fact_list("Roof is not new", "Two units"), why="a fact negated")

    def test_not_sold_as_is_cannot_become_sold_as_is(self):
        self.assertRejected("Two units sold as-is", facts=fact_list("Not sold as-is", "Two units"))

    def test_not_sold_as_is_split_by_comma(self):
        self.assertRejected("Two units, sold as-is", facts=fact_list("Not sold as-is", "Two units"))

    def test_number_from_another_fact(self):
        facts = fact_list("HOA $210 a month", "Rent $1,450 a month", "Two units")
        self.assertRejected("Two units, rent $210 a month", facts=facts)

    def test_swapped_years(self):
        self.assertRejected("Roof 2019, furnace 2023", facts=fact_list("Furnace 2019", "Roof 2023"))

    def test_words_mixed_between_facts(self):
        facts = [{"text": "Fire damage in basement", "kind": "issue"}, {"text": "New kitchen", "kind": "update"}]
        self.assertRejected("New basement, fire kitchen", facts=facts)

    def test_bare_no_repairs_does_not_satisfy_must(self):
        facts = [{"text": "Seller will make no repairs", "kind": "terms"}, {"text": "Needs a new roof", "kind": "issue"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertRejected("No repairs, two units", facts=facts)

    def test_full_no_repairs_phrase_passes(self):
        facts = [{"text": "Seller will make no repairs", "kind": "terms"}, {"text": "Two units", "kind": "terms"}]
        self.assertEqual(self.check("Seller will make no repairs", facts=facts)[1], None)

    def test_mild_term_does_not_cover_a_severe_one(self):
        facts = [{"text": "Fire damage", "kind": "issue"}, {"text": "Dated kitchen", "kind": "issue"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertRejected("Two units, dated kitchen", facts=facts, why="must-not-miss term absent")

    def test_severe_term_said_passes(self):
        facts = [{"text": "Fire damage", "kind": "issue"}, {"text": "Dated kitchen", "kind": "issue"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertEqual(self.check("Fire damage, two units", facts=facts)[1], None)

    def test_squatters_are_must_not_miss(self):
        self.assertRejected("Three units", facts=fact_list("Occupied by squatters", "Three units"),
                            why="must-not-miss term absent")


    def test_a_limit_left_off_before_is_rejected(self):
        self.assertRejected("Two units", facts=fact_list("Zoned for two units", "Garage"), why="a fact trimmed")

    def test_up_to_left_off_is_rejected(self):
        self.assertRejected("4 units, garage", facts=fact_list("Up to 4 units allowed", "Garage"), why="a fact trimmed")

    def test_partially_left_off_is_rejected(self):
        self.assertRejected("Finished basement, garage", facts=fact_list("Partially finished basement", "Garage"),
                            why="a fact trimmed")

    def test_formerly_left_off_is_rejected(self):
        self.assertRejected("Three units", facts=fact_list("Formerly three units"), why="a fact trimmed")

    def test_permitted_left_off_is_rejected(self):
        self.assertRejected("Three units", facts=fact_list("Permitted for three units"), why="a fact trimmed")

    def test_a_condition_left_off_is_rejected(self):
        self.assertRejected("Three units", facts=fact_list("Three units if converted"), why="a fact trimmed")

    def test_room_for_left_off_is_rejected(self):
        self.assertRejected("Garage, two units", facts=fact_list("Room for a garage", "Two units"), why="a fact trimmed")

    def test_a_parking_space_is_not_a_limit(self):
        for h in ("Condo with deeded parking", "Short sale condo with parking"):
            self.assertNotEqual(self.check(h, facts=fact_list("Deeded parking space"))[1], "a fact trimmed", h)

    def test_a_rec_room_is_not_a_limit(self):
        self.assertEqual(self.check("Finished basement", facts=fact_list("Finished basement with rec room"))[1], None)

    def test_an_illegal_unit_left_off_is_rejected(self):
        self.assertRejected("Two units", facts=fact_list("Two units, one illegal"), why="a fact trimmed")

    def test_an_option_left_off_is_rejected(self):
        self.assertRejected("Second unit, garage", facts=fact_list("Option to add second unit", "Garage"),
                            why="a fact trimmed")

    def test_a_plain_to_left_off_passes(self):
        facts = [{"text": "Fire damage to kitchen", "kind": "issue"}, {"text": "Sold as-is", "kind": "terms"}]
        self.assertEqual(self.check("Fire damage, sold as-is", facts=facts)[1], None)

    def test_a_negation_left_off_after_is_rejected(self):
        self.assertRejected("Three units, garage", facts=fact_list("Three units", "Garage not included"),
                            why="a fact negated")

    def test_kept_probe_rows_still_pass(self):
        for h in ("Sold as is, three units", "Three units and garage, sold as-is", "Three units, as-is"):
            self.assertEqual(self.check(h)[1], None, h)

    def test_occupancy_does_not_cover_fire_damage(self):
        facts = [{"text": "Fire damage", "kind": "issue"}, {"text": "Tenant in place", "kind": "terms"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertRejected("Tenant in place, two units", facts=facts, why="must-not-miss term absent")

    def test_cash_only_does_not_cover_condemned(self):
        facts = [{"text": "Condemned", "kind": "issue"}, {"text": "Cash only", "kind": "terms"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertRejected("Cash only, two units", facts=facts, why="must-not-miss term absent")

    def test_as_is_does_not_cover_fire_damage(self):
        facts = [{"text": "Fire damage", "kind": "issue"}, {"text": "Sold as-is", "kind": "terms"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertRejected("Sold as-is, two units", facts=facts, why="must-not-miss term absent")

    def test_condition_term_said_passes_beside_sale_terms(self):
        facts = [{"text": "Fire damage", "kind": "issue"}, {"text": "Sold as-is", "kind": "terms"},
                 {"text": "Two units", "kind": "terms"}]
        self.assertEqual(self.check("Fire damage, sold as-is", facts=facts)[1], None)


class HeadlineStressRows(unittest.TestCase):
    """The stress test's misleading rows (task-11 report, M1-M16) and its false must terms, one scenario per test."""
    CONDO = {"_city": "nyc", "_places": [], "type": "Condo"}
    HOUSE = {"_city": "chicago", "_places": [], "type": "Single Family"}

    def check(self, h, facts, home=None):
        return ls.check_headline_detail(h, facts, home or self.HOUSE, ls.headline_must(facts))

    def test_m1_a_comparison_with_the_sites_own_fields_is_not_headline_material(self):
        self.assertIsNone(self.check("Three bedrooms, versus two shown", fact_list("Three bedrooms, versus two shown"))[0])

    def test_m2_a_photo_note_is_not_a_must_term(self):
        self.assertEqual(ls.headline_must(fact_list("Some photos virtually renovated")), ())

    def test_m2_a_photo_note_is_not_headline_material(self):
        facts = [{"text": "Some photos virtually renovated", "kind": "issue"},
                 {"text": "Special assessment $351.11/mo to June 2027", "kind": "terms"}]
        self.assertIsNone(self.check("Some photos virtually renovated", facts, self.CONDO)[0])

    def test_m3_m4_virtually_staged_is_not_a_must_term(self):
        for text in ("Photos may be virtually staged", "Some photos may be virtually staged"):
            self.assertEqual(ls.headline_must(fact_list(text)), (), text)

    def test_m5_an_allowance_cannot_be_trimmed(self):
        facts = fact_list("Dishwasher not installed; building allows adding one")
        self.assertIsNone(self.check("Co-op, dishwasher not installed", facts, dict(self.CONDO, type="Co-op"))[0])

    def test_m6_who_pays_cannot_be_trimmed(self):
        facts = fact_list("Building assessment ends December 2027, paid by seller")
        self.assertEqual(self.check("Condo, building assessment ends December 2027", facts, self.CONDO)[1],
                         "a fact trimmed")

    def test_m7_needs_substantial_renovation_is_a_condition(self):
        self.assertIn("repairs_needed", ls.headline_must(fact_list("Needs substantial renovation and improvement")))

    def test_m7_a_structural_fact_with_done_work_is_unclear(self):
        self.assertTrue(ls._structural_unclear(fact_list("Structural beam newly installed; brick repointing done")))

    def test_m7_the_listing_that_needs_renovation_is_skipped(self):
        facts = [{"text": "Needs substantial renovation and improvement", "kind": "issue"},
                 {"text": "Structural beam newly installed", "kind": "update"}]
        self.assertEqual(HeadlineReviewRows.pending(HeadlineReviewRows(), facts), [])

    def test_m9_a_thousands_comma_does_not_split_a_phrase(self):
        facts = fact_list("Deeded parking space costs extra $30,000")
        self.assertEqual(self.check("Parking space costs extra $30,000", facts, self.CONDO)[1], None)

    def test_m11_post_fire_district_is_not_fire(self):
        self.assertNotIn("fire_water", ls.headline_must(fact_list("Located in a post-fire historic district")))

    def test_m12_tenants_paying_utilities_is_not_occupancy(self):
        self.assertNotIn("occupancy", ls.headline_must(fact_list("Tenants pay gas, electricity and heat")))

    def test_m14_fire_rated_is_not_fire(self):
        self.assertNotIn("fire_water", ls.headline_must(fact_list("Fire-rated facade")))

    def test_m15_a_showing_instruction_is_not_headline_material(self):
        facts = fact_list("Tenants must not be disturbed", "Five units")
        self.assertIsNone(self.check("Tenants must not be disturbed", facts)[0])

    def test_m15_occupancy_only_in_a_showing_instruction_skips_the_listing(self):
        facts = fact_list("Tenants must not be disturbed")
        self.assertIn("occupancy", ls.headline_must(facts))
        self.assertFalse(ls._sayable(facts, self.HOUSE, ls.headline_must(facts)))

    def test_m16_taken_down_to_studs_is_gutted(self):
        self.assertIn("gut_shell", ls.headline_must(fact_list("Standalone house taken down to studs")))

    def test_m16_vacancy_cannot_lead_on_a_gutted_house(self):
        facts = [{"text": "Standalone house taken down to studs", "kind": "issue"},
                 {"text": "Four of seven units delivered vacant", "kind": "terms"}]
        self.assertEqual(self.check("Four of seven units delivered vacant", facts)[1], "must-not-miss term absent")

    def test_leased_parking_solar_office_and_option_are_not_occupancy(self):
        for text in ("Leased parking", "Solar panels are leased", "Leased solar panels", "Leasing office on site",
                     "Lease option available"):
            self.assertNotIn("occupancy", ls.headline_must(fact_list(text)), text)

    def test_tenants_paying_rent_is_still_occupancy(self):
        self.assertIn("occupancy", ls.headline_must(fact_list("Tenants pay $1,200")))

    def test_real_fire_damage_is_still_fire(self):
        self.assertIn("fire_water", ls.headline_must(fact_list("Fire damage in kitchen")))

    def test_about_kept_in_the_headline_is_not_trimmed(self):
        facts = fact_list("Sound inserts added, about $8K")
        self.assertEqual(self.check("Sound inserts, about $8K", facts)[1], None)

    def test_the_prompt_says_to_lead_with_what_changes_the_deal(self):
        self.assertIn("never lead with an appliance or amenity", ls.HEADLINE_INSTRUCTIONS)
        self.assertNotEqual(ls.HEADLINE_VERSION, "fact-headline-v1")


class HeadlineReviewRows(unittest.TestCase):
    """The rule-change round's review: a damaged, gutted or occupied home never gets a clean headline."""
    TEXT = "Sold as-is. Three units with a garage and a new roof in 2023, on a corner lot."
    HOME = {"_city": "chicago", "_places": [], "type": "Single Family"}

    def pending(self, facts, covered=()):
        home = dict(self.HOME, key="A", description=self.TEXT, date="2026-12-01")
        rec = {"hash": ls.text_hash(self.TEXT), "facts": facts, "promptVersion": ls.PROMPT_VERSION,
               "safetyNet": {"covered": list(covered), "missed": []}}
        return ls.headline_pending([home], {"A": rec})

    def test_structural_wording_with_done_work_in_the_same_fact_skips_the_listing(self):
        for text in ("Foundation cracks next to new addition", "Foundation work completed but settling continues",
                     "Foundation recently repaired, new cracks visible", "Structural beam newly installed",
                     "Sagging floor joists newly reinforced", "Structural beam replaced 2022",
                     "New roof, foundation cracks", "Sagging floors, new windows"):
            self.assertEqual(self.pending(fact_list(text, "Three units")), [], text)

    def test_sagging_floors_alone_are_structural(self):
        facts = fact_list("Sagging floors", "Three units")
        self.assertIn("structural", ls.headline_must(facts))
        self.assertEqual(len(self.pending(facts)), 1)

    def test_cracks_are_structural_in_a_headline(self):
        self.assertIn("structural", ls.headline_must(fact_list("Cracked foundation wall")))

    def test_structural_work_that_needs_doing_counts(self):
        self.assertIn("structural", ls.headline_must(fact_list("Structural work needs to be done")))

    def test_fire_rated_stairwell_with_fire_damage_still_counts(self):
        self.assertIn("fire_water", ls.headline_must(fact_list("Fire-rated stairwell, fire damage in unit")))

    def test_leased_to_tenants_still_counts(self):
        self.assertIn("occupancy", ls.headline_must(fact_list("Leased to tenants")))

    def test_a_problem_only_in_a_non_deal_fact_skips_the_listing(self):
        for text in ("Fire damage, see photos", "Water damage shown in photos", "Needs repairs, see photos",
                     "Gutted shell, photos of plans", "Tenant occupied, shown by appointment only",
                     "Tenants in place, do not disturb", "Sold as-is, no showings", "No interior showings"):
            facts = fact_list(text, "Three units")
            self.assertTrue(ls.headline_must(facts), text)
            self.assertEqual(self.pending(facts), [], text)
            self.assertIsNone(ls.check_headline_detail("Three units", facts, self.HOME, ls.headline_must(facts))[0], text)

    def test_a_covered_condition_no_fact_states_skips_the_listing(self):
        for text, term in (("Burned-out interior", "fire_water"), ("Roof caved in", "structural"),
                           ("Basement takes on water", "fire_water"), ("Interior stripped", "gut_shell")):
            self.assertEqual(self.pending(fact_list(text, "Three units"), covered=[term]), [], text)

    def test_version_bumped_for_the_stricter_rules(self):
        self.assertEqual(ls.HEADLINE_VERSION, "fact-headline-v6")


class HeadlineV5Rows(unittest.TestCase):
    """The v5 change: the owner's HOA note and the gaps parked after the second stress test, one scenario per test."""
    HOUSE = {"_city": "chicago", "_places": [], "type": "Single Family"}
    CONDO = {"_city": "chicago", "_places": [], "type": "Condo"}
    COOP = {"_city": "nyc", "_places": [], "type": "Co-op"}
    MULTI = {"_city": "san-francisco", "_places": [], "type": "Multi Family"}

    def check(self, h, facts, home=None):
        return ls.check_headline_detail(h, facts, home or self.HOUSE, ls.headline_must(facts))

    def assertWhy(self, h, facts, why, home=None):
        got = self.check(h, facts, home)
        self.assertEqual((got[0], got[1]), (None, why), h)

    def assertPasses(self, h, facts, home=None):
        self.assertEqual(self.check(h, facts, home), (h, None, []), h)

    # structural words the patterns missed
    def test_more_structural_words_are_must_terms(self):
        for text in ("Bowed basement wall", "Bowing rear wall", "Leaning rear wall", "Shifting foundation",
                     "Collapsed ceiling", "Joists need sistering"):
            facts = fact_list(text, "Three units")
            self.assertIn("structural", ls.headline_must(facts), text)
            self.assertWhy("Three units", facts, "must-not-miss term absent")

    def test_new_structural_word_beside_done_work_skips_the_listing(self):
        self.assertTrue(ls._structural_unclear(fact_list("Collapsed ceiling repaired")))
        self.assertTrue(ls._structural_unclear(fact_list("Bowed wall reinforced")))

    # repairs and fire wording
    def test_requires_full_renovation_is_repairs_needed(self):
        for text in ("Existing building requires full renovation", "Requires renovation", "Home requires major repairs"):
            self.assertIn("repairs_needed", ls.headline_must(fact_list(text)), text)

    def test_fire_sprinklers_are_not_fire(self):
        for text in ("Fire sprinklers throughout", "Fire sprinkler system", "Fire escapes on both sides",
                     "Fire alarms in every unit"):
            self.assertNotIn("fire_water", ls.headline_must(fact_list(text)), text)
        self.assertIn("fire_water", ls.headline_must(fact_list("Fire damage, sprinklers set off")))

    # a fact about one unit, tenant or part is not the whole property
    def test_a_unit_fact_cut_from_its_subject_is_rejected(self):
        facts = fact_list("Restaurant unit 4401: tenant pays $6,000 a month",
                          "Unit 4405: 3 bedrooms, tenant pays $2,000 a month", kind="terms")
        self.assertWhy("Tenant pays $6,000 a month", facts, "a part read as the whole", self.MULTI)

    def test_a_retail_building_cut_from_its_subject_is_rejected(self):
        facts = fact_list("237 retail building leased triple-net through May 2029", "Two units")
        self.assertWhy("Building leased triple-net through May 2029", facts, "a part read as the whole", self.MULTI)

    def test_a_feature_of_one_unit_is_not_the_buildings(self):
        self.assertWhy("New roof, two units", fact_list("New roof on rear unit", "Two units"),
                       "a part read as the whole", self.MULTI)

    def test_a_condo_or_co_op_unit_is_the_property(self):
        self.assertPasses("Renovated 2020", fact_list("Unit renovated 2020"), self.CONDO)
        self.assertPasses("Renovated 2020", fact_list("Apartment renovated 2020"), self.COOP)

    def test_the_part_kept_passes(self):
        self.assertPasses("Two units, new roof, rear unit", fact_list("New roof, rear unit", "Two units"), self.MULTI)
        self.assertWhy("Multi-unit building, new roof", fact_list("New roof on rear unit"), "a part read as the whole",
                       self.MULTI)

    # a second problem or sale term is never hidden
    def test_occupancy_survives_a_condition_term(self):
        facts = fact_list("Fire damage", "Tenant occupied", "Two units")
        self.assertWhy("Fire damage, two units", facts, "second term absent")
        self.assertPasses("Fire damage, tenant occupied", facts)

    def test_occupancy_survives_a_sale_term(self):
        facts = fact_list("Sold as-is", "Tenant in place", "Two units")
        self.assertWhy("Sold as-is, two units", facts, "second term absent")
        self.assertPasses("Sold as-is, tenant in place", facts)

    def test_must_be_sold_together_is_a_term_that_survives(self):
        facts = fact_list("Livable but needs cosmetic updating", "Must be sold together with the adjacent home")
        self.assertIn("sold_together", ls.headline_must(facts))
        self.assertWhy("Livable but needs cosmetic updating", facts, "second term absent")
        self.assertIn("sold_together", ls.headline_must(fact_list("Two buildings sold together on two parcels")))

    def test_an_unpermitted_addition_survives_needs_repairs(self):
        facts = fact_list("Needs repairs", "Unpermitted rear addition", "Two units")
        self.assertWhy("Needs repairs, two units", facts, "second term absent")
        self.assertPasses("Needs repairs, unpermitted rear addition", facts)

    # trivial leads
    def test_pets_and_furniture_never_lead(self):
        self.assertWhy("Pets allowed up to 75 lbs", fact_list("Pets allowed up to 75 lbs", "Two bedrooms"),
                       "a trivial lead", self.COOP)
        facts = fact_list("Furniture and art available to buy", "Indoor parking")
        self.assertWhy("Furniture and art available to buy", facts, "a trivial lead", self.CONDO)
        self.assertPasses("Indoor parking", facts, self.CONDO)

    def test_inclusions_never_stand_as_the_headline(self):
        facts = fact_list("Kitchen updated", "Heat and water included in HOA fee")
        for h in ("Water included in HOA fee", "Condo, water included in HOA fee"):
            self.assertWhy(h, facts, "a trivial lead", self.CONDO)

    def test_a_trivial_fact_may_follow(self):
        self.assertPasses("Indoor parking, pets allowed", fact_list("Indoor parking", "Pets allowed"), self.CONDO)

    # HOA: a small part of the headline
    def test_hoa_alone_is_rejected_when_more_is_known(self):
        facts = fact_list("Garage", "HOA $250 a month")
        self.assertWhy("HOA $250 a month", facts, "HOA alone", self.CONDO)
        self.assertWhy("Condo, HOA $250 a month", facts, "HOA alone", self.CONDO)
        self.assertPasses("Garage, HOA $250 a month", facts, self.CONDO)

    def test_hoa_as_the_only_fact_goes_with_the_home_word(self):
        facts = fact_list("HOA $250 a month")
        self.assertWhy("HOA $250 a month", facts, "HOA alone", self.CONDO)
        self.assertPasses("Condo, HOA $250 a month", facts, self.CONDO)

    def test_co_op_keeps_its_own_word(self):
        facts = fact_list("Maintenance $1,450 a month")
        self.assertWhy("Maintenance $1,450 a month", facts, "HOA alone", self.COOP)
        self.assertPasses("Co-op, maintenance $1,450 a month", facts, self.COOP)
        self.assertEqual(self.check("Co-op, HOA $1,450 a month", facts, self.COOP)[1], "added words")

    def test_hoa_as_a_modifier_beside_a_problem(self):
        self.assertPasses("HOA house, needs a new roof", fact_list("Needs a new roof", "HOA $250 a month"))

    def test_hoa_never_crowds_out_a_problem(self):
        facts = fact_list("Fire damage", "HOA $250 a month", "Garage")
        self.assertWhy("Garage, HOA $250 a month", facts, "must-not-miss term absent", self.CONDO)

    def test_an_assessment_or_common_charges_is_an_hoa_fact(self):
        for text in ("Special assessment $351 a month", "Common charges $900 a month", "Association fee $300"):
            self.assertWhy(text, fact_list(text, "Garage"), "HOA alone", self.CONDO)

    def test_the_prompt_carries_the_v5_rules(self):
        for words in ("HOA", "pets", "furniture", "unit", "sold together", "unpermitted"):
            self.assertIn(words, ls.HEADLINE_INSTRUCTIONS, words)
        for why in ("a part read as the whole", "second term absent", "a trivial lead", "HOA alone"):
            self.assertIn(why, ls.HEADLINE_PROBLEMS, why)


class HeadlineV6Rows(unittest.TestCase):
    """The v6 change: the gaps an independent judge found in the v5 sample (task 11, run 3: 150 written, 141 right,
    7 misleading, 2 wrong; 10 withheld, all needless). Each test is a real row of that sample, by its row number."""
    CONDO = {"_city": "chicago", "_places": [], "type": "Condo"}
    COOP = {"_city": "nyc", "_places": [], "type": "Co-op"}
    MULTI = {"_city": "nyc", "_places": [], "type": "Multi Family"}
    LOT = {"_city": "philadelphia", "_places": [], "type": "Land"}

    def check(self, h, facts, home):
        return ls.check_headline_detail(h, facts, home, ls.headline_must(facts))

    def assertWhy(self, h, facts, home, why):
        got = self.check(h, facts, home)
        self.assertEqual((got[0], got[1]), (None, why), h)

    def assertPasses(self, h, facts, home):
        self.assertEqual(self.check(h, facts, home), (h, None, []), h)

    # 1. the home word of a unit in a building (rows 3, 106, 2)
    def test_row_3_a_lettered_unit_is_not_a_row_house(self):
        home = {"_city": "philadelphia", "_places": [], "type": "Townhouse",
                "address": "840 N 15th St #B Philadelphia, PA 19130"}
        facts = fact_list("Association fee covers trash, electricity, water, insurance", kind="terms")
        self.assertEqual(ls.headline_home_word(home, facts), "unit")
        self.assertIsNone(self.check("Row house with association fee", facts, home)[0])
        self.assertEqual(json.loads(ls.headline_message([(home, facts, ())], ["ABCD"]))["listings"][0]["home"], "unit")

    def test_row_106_a_numbered_unit_is_not_a_house(self):
        home = {"_city": "san-francisco", "_places": [], "type": "Residential",
                "address": "130 Grand View Ave #2, San Francisco, CA 94114"}
        facts = fact_list("Garage parking included")
        self.assertEqual(self.check("House with garage parking", facts, home)[1], "added words")
        self.assertPasses("Unit with garage parking", facts, home)

    def test_row_2_condo_facts_make_it_a_condo(self):
        home = {"_city": "philadelphia", "_places": [], "type": "Townhouse",
                "address": "2001 00 Hamilton St #1516 Philadelphia, PA 19130"}
        facts = [{"text": "Studio unit on 15th floor, recently updated", "kind": "update"},
                 {"text": "Condo fees include hot water, insurance, security, trash", "kind": "terms"},
                 {"text": "Condo fees also cover exterior and lawn upkeep", "kind": "terms"},
                 {"text": "Pets allowed in building", "kind": "terms"}]
        self.assertEqual(ls.headline_home_word(home, facts), "condo")
        self.assertPasses("Condo, 15th floor, recently updated", facts, home)

    def test_a_whole_house_and_a_two_family_marker_keep_their_words(self):
        self.assertEqual(ls.headline_home_word({"type": "Townhouse", "address": "1641 Conlyn St"},
                                               fact_list("Finished basement")), "row house")
        self.assertEqual(ls.headline_home_word({"type": None, "address": "157-59 19th Ave #2Fam, Whitestone, NY"},
                                               fact_list("Two homes")), "home")
        self.assertEqual(ls.headline_home_word({"type": "Single Family", "address": "9 Test St"},
                                               fact_list("Co-op shares include parking")), "co-op")
        self.assertEqual(ls.headline_home_word({"type": "Single Family", "address": "9 Test St"},
                                               fact_list("No condo fees")), "house")

    # 2. a building-level fact read as what is for sale (rows 85, 97, 122, 133)
    def test_row_85_an_eight_unit_building_is_not_the_condo(self):
        facts = [{"text": "Whole-home technology system transfers with sale", "kind": "terms"},
                 {"text": "Eight-unit building", "kind": "terms"},
                 {"text": "One deeded space in attached heated garage included", "kind": "feature"},
                 {"text": "Floor area more than 3,400 sq ft", "kind": "feature"}]
        self.assertWhy("Eight-unit building, attached heated garage", facts, self.CONDO, "a part read as the whole")

    def test_row_97_a_six_unit_loft_building(self):
        facts = fact_list("HOA dues $673.90 a month", "Six-unit live/work loft building", kind="terms")
        self.assertWhy("Six-unit live/work loft building", facts, self.CONDO, "a part read as the whole")

    def test_row_122_a_building_converted_to_condominiums(self):
        facts = fact_list("Two-unit building converted to condominiums in 2012", "Spans four levels")
        self.assertWhy("Two-unit building converted to condominiums", facts, self.CONDO, "a part read as the whole")

    def test_row_44_the_building_named_as_such_still_passes(self):
        self.assertPasses("Condo, building has on-site parking",
                          fact_list("Pets allowed in building", "Building has on-site parking"), self.CONDO)

    def test_row_41_a_whole_building_typed_condo_with_no_unit_number_keeps_its_count(self):
        facts = [{"text": "Four apartments: three 3-bedroom, one 2-bedroom", "kind": "terms"},
                 {"text": "Commercial frontage on 2nd Avenue", "kind": "location"}]
        home = dict(self.CONDO, type="Condominium", address="300 E 6th St New York, NY 10003")
        self.assertPasses("Four apartments, commercial frontage", facts, home)
        self.assertWhy("Four apartments, commercial frontage", facts, dict(home, address="300 E 6th St #4"),
                       "a part read as the whole")

    def test_row_72_may_as_a_month_is_not_a_limit(self):
        facts = fact_list("New heating and cooling system, May 2026", "Two parking spaces included")
        self.assertPasses("New heating and cooling system", facts, self.CONDO)

    def test_row_133_one_unit_occupied_is_not_the_property(self):
        facts = [{"text": "One unit completely remodeled", "kind": "update"},
                 {"text": "Second unit occupied, providing rental income", "kind": "terms"},
                 {"text": "Other unit vacant when listed", "kind": "terms"},
                 {"text": "No HOA fees", "kind": "terms"}, {"text": "Two-car garage", "kind": "feature"}]
        self.assertWhy("Unit occupied, providing rental income", facts, self.MULTI, "a part read as the whole")
        self.assertPasses("Second unit occupied, providing rental income", facts, self.MULTI)

    # 3. a number cut from its limit (rows 37, 42)
    def test_row_37_an_assessment_keeps_its_end_date(self):
        facts = [{"text": "Kitchen and bathroom updated", "kind": "update"},
                 {"text": "Assessment $167.34 through October 2027", "kind": "terms"}]
        self.assertWhy("Kitchen and bathroom updated, assessment $167.34", facts, self.COOP, "a fact trimmed")

    def test_a_fee_keeps_its_period(self):
        facts = fact_list("Garage", "HOA $250 a month")
        self.assertWhy("Garage, HOA $250", facts, self.CONDO, "a fact trimmed")
        self.assertPasses("Garage, HOA $250 a month", facts, self.CONDO)

    def test_row_36_another_clause_of_a_fee_fact_is_not_its_limit(self):
        facts = [{"text": "Maintenance $1,945.08 monthly; total charges $2,350.64", "kind": "terms"},
                 {"text": "Subletting allowed after one year, with board approval", "kind": "terms"}]
        self.assertEqual(self.check("Co-op, maintenance $1,945.08 monthly", facts, self.COOP)[1], "HOA alone")

    def test_row_42_a_separate_things_price_is_not_headline_material(self):
        home = dict(self.CONDO, type="Condominium")
        facts = [{"text": "Separate accessory studio available for $850,000", "kind": "terms"},
                 {"text": "Private ground-floor staff room with full bath included", "kind": "feature"},
                 {"text": "Terraces and balconies total 1,210 square feet", "kind": "feature"}]
        self.assertIsNone(self.check("Separate accessory studio available for $850,000", facts, home)[0])
        sent = json.loads(ls.headline_message([(home, facts, ())], ["ABCD"]))["listings"][0]["facts"]
        self.assertNotIn("Separate accessory studio available for $850,000", sent)
        self.assertPasses("Deeded parking space costs extra $30,000",
                          fact_list("Deeded parking space costs extra $30,000"), self.CONDO)     # row 78, right

    # 4. a minor lead hiding tenants (row 27)
    def test_row_27_rents_paid_now_are_occupancy(self):
        facts = [{"text": "Unit 1: 1 bedroom, 1 bath, rent $1,100", "kind": "terms"},
                 {"text": "Unit 2: 1 bedroom, 1 bath, rent $1,000", "kind": "terms"},
                 {"text": "Each unit has a separate entrance", "kind": "feature"}]
        self.assertIn("rented", ls.headline_must(facts))
        self.assertIsNone(self.check("Each unit has a separate entrance", facts, self.MULTI)[0])
        self.assertNotIn("rented", ls.headline_must(fact_list("Parking available for rent", "Rentals are allowed")))

    def test_row_13_a_tenant_with_rent_still_passes(self):
        facts = [{"text": "Some photos are virtually staged", "kind": "issue"},
                 {"text": "Tenant in place; rent includes utilities and cable", "kind": "terms"},
                 {"text": "Internet service is separate from rent", "kind": "terms"}]
        self.assertPasses("Tenant in place, rent includes utilities", facts, self.CONDO)

    # 5. needless withholding (rows 16, 46, 55, 65, 79, 7, 109, 148, 36)
    def test_the_limits_fit_the_terms_the_judge_asked_for(self):
        self.assertEqual((ls.HEADLINE_WORDS, ls.HEADLINE_CHARS), (8, 48))

    def test_row_16_no_access_and_squatters_fit(self):
        facts = [{"text": "May be occupied by squatters", "kind": "issue"}, {"text": "Estate sale", "kind": "terms"},
                 {"text": "No access to the property", "kind": "terms"}]
        home = {"_city": "philadelphia", "_places": [], "type": "Townhouse"}
        self.assertPasses("No access, may be occupied by squatters", facts, home)
        self.assertWhy("No access, occupied by squatters", facts, home, "a fact trimmed")
        msg = json.loads(ls.headline_message([(home, facts, ls.headline_must(facts))], ["ABCD"]))["listings"][0]
        self.assertEqual(msg["must"][0], "No access to the property")      # the most serious first

    def test_row_55_sold_as_is_can_be_delivered_vacant_or_occupied(self):
        facts = fact_list("Sold as-is", "Can be delivered vacant or occupied", "Two-family, 19 feet wide", kind="terms")
        self.assertPasses("Sold as-is, can be delivered vacant or occupied", facts, self.MULTI)

    def test_row_46_another_clause_does_not_negate_occupancy(self):
        facts = [{"text": "Sold as-is, including any violations", "kind": "issue"},
                 {"text": "Cash offers only, with proof of funds", "kind": "terms"},
                 {"text": "Tenant occupied; no one presently paying rent", "kind": "terms"},
                 {"text": "Buyer responsible for evicting tenants", "kind": "terms"},
                 {"text": "Foreclosure; sale requires short sale", "kind": "terms"}]
        self.assertPasses("As-is with violations, tenant occupied", facts, self.MULTI)

    def test_row_65_a_minimum_lease_rule_is_not_occupancy(self):
        facts = [{"text": "Needs updates throughout", "kind": "issue"}, {"text": "Sold as-is", "kind": "terms"},
                 {"text": "No rental cap; 12-month minimum lease", "kind": "terms"},
                 {"text": "Pets allowed with no weight limit", "kind": "terms"},
                 {"text": "Assessments include heat, gas, water, cable, internet", "kind": "terms"},
                 {"text": "Parking available for rent", "kind": "feature"}]
        self.assertNotIn("occupancy", ls.headline_must(facts))
        self.assertPasses("Needs updates throughout, sold as-is", facts, self.CONDO)

    def test_row_79_parking_included_is_not_a_fees_inclusions(self):
        self.assertPasses("No parking included", fact_list("No parking included; parking available to rent"),
                          self.CONDO)

    def test_row_7_no_association_fees_is_not_an_hoa_fact(self):
        facts = fact_list("No association fees or restrictive covenants", "Lot is 14x60")
        self.assertPasses("No association fees or restrictive covenants", facts, self.LOT)

    def test_row_109_a_past_gut_renovation_is_not_todays_condition(self):
        facts = [{"text": "Taken down to the studs, renovated 2004-2006", "kind": "update"},
                 {"text": "Extra-wide lot", "kind": "location"}]
        self.assertEqual(ls.headline_must(facts), ())
        self.assertIn("gut_shell", ls.headline_must(fact_list("Standalone house taken down to studs")))

    def test_row_148_the_limit_kept_passes(self):
        facts = fact_list("No rental restriction; HOA approved", kind="terms")
        self.assertPasses("Condo, no rental restriction, HOA approved", facts, self.CONDO)

    def test_row_36_the_hoa_alone_reask_names_the_other_facts(self):
        facts = [{"text": "Maintenance $1,945.08 monthly; total charges $2,350.64", "kind": "terms"},
                 {"text": "Part-time residence (pied-a-terre) allowed", "kind": "terms"},
                 {"text": "Subletting allowed after one year, with board approval", "kind": "terms"}]
        got = self.check("Co-op, maintenance $1,945.08 monthly", facts, self.COOP)
        self.assertEqual(got[1], "HOA alone")
        problem = ls.headline_problem(got[1], got[2])
        self.assertIn("Subletting allowed after one year, with board approval", problem)
        self.assertNotIn("Do not use", problem)

    def test_an_empty_answer_with_must_facts_is_asked_again(self):
        facts = fact_list("Sold as-is", "Can be delivered vacant or occupied", kind="terms")
        must = ls.headline_must(facts)
        asker = FakeHeadlineAsker(lambda home, f, problem: "Sold as-is, can be delivered vacant or occupied"
                                  if problem else "")
        got = ls.headline([(self.MULTI, facts, must)], asker)
        self.assertEqual(got[0]["headline"], "Sold as-is, can be delivered vacant or occupied")
        self.assertIn("Can be delivered vacant or occupied", asker.calls[1][1][0])

    def test_an_empty_answer_without_must_facts_is_not_asked_again(self):
        asker = FakeHeadlineAsker(lambda home, f, problem: "")
        got = ls.headline([(self.CONDO, fact_list("Garage"), ())], asker)
        self.assertEqual((got[0]["why"], len(asker.calls)), ("empty", 1))

    # 6. the HOA said when there is room, never ahead of condition or sale terms
    def test_has_an_hoa_is_appended_when_it_fits(self):
        facts = fact_list("Kitchen updated", "Attached garage", "HOA dues include internet")
        self.assertEqual(ls.with_hoa("Kitchen updated, attached garage", facts, self.CONDO, ()),
                         "Kitchen updated, attached garage, has an HOA")
        self.assertPasses("Kitchen updated, attached garage, has an HOA", facts, self.CONDO)

    def test_the_amount_is_appended_when_it_fits(self):
        facts = fact_list("Kitchen updated", "HOA $175 a month")
        self.assertEqual(ls.with_hoa("Kitchen updated", facts, self.CONDO, ()), "Kitchen updated, HOA $175 a month")
        facts = fact_list("Bathroom renovated", "Maintenance $1,450 a month")
        self.assertEqual(ls.with_hoa("Bathroom renovated", facts, self.COOP, ()),
                         "Bathroom renovated, maintenance $1,450 a month")

    def test_after_a_problem_and_never_cut(self):
        facts = fact_list("Sold as-is", "HOA $175 a month")
        self.assertEqual(ls.with_hoa("Sold as-is", facts, self.CONDO, ls.headline_must(facts)),
                         "Sold as-is, HOA $175 a month")
        facts = fact_list("Kitchen and bathroom updated", "Assessment $167.34 through October 2027")
        self.assertEqual(ls.with_hoa("Kitchen and bathroom updated", facts, self.COOP, ()),
                         "Kitchen and bathroom updated")                       # too long whole, never cut

    def test_no_hoa_no_room_or_already_said_leaves_it(self):
        self.assertEqual(ls.with_hoa("Two-car garage", fact_list("Two-car garage", "No HOA"), self.CONDO, ()),
                         "Two-car garage")
        facts = fact_list("Remodeled kitchen", "Attached one-car garage", "HOA dues include internet")
        self.assertEqual(ls.with_hoa("Remodeled kitchen, attached one-car garage", facts, self.CONDO, ()),
                         "Remodeled kitchen, attached one-car garage")
        facts = fact_list("Deeded parking", "HOA $400 a month")
        self.assertEqual(ls.with_hoa("Deeded parking, HOA $400 a month", facts, self.CONDO, ()),
                         "Deeded parking, HOA $400 a month")

    def test_has_an_hoa_needs_an_hoa_fact(self):
        self.assertEqual(self.check("Garage, has an HOA", fact_list("Garage"), self.CONDO)[1], "added words")
        self.assertEqual(self.check("Bathroom renovated, has an HOA",
                                    fact_list("Bathroom renovated", "Maintenance $1,450 a month"), self.COOP)[1],
                         "added words")

    # carried over
    def test_cracked_tile_is_not_structural(self):
        self.assertNotIn("structural", ls.headline_must(fact_list("Cracked tile in hall bathroom")))
        self.assertIn("structural", ls.headline_must(fact_list("Cracked foundation wall")))

    def test_a_seller_paid_flip_tax_never_leads(self):
        facts = fact_list("Flip tax 2%, paid by seller", "Renovated 2019")
        self.assertWhy("Flip tax 2%, paid by seller", facts, self.COOP, "a trivial lead")
        self.assertPasses("Renovated 2019, flip tax 2%, paid by seller", facts, self.COOP)

    def test_the_prompt_carries_the_v6_rules(self):
        for words in ("8 words", "unit", "building", "through", "rent", "has an HOA"):
            self.assertIn(words, ls.HEADLINE_INSTRUCTIONS, words)


class HeadlineCarryOver(unittest.TestCase):
    """A HEADLINE_VERSION change keeps an older headline that passes every check of today's version by code (no
    call), restamped; only the rest is asked again."""
    TEXT = "Sold as-is. Three units with a garage and a new roof in 2023, on a corner lot."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.cache = Path(tmp.name), Path(tmp.name) / "store"
        (self.root / "nyc").mkdir()
        self.rows = [{"key": "1 TEST ST", "address": "1 Test St", "type": "Single Family"},
                     {"key": "2 TEST ST", "address": "840 N 15th St #B", "type": "Townhouse"},
                     {"key": "3 TEST ST", "address": "3 Test St", "type": "Single Family"},
                     {"key": "4 TEST ST", "address": "4 Test St", "type": "Condo"}]
        for i, r in enumerate(self.rows):
            r.update(url=f"https://example.test/{i}", date="2026-12-05", description=self.TEXT)
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": self.rows}))
        base = {"hash": ls.text_hash(self.TEXT), "promptVersion": ls.PROMPT_VERSION, "date": "2026-12-05",
                "safetyNet": {"covered": ["as_is"], "missed": []}}
        self.store = {
            "1 TEST ST": dict(base, facts=fact_list("Sold as-is", "Three units"), headline="Sold as-is, three units",
                              headlineVersion="fact-headline-v5"),
            "2 TEST ST": dict(base, safetyNet={"covered": [], "missed": []},
                              facts=fact_list("Association fee covers trash and water"),
                              headline="Row house with association fee", headlineVersion="fact-headline-v5"),
            "3 TEST ST": dict(base, facts=fact_list("Sold as-is", "Three units"), headlineVersion="fact-headline-v5"),
            "4 TEST ST": dict(base, safetyNet={"covered": [], "missed": []},
                              facts=fact_list("Kitchen updated", "Attached garage", "HOA dues include internet"),
                              headline="Kitchen updated, attached garage", headlineVersion="fact-headline-v5")}
        ls.save_store(self.cache, "nyc", self.store)

    def homes(self):
        return [dict(r, _city="nyc", _places=[]) for r in self.rows]

    def test_a_passing_older_headline_is_kept_and_restamped(self):
        results = json.loads(json.dumps(self.store))
        counts = ls.carry_headlines(self.homes(), results)
        self.assertEqual(counts, {"carried": 2, "failed": 1})
        self.assertEqual((results["1 TEST ST"]["headline"], results["1 TEST ST"]["headlineVersion"],
                          results["1 TEST ST"]["headlineCarried"]),
                         ("Sold as-is, three units", ls.HEADLINE_VERSION, "fact-headline-v5"))
        self.assertEqual(results["4 TEST ST"]["headline"], "Kitchen updated, attached garage, has an HOA")
        self.assertEqual(results["2 TEST ST"]["headlineVersion"], "fact-headline-v5")     # fails v6: asked again
        todo = ls.headline_pending(self.homes(), results)
        self.assertEqual(sorted(h["key"] for h, _, _ in todo), ["2 TEST ST", "3 TEST ST"])

    def test_a_run_asks_only_what_the_carry_over_left(self):
        be = FakeBackend(facts_from_text)
        be.headlines = lambda m: {"listings": [{"id": r["id"], "headline": ""} for r in m["listings"]]}
        r = ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW, log=lambda m: None)
        self.assertEqual(len(be.headline_messages[0]["listings"]), 2)     # then the empty must listing once more
        self.assertEqual((be.messages, r["headlineCarried"]), ([], 2))
        store = ls.load_store(self.cache, "nyc")
        self.assertEqual(store["1 TEST ST"]["headlineCarried"], "fact-headline-v5")
        self.assertNotIn("headline", store["2 TEST ST"])

    def test_off_nothing_is_carried(self):
        r = ls.summarise_city(self.root, "nyc", backend=FakeBackend(facts_from_text), cache_dir=self.cache, now=NOW,
                              log=lambda m: None, headlines=False)
        self.assertEqual(r["headlineCarried"], 0)
        self.assertEqual(ls.load_store(self.cache, "nyc")["1 TEST ST"]["headlineVersion"], "fact-headline-v5")


class HeadlineMust(unittest.TestCase):
    def test_must_names_problems_and_sale_terms_only(self):
        for name in ("as_is", "cash_only", "estate_sale", "distressed_sale", "tenant_occupied", "fire_water",
                     "structural", "gut_shell", "lien", "violation", "condemned", "no_access", "unpermitted", "court",
                     "repairs_needed", "unrenovated", "occupancy"):
            self.assertIn(name, ls.HEADLINE_MUST)
        for name in ("renovation", "corner", "zoning", "meters", "historic", "rents"):
            self.assertNotIn(name, ls.HEADLINE_MUST)

    def test_tenant_squatter_and_lease_occupancy_count(self):
        for text in ("Occupied by tenants", "Occupied by squatters", "Leases expire June 2027", "Delivered occupied",
                     "Tenants pay $1,200"):
            self.assertIn("occupancy", ls.headline_must(fact_list(text)), text)

    def test_owner_occupied_stays_neutral(self):
        for text in ("Owner occupied", "Owner-occupied", "Occupied by the owner"):
            self.assertEqual(ls.headline_must(fact_list(text)), (), text)

    def test_covered_terms_count(self):
        self.assertEqual(ls.headline_must(fact_list("Three units"), covered=["as_is", "corner"]), ("as_is",))


class HeadlinePending(unittest.TestCase):
    FACTS = HeadlineChecks.FACTS
    HOME = HeadlineChecks.HOME
    TEXT = "Sold as-is. Three units with a garage and a new roof in 2023, on a corner lot."

    def record(self, **kw):
        return {"hash": ls.text_hash(self.TEXT), "facts": self.FACTS, "promptVersion": ls.PROMPT_VERSION,
                "date": "2026-12-01", "safetyNet": {"covered": ["as_is", "corner"], "missed": []}, **kw}

    def homes(self, *pairs):
        return [dict(self.HOME, key=k, description=self.TEXT, date=d) for k, d in pairs]

    def test_newest_first_and_tried_version_skipped(self):
        homes = self.homes(("A", "2026-12-01"), ("B", "2026-12-05"), ("C", "2026-12-03"), ("D", "2026-12-04"))
        results = {"A": self.record(), "B": self.record(headlineVersion=ls.HEADLINE_VERSION, headline="Garage"),
                   "C": self.record(headlineVersion="fact-headline-v0"), "D": self.record(facts=[])}
        todo = ls.headline_pending(homes, results)
        self.assertEqual([h["key"] for h, _, _ in todo], ["C", "A"])
        self.assertEqual(todo[0][2], ("as_is",))                               # covered problems only, not "corner"

    def test_headline_for_stays_when_the_description_changes(self):
        home = self.homes(("B", "2026-12-05"))[0]
        results = {"B": self.record(headlineVersion=ls.HEADLINE_VERSION, headline="Garage")}
        self.assertEqual(ls.headline_for(results, home), "Garage")
        self.assertEqual(ls.headline_for(results, dict(home, description="Changed text, now with a pool.")), "Garage")

    def test_older_than_the_window_is_not_asked(self):
        homes = self.homes(("A", "2026-12-01"), ("C", "2026-12-03"))
        results = {"A": self.record(), "C": self.record()}
        self.assertEqual([h["key"] for h, _, _ in ls.headline_pending(homes, results, today=date(2027, 1, 2))], ["C"])

    def test_a_listing_without_a_list_date_is_queued_like_the_summary_pass(self):
        home = dict(self.HOME, key="A", description=self.TEXT)
        self.assertEqual(len(ls.headline_pending([home], {"A": self.record()}, today=date(2027, 1, 2))), 1)

    def test_a_missed_problem_term_skips_the_listing(self):
        results = {"A": self.record(facts=fact_list("Three units"), safetyNet={"covered": [], "missed": ["as_is"]})}
        self.assertEqual(ls.headline_pending(self.homes(("A", "2026-12-01")), results), [])

    def test_a_must_fact_past_the_fact_cap_skips_the_listing(self):
        facts = [{"text": f"Fee {i} is ${i}0", "kind": "terms"} for i in range(1, 7)] + fact_list("Sold as-is")
        results = {"A": self.record(facts=facts, safetyNet={"covered": [], "missed": []})}
        self.assertEqual(ls.headline_pending(self.homes(("A", "2026-12-01")), results), [])

    def test_a_must_fact_naming_a_place_skips_the_listing(self):
        facts = fact_list("Sold as-is in Germantown", "Three units")
        results = {"A": self.record(facts=facts, safetyNet={"covered": [], "missed": []})}
        self.assertEqual(ls.headline_pending(self.homes(("A", "2026-12-01")), results), [])

    def test_a_covered_term_no_fact_states_skips_the_listing(self):
        results = {"A": self.record(facts=fact_list("Three units"), safetyNet={"covered": ["as_is"], "missed": []})}
        self.assertEqual(ls.headline_pending(self.homes(("A", "2026-12-01")), results), [])


class HeadlineRun4Rows(unittest.TestCase):
    """The judge's rule fixes from the v6 sample (task 11, run 4), each a real row by its number."""
    HOME = {"_city": "chicago", "_places": [], "type": "Condo"}

    def test_row_159_low_is_a_value_judgement(self):
        facts = fact_list("Updated heating and cooling", "Low assessments", kind="update")
        got = ls.check_headline_detail("Updated heating and cooling, low assessments", facts, self.HOME)
        self.assertEqual(got[1], "opinion, advice or people")
        for h in ("Low taxes", "Low fees"):
            self.assertEqual(ls.check_headline_detail(h, fact_list(h, kind="terms"), self.HOME)[1],
                             "opinion, advice or people", h)
        for h in ("Low-rise building with garage", "New low-flow toilets", "Low-E windows installed"):
            self.assertIsNotNone(ls.check_headline_detail(h, fact_list(h, kind="update"), self.HOME)[0], h)

    def test_row_66_smoke_and_carbon_monoxide_detectors_are_not_smoke_damage(self):
        for t in ("New smoke and carbon monoxide detectors", "Smoke & CO alarms installed", "Smoke/CO detectors"):
            self.assertFalse(ls._states("fire_water", t), t)
            self.assertFalse(ls.MUST_TERMS["fire_water"].search(t), t)
        self.assertEqual(ls.headline_must(fact_list("New smoke and carbon monoxide detectors", kind="update")), ())
        self.assertTrue(ls._states("fire_water", "Smoke damage in the kitchen"))

    def test_row_229_an_open_fire_is_not_fire_damage(self):
        for t in ("Chestnuts roasting on an open fire", "Living room with fire(place)", "Wood-burning fire (place) in den"):
            self.assertFalse(ls._states("fire_water", t), t)
            self.assertFalse(ls.MUST_TERMS["fire_water"].search(t), t)
        self.assertTrue(ls._states("fire_water", "Fire damage in the rear bedroom"))

    def test_row_229_a_stored_safety_net_miss_the_headline_terms_do_not_find_is_not_held_back(self):
        text = "Three kitchens and extra rooms. Chestnuts roasting on the open fire."
        home = {"_city": "alameda", "_places": [], "type": "Single Family", "description": text}
        record = {"facts": fact_list("Three kitchens and extra rooms", kind="feature"),
                  "safetyNet": {"covered": [], "missed": ["fire_water"]}}
        self.assertIsNone(ls._headline_need(home, record)[0])
        burnt = dict(home, description="Three kitchens and extra rooms. Fire in the rear bedroom last year.")
        self.assertEqual(ls._headline_need(burnt, record)[0], "problem not in facts")


class HeadlineAsking(unittest.TestCase):
    FACTS = HeadlineChecks.FACTS
    HOME = HeadlineChecks.HOME

    def test_message_has_no_description(self):
        home = dict(self.HOME, description="Sold strictly as-is. Stunning home, three units, a SECRET WORD here.")
        msg = json.loads(ls.headline_message([(home, self.FACTS, ("as_is",))], ["ABCD"], {"ABCD": "It was a sentence."}))
        self.assertEqual(msg, {"listings": [{"id": "ABCD", "home": "row house", "must": ["Sold as-is"],
                                             "problem": "It was a sentence.",
                                             "facts": ["Sold as-is", "New roof 2023", "Three units", "Garage"]}]})
        self.assertNotIn("SECRET", json.dumps(msg))

    def test_message_without_must(self):
        self.assertNotIn("must", json.loads(ls.headline_message([(self.HOME, self.FACTS, ())], ["ABCD"]))["listings"][0])

    def test_reask_once_then_dropped(self):
        asker = FakeHeadlineAsker(lambda home, facts, problem: "A charming home.")
        got = ls.headline([(self.HOME, self.FACTS, ())], asker)
        self.assertEqual((got[0]["headline"], got[0]["why"], len(got[0]["raw"])), (None, "a sentence", 2))
        self.assertTrue(asker.calls[1][1][0].startswith("It was a sentence"))

    def test_must_missed_twice_is_dropped(self):
        asker = FakeHeadlineAsker(lambda home, facts, problem: "Three units" if problem else "Three units, garage")
        got = ls.headline([(self.HOME, self.FACTS, ("as_is",))], asker)
        self.assertEqual((got[0]["headline"], got[0]["why"]), (None, "must-not-miss term absent"))

    def test_reask_that_passes_is_kept(self):
        asker = FakeHeadlineAsker(lambda home, facts, problem: "Three units, sold as-is" if problem else "Three units")
        got = ls.headline([(self.HOME, self.FACTS, ("as_is",))], asker)
        self.assertEqual((got[0]["headline"], got[0]["raw"]), ("Three units, sold as-is", ["Three units", "Three units, sold as-is"]))

    def test_no_reask_left_counts_as_unanswered(self):
        asker = FakeHeadlineAsker(lambda home, facts, problem: None if problem else "Three units")
        got = ls.headline([(self.HOME, self.FACTS, ("as_is",))], asker)
        self.assertEqual((got[0]["headline"], got[0]["why"]), (None, "unanswered"))   # not marked: tried next run


class HeadlineRun(unittest.TestCase):
    TEXT = HeadlinePending.TEXT

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.cache = Path(tmp.name), Path(tmp.name) / "store"
        self.rows = [{"key": f"{i} TEST ST", "url": f"https://example.test/{i}", "address": f"{i} Test St",
                      "date": f"2026-12-{i + 1:02d}", "description": self.TEXT} for i in range(10)]
        (self.root / "nyc").mkdir()
        self.write_rows()
        ls.save_store(self.cache, "nyc", {r["key"]: HeadlinePending.record(HeadlinePending(), date=r["date"],
                                                                           rewriteVersion=ls.REWRITE_VERSION)
                                          for r in self.rows})

    def write_rows(self):
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": self.rows}))

    def backend(self):
        be = FakeBackend(facts_from_text)
        be.headlines = lambda m: {"listings": [{"id": r["id"], "headline": "Three units, sold as-is"} for r in m["listings"]]}
        return be

    def run_city(self, be, **kw):
        return ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW, log=lambda m: None, **kw)

    def test_the_pass_is_on_by_default(self):
        self.assertTrue(ls.HEADLINE_PASS)

    def test_the_pass_switched_off_writes_nothing(self):
        be = self.backend()
        r = self.run_city(be, headlines=False)
        self.assertEqual((getattr(be, "headline_messages", []), r["headlined"]), ([], 0))
        self.assertFalse(any("headlineVersion" in v for v in ls.load_store(self.cache, "nyc").values()))

    def test_dry_run_counts_while_off(self):
        with mock.patch.object(ls, "HEADLINE_MAX", 3):
            r = self.run_city(None, dry_run=True)
        self.assertEqual(r["headlinePlanned"], 3)

    def test_cap_newest_first(self):
        be = self.backend()
        with mock.patch.object(ls, "HEADLINE_MAX", 3):
            r = self.run_city(be, headlines=True)
        self.assertEqual(sum(len(m["listings"]) for m in be.headline_messages), 3)
        self.assertEqual((r["headlinePlanned"], r["headlined"], r["headlineFailed"]), (3, 3, {}))
        store = ls.load_store(self.cache, "nyc")
        done = sorted(k for k, v in store.items() if v.get("headlineVersion") == ls.HEADLINE_VERSION)
        self.assertEqual(done, ["7 TEST ST", "8 TEST ST", "9 TEST ST"])
        self.assertEqual(store["9 TEST ST"]["headline"], "Three units, sold as-is")

    def test_headline_calls_have_their_own_ledger_task(self):
        with mock.patch.object(ls, "HEADLINE_MAX", 3):
            self.run_city(self.backend(), headlines=True)
        tasks = [json.loads(x)["task"] for x in (self.cache / "usage-ledger.jsonl").read_text().splitlines()]
        self.assertEqual(tasks, ["headline"])

    def test_the_command_flag_turns_the_pass_on(self):
        be = self.backend()
        with mock.patch.object(ls, "HEADLINE_MAX", 2), contextlib.redirect_stdout(io.StringIO()):
            main_at_now(["--output", str(self.root), "--cache-dir", str(self.cache), "--city", "nyc", "--headlines"],
                        make_backend=lambda **kw: be)
        self.assertEqual(sum(len(m["listings"]) for m in be.headline_messages), 2)

    def test_a_description_change_clears_the_headline(self):
        with mock.patch.object(ls, "HEADLINE_MAX", 1):
            self.run_city(self.backend(), headlines=True)
        self.rows[9]["description"] = self.TEXT + " New windows."
        self.write_rows()
        self.run_city(FakeBackend(facts_from_text), headlines=False)
        rec = ls.load_store(self.cache, "nyc")["9 TEST ST"]
        self.assertFalse({"headline", "headlineVersion"} & set(rec))


class CombinedHeadline(unittest.TestCase):
    """One call for new listings: the facts call also asks for the headline, checked by the headline pass's own
    checks against the facts that passed in that same answer; a failed or missing one falls to the separate pass."""
    TEXT = "Two-car garage off the alley. Three bedrooms upstairs and a small yard."
    SUMMARY = "A home with a two-car garage."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.cache = Path(tmp.name), Path(tmp.name) / "store"
        (self.root / "nyc").mkdir()
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": [
            {"key": "1 TEST ST", "url": "https://example.test/1", "address": "1 Test St", "date": "2026-12-05",
             "type": "Single Family", "description": self.TEXT}]}))

    def backend(self, facts, headline=None, separate=""):
        """Facts call answers ``facts`` ([(fact, quote, kind)]) and, when given, ``headline``; the separate pass
        answers ``separate``."""
        def answer(msg):
            rows = []
            for r in msg["listings"]:
                row = {"id": r["id"], "facts": [item(f, q, k) for f, q, k in facts], "summary": self.SUMMARY}
                if headline is not None:
                    row["headline"] = headline
                rows.append(row)
            return {"listings": rows}
        be = FakeBackend(answer)
        be.headlines = lambda m: {"listings": [{"id": r["id"], "headline": separate} for r in m["listings"]]}
        return be

    def run_city(self, be, **kw):
        return ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW, log=lambda m: None, **kw)

    def record(self):
        return ls.load_store(self.cache, "nyc")["1 TEST ST"]

    def test_a_combined_headline_that_passes_is_kept_with_no_extra_call(self):
        be = self.backend([("Two-car garage", "Two-car garage", "feature")], headline="Two-car garage")
        r = self.run_city(be)
        rec = self.record()
        self.assertEqual((rec["headline"], rec["headlineVersion"], rec["headlineFrom"]),
                         ("Two-car garage", ls.HEADLINE_VERSION, "facts"))
        self.assertEqual((len(be.messages), be.combined, getattr(be, "headline_messages", [])), (1, [True], []))
        self.assertEqual(be.messages[0]["listings"][0]["home"], "house")
        self.assertEqual((r["headlined"], r["headlinedCombined"], r["headlinePlanned"]), (0, 1, 0))

    def test_a_headline_citing_a_rejected_fact_is_dropped_and_the_facts_kept(self):
        be = self.backend([("Two-car garage", "Two-car garage", "feature"),
                           ("Finished basement", "finished basement", "feature")],      # quote not in the text
                          headline="Two-car garage, finished basement", separate="Two-car garage")
        self.run_city(be)
        rec = self.record()
        self.assertEqual(rec["facts"], [{"text": "Two-car garage", "kind": "feature"}])
        self.assertEqual(len(be.headline_messages), 1)                 # fell to the separate pass
        self.assertEqual((rec["headline"], rec.get("headlineFrom")), ("Two-car garage", None))

    def test_a_missing_or_empty_headline_falls_to_the_separate_pass(self):
        for headline in (None, ""):
            with self.subTest(headline=headline):
                ls.save_store(self.cache, "nyc", {})
                be = self.backend([("Two-car garage", "Two-car garage", "feature")], headline=headline,
                                  separate="Two-car garage")
                self.run_city(be)
                self.assertEqual(len(be.headline_messages), 1)
                self.assertEqual(self.record()["headline"], "Two-car garage")

    def test_the_separate_pass_cap_does_not_hold_back_a_combined_headline(self):
        be = self.backend([("Two-car garage", "Two-car garage", "feature")], headline="Two-car garage")
        with mock.patch.object(ls, "HEADLINE_MAX", 0):
            self.run_city(be)
        self.assertEqual(self.record()["headline"], "Two-car garage")

    def test_with_headlines_off_the_facts_call_is_as_before(self):
        be = self.backend([("Two-car garage", "Two-car garage", "feature")], headline="Two-car garage")
        self.run_city(be, headlines=False)
        self.assertEqual(be.combined, [False])
        self.assertNotIn("home", be.messages[0]["listings"][0])
        self.assertFalse({"headline", "headlineVersion"} & set(self.record()))

    def test_existing_records_are_not_asked_again_for_their_facts(self):
        ls.save_store(self.cache, "nyc", {"1 TEST ST": {
            "hash": ls.text_hash(self.TEXT), "facts": [{"text": "Two-car garage", "kind": "feature"}],
            "promptVersion": ls.PROMPT_VERSION, "date": "2026-12-05", "safetyNet": {"covered": [], "missed": []}}})
        be = self.backend([], separate="Two-car garage")
        r = self.run_city(be)
        self.assertEqual((be.messages, r["planned"], r["versionWaiting"]), ([], 0, 0))
        self.assertEqual(len(be.headline_messages), 1)
        self.assertEqual(self.record()["headline"], "Two-car garage")

    def test_the_facts_prompt_and_its_version_are_unchanged(self):
        self.assertEqual(ls.PROMPT_VERSION, "listing-facts-v13")
        self.assertTrue(ls.COMBINED_INSTRUCTIONS.startswith(ls.INSTRUCTIONS))
        item_schema = ls.COMBINED_SCHEMA["properties"]["listings"]["items"]
        self.assertEqual({k: v for k, v in item_schema["properties"].items() if k != "headline"},
                         ls.SCHEMA["properties"]["listings"]["items"]["properties"])
        self.assertIn("headline", item_schema["required"])

    def test_combined_headline_uses_the_same_checks_against_that_answers_facts(self):
        home = {"type": "Single Family", "_city": "nyc", "_places": []}
        rec = {"facts": fact_list("Sold as-is", "Two-car garage"), "safetyNet": {"covered": ["as_is"], "missed": []}}
        own = fact_list("Two-car garage")                       # the as-is fact came from the other answer
        self.assertEqual(ls.combined_headline(home, rec, [("Sold as-is, two-car garage", own)])[0], None)
        self.assertEqual(ls.combined_headline(home, rec, [("Two-car garage", own)]),
                         (None, "must-not-miss term absent"))
        self.assertEqual(ls.combined_headline(home, rec, [("Sold as-is, two-car garage", rec["facts"])]),
                         ("Sold as-is, two-car garage", None))
        held = dict(rec, safetyNet={"covered": [], "missed": ["as_is"]})
        self.assertEqual(ls.combined_headline(home, held, [("Sold as-is, two-car garage", rec["facts"])]),
                         (None, "held back"))


class ReadOnce(unittest.TestCase):
    """A listing that has been read is not read again because its text changed (owner, 2026-12-15): a blurb that
    changes every day, a harvest without page texts, another publisher's copy. One upgrade: a record from a blurb alone
    (or one that kept no fact) is read once more when the home's page text comes; the card keeps showing the old
    record until the new one is complete, and a re-read that keeps no fact leaves the old record."""
    BLURB = "Listed for 3 days at $250,000: a two-car garage and a deck."
    PAGE = "A brick row home with a two-car garage, a deck and a finished basement, close to the park."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.cache = Path(tmp.name), Path(tmp.name) / "store"
        (self.root / "nyc").mkdir()
        self.harvest(summary=self.BLURB)

    def harvest(self, description="", summary=""):
        row = {"key": "1 TEST ST", "url": "https://example.test/1", "address": "1 Test St", "date": "2026-12-05",
               "type": "Single Family", "description": description, "summary": summary}
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": [row]}))
        return row

    def backend(self, summary="A home with a two-car garage.", headline=None, separate="", facts=True):
        def answer(msg):
            rows = [{"id": r["id"], "facts": [item("Two-car garage", "two-car garage")] if facts else [],
                     "summary": summary if facts else ""} for r in msg["listings"]]
            for row in rows:
                if headline is not None:
                    row["headline"] = headline
            return {"listings": rows}
        be = FakeBackend(answer)
        be.headlines = lambda m: {"listings": [{"id": r["id"], "headline": separate} for r in m["listings"]]}
        return be

    def run_city(self, be, **kw):
        # after FULL_TEXT_SINCE: a record without ``fullText`` was made from a blurb
        return ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW + timedelta(days=8),
                                 log=lambda m: None, **kw)

    def store(self):
        return ls.load_store(self.cache, "nyc")

    def test_a_blurb_that_changes_every_day_is_read_once(self):
        self.run_city(self.backend(headline="Two-car garage"))
        rec = self.store()["1 TEST ST"]
        self.assertNotIn("fullText", rec)
        for days in (4, 5, 6):
            row = self.harvest(summary=self.BLURB.replace("3 days", f"{days} days"))
            be = self.backend()
            r = self.run_city(be)
            self.assertEqual((be.messages, r["planned"], r["keptChanged"]), ([], 0, 1))
            self.assertEqual(self.store()["1 TEST ST"], rec)
            self.assertEqual(ls.headline_for(self.store(), row), "Two-car garage")
            self.assertFalse(ls.read_due(self.store(), row))

    def test_page_text_upgrades_a_blurb_record_once_and_the_old_one_shows_until_done(self):
        self.run_city(self.backend(headline="Two-car garage"))
        row = self.harvest(description=self.PAGE, summary=self.BLURB)
        self.assertTrue(ls.read_due(self.store(), row))
        # the facts call reads the page text; its headline fails and the cap leaves none for the owed one
        r = self.run_city(self.backend(summary="A brick home with a two-car garage.", headline=""), max_calls=1)
        self.assertEqual((r["summarised"], r["upgradeAsked"]), (1, 1))
        rec = self.store()["1 TEST ST"]
        self.assertEqual((rec["fullText"], rec["upgraded"], rec["fullChars"]), (True, True, len(self.PAGE)))
        self.assertEqual((ls.card_summary_for(self.store(), row), ls.headline_for(self.store(), row)),
                         ("A home with a two-car garage.", "Two-car garage"))        # the old record, until done
        self.assertFalse(ls.read_due(self.store(), row))
        # the next run writes the headline: the new record shows, and the old one is gone
        be = self.backend(separate="Two-car garage")
        self.run_city(be)
        self.assertEqual((be.messages, len(be.headline_messages)), ([], 1))
        rec = self.store()["1 TEST ST"]
        self.assertNotIn("prior", rec)
        self.assertEqual((ls.card_summary_for(self.store(), row), ls.headline_for(self.store(), row)),
                         ("A brick home with a two-car garage.", "Two-car garage"))
        self.assertEqual(rec["headlineVersion"], ls.HEADLINE_VERSION)
        # never again: another page text, a blurb only, or nothing
        for desc, blurb in ((self.PAGE + " New windows in 2024, and a much longer text." * 3, ""), ("", self.BLURB),
                            ("", "")):
            be = self.backend()
            self.harvest(description=desc, summary=blurb)
            self.assertEqual((self.run_city(be)["planned"], be.messages), (0, []))
            self.assertEqual(self.store()["1 TEST ST"], rec)

    def test_an_upgrade_that_keeps_no_fact_leaves_the_old_record(self):
        self.run_city(self.backend(headline="Two-car garage"))
        old = self.store()["1 TEST ST"]
        self.harvest(description=self.PAGE, summary=self.BLURB)
        r = self.run_city(self.backend(facts=False))
        self.assertEqual((r["upgradeAsked"], r["keptOld"]), (1, 1))
        self.assertEqual(self.store()["1 TEST ST"], dict(old, upgraded=True))
        be = self.backend()
        self.assertEqual((self.run_city(be)["planned"], be.messages), (0, []))

    def upgraded_with_prior(self, city="nyc", date_=None, prior=None):
        """A blurb record replaced by an upgrade read whose headline is not decided yet: the old one kept as prior."""
        (self.root / city).mkdir(exist_ok=True)
        row = dict(self.harvest(description=self.PAGE, summary=self.BLURB), **({"date": date_} if date_ else {}))
        (self.root / city / "listings.json").write_text(json.dumps({"rows": [row]}))
        own = ls.own_text(row)
        old = {"hash": ls.text_hash(self.BLURB), "facts": [{"text": "Two-car garage", "kind": "feature"}],
               "summary": "A home with a two-car garage.", "promptVersion": ls.PROMPT_VERSION,
               "at": "2026-12-10T00:00:00+00:00", "date": row["date"], "url": row["url"],
               "safetyNet": {"covered": [], "missed": []}, **(prior or {})}
        new = dict(old, hash=ls.text_hash(ls.description_of(row)), fullText=True, fullHash=ls.text_hash(own),
                   fullChars=len(own), summary="A brick home with a two-car garage.", upgraded=True, prior=old,
                   url=row["url"], source="Example")
        ls.save_store(self.cache, city, {"1 TEST ST": new})
        return row

    def test_a_prior_from_a_withheld_source_is_dropped(self):
        from engine.listing_sources import publishing
        row = self.upgraded_with_prior(prior={"url": "https://treg.com/listing/1", "source": "TREG"})
        with mock.patch.object(publishing, "OVERRIDE", True), \
                mock.patch.dict(publishing.SWITCH, {"treg": {"nyc": publishing.LOCAL}}):
            self.run_city(self.backend(), headlines=False, max_calls=0)
        rec = self.store()["1 TEST ST"]
        self.assertNotIn("prior", rec)
        self.assertEqual(ls.card_summary_for(self.store(), row), "A brick home with a two-car garage.")

    def test_a_prior_is_dropped_once_the_listing_is_past_the_headline_window(self):
        old_date = str((NOW + timedelta(days=8) - timedelta(days=ls.HEADLINE_DAYS + 5)).date())
        self.upgraded_with_prior("philadelphia", old_date)
        ls.summarise_city(self.root, "philadelphia", backend=self.backend(), cache_dir=self.cache,
                          now=NOW + timedelta(days=8), log=lambda m: None, max_calls=0)
        self.assertNotIn("prior", ls.load_store(self.cache, "philadelphia")["1 TEST ST"])

    def test_the_problem_re_ask_mark_survives_an_upgrade(self):
        self.run_city(self.backend(headline="Two-car garage"))
        store = self.store()
        store["1 TEST ST"]["problemReask"] = True
        ls.save_store(self.cache, "nyc", store)
        self.harvest(description=self.PAGE, summary=self.BLURB)
        self.assertEqual(self.run_city(self.backend(headline="Two-car garage"))["upgradeAsked"], 1)
        rec = self.store()["1 TEST ST"]
        self.assertEqual((rec["upgraded"], rec["problemReask"]), (True, True))

    def test_a_page_record_is_locked_whatever_the_harvest_holds(self):
        self.harvest(description=self.PAGE)
        self.run_city(self.backend(headline="Two-car garage"))
        rec = self.store()["1 TEST ST"]
        for desc, blurb in (("", ""), ("", self.BLURB), (self.PAGE.replace("brick", "stone"), self.BLURB),
                            ("Another publisher's longer copy: " + self.PAGE * 2, "")):
            be = self.backend()
            row = self.harvest(description=desc, summary=blurb)
            r = self.run_city(be)
            self.assertEqual((be.messages, r["planned"], r["versionWaiting"]), ([], 0, 0))
            self.assertEqual(self.store()["1 TEST ST"], rec)
            self.assertEqual(ls.card_summary_for(self.store(), row), "A home with a two-car garage.")
            self.assertFalse(ls.read_due(self.store(), row))

    def test_a_version_change_rechecks_only_while_the_text_is_the_same(self):
        self.harvest(description=self.PAGE)
        self.run_city(self.backend(headline="Two-car garage"))
        doc = json.loads(ls.store_path(self.cache, "nyc").read_text())
        doc["results"]["1 TEST ST"]["promptVersion"] = "listing-facts-v1"
        ls.store_path(self.cache, "nyc").write_text(json.dumps(doc))
        row = self.harvest(description=self.PAGE + " Changed since.")
        with mock.patch.object(ls, "REASK_VERSIONS", frozenset({"listing-facts-v1"})):
            self.assertFalse(ls.read_due(self.store(), row))
            be = self.backend()
            r = self.run_city(be)
            self.assertEqual((be.messages, r["versionWaiting"]), ([], 0))
            row = self.harvest(description=self.PAGE)         # the text it was made from: asked again, as before
            self.assertTrue(ls.read_due(self.store(), row))
            # a version re-ask that keeps no fact leaves the old record, and is not made again for this version
            r = self.run_city(self.backend(facts=False))
            self.assertEqual((r["versionAsked"], r["keptOld"]), (1, 1))
            rec = self.store()["1 TEST ST"]
            self.assertEqual((rec["versionTried"], rec["summary"]),
                             (ls.PROMPT_VERSION, "A home with a two-car garage."))
            self.assertFalse(ls.read_due(self.store(), row))

    def test_a_no_fact_page_record_is_read_again_once_for_a_much_longer_page_text(self):
        short = "A row home close to the park, sold by its long-time owner."
        self.harvest(description=short)
        self.run_city(self.backend(facts=False))
        self.assertEqual(self.store()["1 TEST ST"]["facts"], [])
        row = self.harvest(description=short + " Freshly painted.")     # not 1.5 times as long: kept
        self.assertFalse(ls.read_due(self.store(), row))
        row = self.harvest(description=short + " " + self.PAGE)
        self.assertTrue(ls.read_due(self.store(), row))
        self.run_city(self.backend(headline="Two-car garage"))
        self.assertTrue(self.store()["1 TEST ST"]["upgraded"])
        row = self.harvest(description=(short + " " + self.PAGE) * 3)
        self.assertFalse(ls.read_due(self.store(), row))

    def test_records_from_before_the_full_text_mark(self):
        row = self.harvest(description=self.PAGE, summary=self.BLURB)
        legacy = {"hash": ls.text_hash("an older text of this listing"), "promptVersion": ls.PROMPT_VERSION,
                  "at": "2026-12-07T20:13:54+00:00", "date": "2026-12-05", "safetyNet": {"covered": [], "missed": []}}
        with_facts = dict(legacy, facts=[{"text": "Two-car garage", "kind": "feature"}])
        self.assertFalse(ls.read_due({"1 TEST ST": with_facts}, row))      # counted as made from page text: locked
        self.assertTrue(ls.read_due({"1 TEST ST": dict(legacy, facts=[])}, row))   # no fact, length unknown: once
        later = dict(with_facts, at="2026-12-09T10:00:00+00:00")         # after the mark, no fullText: a blurb's
        self.assertTrue(ls.read_due({"1 TEST ST": later}, row))
        self.assertFalse(ls.read_due({"1 TEST ST": dict(later, upgraded=True)}, row))

    def test_a_timed_run_headlines_what_it_read(self):
        rows = [{"key": f"{i} TEST ST", "url": f"https://example.test/{i}", "address": f"{i} Test St",
                 "date": f"2026-12-0{i}", "type": "Single Family", "description": f"Home {i}: {self.PAGE}"}
                for i in range(1, 4)]
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": rows}))
        be = self.backend(headline="", separate="Two-car garage")
        r = self.run_city(be, batch=1, max_calls=4)
        # batch, its headline, batch, its headline: the cap ends the run with no listing read but not headlined
        self.assertEqual((len(be.messages), len(be.headline_messages), r["summarised"]), (2, 2, 2))
        store = self.store()
        self.assertEqual(sorted(store), ["2 TEST ST", "3 TEST ST"])
        self.assertTrue(all(rec.get("headline") == "Two-car garage" for rec in store.values()))
        self.assertEqual(r["headlinePlanned"], 2)


class SafetyNet(unittest.TestCase):
    def test_uncovered_terms_are_found(self):
        _, _, spans = ls.check_facts([item("New roof 2023", "New roof installed in 2023", "update")], TEXT)
        names = [n for n, _ in ls.missed_terms(TEXT, spans)]
        self.assertIn("as_is", names)
        self.assertIn("tenant_occupied", names)

    def test_covered_terms_are_not(self):
        _, _, spans = ls.check_facts([item("Sold as-is", "Sold strictly as-is", "issue"),
                                      item("Tenant in place", "Tenant in place", "issue"),
                                      item("Lease to June 2027", "lease runs to June 2027", "terms")], TEXT)
        self.assertEqual(ls.missed_terms(TEXT, spans), [])

    def test_marketing_words_do_not_fire(self):
        self.assertEqual(ls.missed_terms("Wood-burning fireplace. Licensed real estate agent owner. Perfect for "
                                         "tenants: lease out both units.", []), [])
        self.assertEqual([n for n, _ in ls.missed_terms("Seller never occupied.", [])], ["occupied"])
        self.assertEqual([n for n, _ in ls.missed_terms("Fire damage in the kitchen.", [])][:1], ["disclosed_damage"])


class FakeBackend:
    """Answers from a function of the message; records each message."""
    model = "fake"

    def __init__(self, answer):
        self.answer, self.messages = answer, []

    def summarise(self, message, headline=False):
        msg = json.loads(message)
        self.messages.append(msg)
        self.combined = getattr(self, "combined", []) + [headline]
        out = self.answer(msg)
        if isinstance(out, Exception):
            raise out
        return {"structured_output": out, "usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.001,
                "duration_ms": 1000}

    def rewrite(self, message):
        """The second pass: answers by ``self.rewrites`` (a function of the message), else with no summary."""
        msg = json.loads(message)
        self.rewrite_messages = getattr(self, "rewrite_messages", []) + [msg]
        out = getattr(self, "rewrites", None)
        out = out(msg) if out else {"listings": [{"id": r["id"], "summary": ""} for r in msg["listings"]]}
        if isinstance(out, Exception):
            raise out
        return {"structured_output": out, "usage": {}, "total_cost_usd": 0.0, "duration_ms": 1000}

    def headline(self, message):
        """The headline pass: answers by ``self.headlines`` (a function of the message), else with no headline."""
        msg = json.loads(message)
        self.headline_messages = getattr(self, "headline_messages", []) + [msg]
        out = getattr(self, "headlines", None)
        out = out(msg) if out else {"listings": [{"id": r["id"], "headline": ""} for r in msg["listings"]]}
        return {"structured_output": out, "usage": {}, "total_cost_usd": 0.0, "duration_ms": 1000}


def facts_from_text(msg):
    """A well-behaved fake model: one quoted fact per listing, plus the as-is fact when asked to check it."""
    rows = []
    for r in msg["listings"]:
        facts = [item("Two-car garage", "two-car garage")] if "two-car garage" in r["text"].lower() else []
        if r.get("check"):
            facts.append(item("Sold as-is", "as-is", "issue"))
        rows.append({"id": r["id"], "facts": facts,
                     "summary": "A home with a two-car garage." if facts else "A home described in plain words."})
    return {"listings": rows}


def facts_and_headline(msg):
    """``facts_from_text`` with the combined call's headline for a listing with facts, so no headline is owed after
    the batch (``CityRun.owed``): for the tests that count facts calls within a call cap."""
    out = facts_from_text(msg)
    for row in out["listings"]:
        if row["facts"]:
            row["headline"] = "Two-car garage"
    return out


def homes(n, extra=""):
    return [({"beds": 3}, f"Listing {i}: a two-car garage and a deck.{extra}") for i in range(n)]


class Asking(unittest.TestCase):
    def test_answers_are_matched_by_id_not_position(self):
        def reversed_answer(msg):
            out = facts_from_text(msg)
            out["listings"].reverse()
            return out
        be = FakeBackend(reversed_answer)
        group = homes(3) + [({}, "Nothing useful here, just words about the weather today.")]
        got = ls.summarise(group, ls.Asker(be, 10, log=lambda m: None))
        self.assertEqual(len(be.messages), 1)
        self.assertEqual([len(got[i]["facts"]) for i in range(4)], [1, 1, 1, 0])
        ids = [r["id"] for r in be.messages[0]["listings"]]
        self.assertTrue(all(re.fullmatch(r"[A-Z]{4}", i) for i in ids) and len(set(ids)) == 4)

    def test_incomplete_answers_are_split_and_asked_again(self):
        def drop_last(msg):
            out = facts_from_text(msg)
            if len(msg["listings"]) > 2:
                out["listings"] = out["listings"][:-3]       # leaves three listings out
            return out
        be = FakeBackend(drop_last)
        asker = ls.Asker(be, 20, log=lambda m: None)
        got = ls.summarise(homes(8), asker)
        self.assertEqual(sorted(got), list(range(8)))
        self.assertGreater(asker.splits, 0)

    def test_failed_calls_are_split_down_to_single_listings_then_given_up(self):
        be = FakeBackend(lambda msg: ValueError("malformed") if len(msg["listings"]) > 1 else facts_from_text(msg))
        asker = ls.Asker(be, 50, log=lambda m: None)
        self.assertEqual(sorted(ls.summarise(homes(5), asker)), list(range(5)))
        be = FakeBackend(lambda msg: ValueError("malformed"))
        asker = ls.Asker(be, 50, log=lambda m: None)
        self.assertEqual(ls.summarise(homes(4), asker), {})
        self.assertLess(asker.calls, 15)

    def test_the_call_budget_is_kept(self):
        be = FakeBackend(lambda msg: ValueError("malformed"))
        asker = ls.Asker(be, 3, log=lambda m: None)
        ls.summarise(homes(20), asker)
        self.assertEqual(len(be.messages), 3)

    def test_safety_net_reasks_once_together_with_the_words(self):
        be = FakeBackend(facts_from_text)
        got = ls.summarise(homes(3, " Sold as-is."), ls.Asker(be, 10, log=lambda m: None), reask_max=2)
        self.assertEqual(len(be.messages), 2)                       # one batch, one re-ask of two listings (the cap)
        self.assertEqual(be.messages[1]["listings"][0]["check"], ["as is"])
        self.assertEqual(len(be.messages[1]["listings"]), 2)
        self.assertEqual([f["text"] for f in got[0]["facts"]], ["Sold as-is", "Two-car garage"])
        self.assertEqual(got[0]["missed"], [])
        self.assertTrue(got[2]["missed"])                           # past the cap: logged, not asked


class Rejected(unittest.TestCase):
    def test_a_fixable_rejection_is_asked_again_with_the_reason_and_reworded_duplicates_merge(self):
        text = "Sold strictly as is with any or all violations. Detached two-car garage."

        def answer(msg):
            rows = []
            for r in msg["listings"]:
                if r.get("rejected"):
                    facts = [item("Sold as-is with violations", "as is with any or all violations", "issue"),
                             item("Detached garage for two cars", "Detached two-car garage")]
                else:
                    facts = [item("Sold strictly as is with any or all violations", "Sold strictly as is with any or all violations", "issue"),
                             item("Two-car garage, detached", "Detached two-car garage")]
                rows.append({"id": r["id"], "facts": facts, "summary": "House sold as-is with violations and a two-car garage."})
            return {"listings": rows}
        be = FakeBackend(answer)
        got = ls.summarise([({}, text)], ls.Asker(be, 10, log=lambda m: None))
        self.assertEqual(len(be.messages), 2)
        self.assertEqual(be.messages[1]["listings"][0]["rejected"][0]["problem"][:24], "it copied 8 or more word")
        self.assertEqual([f["text"] for f in got[0]["facts"]], ["Sold as-is with violations", "Detached garage for two cars"])


class City(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        rows = [{"key": f"{i} TEST ST", "url": f"https://example.test/{i}", "address": f"{i} Test St",
                 "date": f"2026-12-0{i}", "price": 100000, "source": "Example",
                 "description": f"Home {i} with a two-car garage and a deck out back." if i < 4 else "Coming Soon"}
                for i in range(1, 6)]
        (self.root / "nyc").mkdir()
        (self.root / "nyc" / "listings.json").write_text(json.dumps({"rows": rows}))
        self.cache = self.root / "store"

    def tearDown(self):
        self.tmp.cleanup()

    def run_city(self, backend, **kw):
        return ls.summarise_city(self.root, "nyc", backend=backend, cache_dir=self.cache, now=NOW,
                                 log=lambda m: None, **kw)

    def test_store_holds_facts_and_hashes_never_text_or_quotes(self):
        be = FakeBackend(facts_from_text)
        r = self.run_city(be)
        self.assertEqual((r["summarised"], r["tooShort"], len(be.messages)), (3, 2, 1))
        raw = ls.store_path(self.cache, "nyc").read_text()
        doc = json.loads(raw)
        self.assertEqual(set(doc["results"]), {"1 TEST ST", "2 TEST ST", "3 TEST ST"})
        self.assertNotIn("deck out back", raw)
        self.assertNotIn('"quote"', raw)
        self.assertNotIn('"description"', raw)
        rec = doc["results"]["3 TEST ST"]
        self.assertEqual(rec["facts"], [{"text": "Two-car garage", "kind": "feature"}])
        self.assertEqual(rec["hash"], ls.text_hash("Home 3 with a two-car garage and a deck out back."))
        ledger = (self.cache / "usage-ledger.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(ledger[0])["task"], "summary")

    def test_the_plan_usage_reading_goes_to_the_ledger_for_the_tagger(self):
        class Reporting(FakeBackend):
            def summarise(self, message, **kw):
                out = super().summarise(message, **kw)
                out["rate_limits"] = [{"status": "allowed", "unifiedWindows": {
                    "five_hour": {"utilization": 0.12}, "seven_day": {"utilization": 0.53}}}]
                return out
        self.run_city(Reporting(facts_from_text))
        from engine import listing_analysis as la
        entries = la.ledger_read(self.cache / "usage-ledger.jsonl", NOW)
        self.assertEqual(entries[0]["rateLimits"]["seven_day"]["utilization"], 0.53)
        mode, why = la.decide_mode(entries, NOW)                 # what the tagger, run next, decides from it
        self.assertEqual(mode, "normal")
        self.assertIn("weekly 53%", why)

    def test_asked_once_and_not_again_when_the_text_changes(self):
        self.run_city(FakeBackend(facts_from_text))
        be = FakeBackend(facts_from_text)
        self.assertEqual(self.run_city(be)["planned"], 0)
        listings = json.loads((self.root / "nyc" / "listings.json").read_text())
        listings["rows"][0]["description"] += " New windows."
        (self.root / "nyc" / "listings.json").write_text(json.dumps(listings))
        r = self.run_city(be)          # read from its page text with a fact kept: never read again (owner, 2026-12-15)
        self.assertEqual((r["planned"], r["summarised"], r["keptChanged"], be.messages), (0, 0, 1, []))

    def test_summary_for_stays_when_the_text_changes(self):
        self.run_city(FakeBackend(facts_from_text))
        results = ls.load_store(self.cache, "nyc")
        home = {"key": "1 TEST ST", "description": "Home 1 with a two-car garage and a deck out back."}
        self.assertEqual(ls.summary_for(results, home), [{"text": "Two-car garage", "kind": "feature"}])
        self.assertEqual(ls.summary_for(results, dict(home, description="Changed text, a two-car garage.")),
                         [{"text": "Two-car garage", "kind": "feature"}])
        self.assertIsNone(ls.summary_for(results, {"key": "5 TEST ST", "description": "Coming Soon"}))

    def test_usage_limit_stops_cleanly_and_keeps_finished_batches(self):
        calls = []

        def answer(msg):
            calls.append(1)
            return UsageLimit("usage limit reached|1999999999") if len(calls) > 1 else facts_from_text(msg)
        r = self.run_city(FakeBackend(answer), batch=2)
        self.assertTrue(r["stopped"].startswith("usage limit"))
        self.assertEqual(len(ls.load_store(self.cache, "nyc")), 2)
        r = self.run_city(FakeBackend(facts_from_text))                # the cool-down holds the next run
        self.assertTrue(r["stopped"].startswith("usage limit hit"))

    def test_unavailable_and_dry_run(self):
        r = self.run_city(FakeBackend(lambda m: BackendUnavailable("not logged in")))
        self.assertTrue(r["stopped"].startswith("unavailable"))
        r = self.run_city(None, dry_run=True)
        self.assertEqual(r["planned"], 3)
        self.assertFalse(ls.store_path(self.cache, "nyc").exists())

    def test_a_missing_or_failed_summary_is_asked_again_once_with_the_reason(self):
        def first_bad(msg):
            out = facts_from_text(msg)
            for r, row in zip(msg["listings"], out["listings"]):
                if not r.get("summaryProblem"):
                    row["summary"] = "" if "Home 1" in r["text"] else "A stunning home." if "Home 2" in r["text"] else row["summary"]
            return out
        be = FakeBackend(first_bad)
        r = self.run_city(be)
        self.assertEqual(len(be.messages), 2)                      # the batch, then one call for both re-asks
        self.assertEqual(sorted(x["summaryProblem"][:8] for x in be.messages[1]["listings"]), ["It used ", "No summa"])
        self.assertEqual((r["withSummary"], r["summaryReasked"], r["noSummary"]), (3, 2, 0))
        be = FakeBackend(lambda m: {"listings": [dict(x, summary="A stunning home.") for x in facts_from_text(m)["listings"]]})
        self.cache = self.root / "store2"
        r = self.run_city(be)
        self.assertEqual((r["withSummary"], r["noSummary"], r["summaryDropped"]), (0, 3, {"opinion, advice or people": 3}))
        self.assertEqual((r["rewritePlanned"], r["rewritten"], r["rewriteFailed"]), (3, 0, {"empty": 3}))

    def test_a_failed_summary_is_written_again_from_the_facts_alone(self):
        stiff = lambda m: {"listings": [dict(x, summary="A stunning home.") for x in facts_from_text(m)["listings"]]}
        be = FakeBackend(stiff)
        answers = iter(["This home has a two-car garage; a deck.", "This home has a two-car garage."])
        be.rewrites = lambda m: {"listings": [{"id": r["id"], "summary": next(answers) if "Home 3" not in str(r) and
                                               r["facts"] else ""} for r in m["listings"]]}
        r = self.run_city(be, keys={"3 TEST ST"})
        self.assertEqual((r["withSummary"], r["rewritePlanned"], r["rewritten"]), (0, 1, 1))
        self.assertEqual(len(be.rewrite_messages), 2)                  # the pass, then one re-ask with the reason
        sent = be.rewrite_messages[0]["listings"][0]
        self.assertEqual((sent["home"], sent["facts"]), ("home", ["Two-car garage"]))
        self.assertNotIn("text", sent)                                 # the description is never sent
        self.assertTrue(be.rewrite_messages[1]["listings"][0]["problem"].startswith("It was a list."))
        rec = ls.load_store(self.cache, "nyc")["3 TEST ST"]
        self.assertEqual((rec["summary"], rec["summaryFrom"], rec["rewriteVersion"]),
                         ("This home has a two-car garage.", "facts", ls.REWRITE_VERSION))
        # every listing whose summary failed is tried once per REWRITE_VERSION; one that fails gets no summary
        be2 = FakeBackend(stiff)
        r = self.run_city(be2)
        self.assertEqual((r["planned"], r["rewritePlanned"], r["rewritten"], r["rewriteFailed"]), (2, 2, 0, {"empty": 2}))
        self.assertNotIn("summary", ls.load_store(self.cache, "nyc")["2 TEST ST"])
        self.assertEqual(self.run_city(FakeBackend(stiff), rewrite_only=True)["rewritePlanned"], 0)
        # an older second-pass version is tried again, without asking the description again
        doc = json.loads(ls.store_path(self.cache, "nyc").read_text())
        doc["results"]["2 TEST ST"]["rewriteVersion"] = "fact-sentences-v0"
        ls.store_path(self.cache, "nyc").write_text(json.dumps(doc))
        be3 = FakeBackend(stiff)
        r = self.run_city(be3, rewrite_only=True)
        self.assertEqual((r["planned"], r["rewritePlanned"], len(be3.messages), len(be3.rewrite_messages)), (0, 1, 0, 1))

    def test_card_summary_is_stored_and_an_old_prompt_version_is_checked_again_by_code(self):
        def with_summary(msg):
            out = facts_from_text(msg)
            for r in out["listings"]:
                r["summary"] = "Home with a two-car garage." if r["facts"] else "A stunning home."
            return out
        r = self.run_city(FakeBackend(with_summary))
        self.assertEqual((r["withSummary"], r["summaryDropped"]), (3, {}))
        results = ls.load_store(self.cache, "nyc")
        home = {"key": "1 TEST ST", "description": "Home 1 with a two-car garage and a deck out back."}
        self.assertEqual(ls.card_summary_for(results, home), "Home with a two-car garage.")
        self.assertEqual(ls.card_summary_for(results, dict(home, description="Changed.")),
                         "Home with a two-car garage.")
        doc = json.loads(ls.store_path(self.cache, "nyc").read_text())
        doc["results"]["1 TEST ST"]["promptVersion"] = "listing-facts-v1"
        ls.store_path(self.cache, "nyc").write_text(json.dumps(doc))
        be = FakeBackend(with_summary)
        r = self.run_city(be)              # it passes today's checks: marked current, not asked again
        self.assertEqual((r["planned"], r["versionWaiting"], len(be.messages)), (0, 0, 0))
        rec = ls.load_store(self.cache, "nyc")["1 TEST ST"]
        self.assertEqual((rec["promptVersion"], rec["askedVersion"]), (ls.PROMPT_VERSION, "listing-facts-v1"))
        ls.store_path(self.cache, "nyc").write_text(json.dumps(doc))
        with mock.patch.object(ls, "REASK_VERSIONS", frozenset({"listing-facts-v1"})):   # a known-bad version
            be = FakeBackend(with_summary)
            r = self.run_city(be)
        self.assertEqual((r["planned"], r["versionWaiting"], r["versionAsked"], len(be.messages)), (0, 1, 1, 1))
        self.assertNotIn("askedVersion", ls.load_store(self.cache, "nyc")["1 TEST ST"])

    def test_backlog_newest_first_within_the_call_cap(self):
        r = self.run_city(FakeBackend(facts_and_headline), batch=1, max_calls=2)
        self.assertEqual((r["waiting"], r["summarised"], r["left"], r["stopped"]), (3, 2, 1, "run cap reached"))
        self.assertEqual(set(ls.load_store(self.cache, "nyc")), {"3 TEST ST", "2 TEST ST"})   # the newest two
        r = self.run_city(FakeBackend(facts_from_text), batch=1)
        self.assertEqual((r["waiting"], r["summarised"], r["left"], r["stopped"]), (1, 1, 0, None))

    def test_time_limit_stops_before_a_new_batch(self):
        r = self.run_city(FakeBackend(facts_from_text), deadline=time.monotonic() - 1)
        self.assertEqual((r["waiting"], r["summarised"], r["left"], r["stopped"]), (3, 0, 3, "time limit reached"))

    def test_command_run_cap_and_backlog_line(self):
        be = FakeBackend(facts_and_headline)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ls.main(["--output", str(self.root), "--cache-dir", str(self.cache), "--batch", "1", "--run-calls", "2"],
                    make_backend=lambda **kw: be)
        self.assertEqual(len(be.messages), 2)
        self.assertIn("nyc: backlog 3 waiting, 2 done, 1 left", out.getvalue())
        self.assertIn("all places: backlog 3 waiting, 2 done, 1 left; 2 calls", out.getvalue())

    def test_old_records_are_pruned(self):
        results = {"OLD": {"date": "2026-01-01", "facts": []}, "NEW": {"date": "2026-11-30", "facts": []}}
        self.assertEqual(ls.prune(results, NOW.date()), 1)
        self.assertEqual(set(results), {"NEW"})


class Order(unittest.TestCase):
    """The run's call budget across places: Philadelphia first while it has work, then Chicago and NYC call by call,
    newest first within each; San Francisco and Alameda County only when those have nothing waiting; the second pass
    takes turns."""

    PLACES = ("philadelphia", "chicago", "nyc", "san-francisco", "alameda")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = self.root / "store"
        for city in self.PLACES:
            rows = [{"key": f"{i} {city.upper()} ST", "url": f"https://example.test/{city}/{i}", "address": f"{i} Test St",
                     "date": f"2026-12-0{i}", "price": 100000, "source": "Example",
                     "description": f"Home {i} in {city} with a two-car garage and a deck out back."} for i in range(1, 4)]
            (self.root / city).mkdir()
            (self.root / city / "listings.json").write_text(json.dumps({"rows": rows}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, be, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ls.main(["--output", str(self.root), "--cache-dir", str(self.cache), "--batch", "1", *extra],
                    make_backend=lambda **kw: be)
        return out.getvalue()

    @staticmethod
    def asked(be):
        return [re.search(r"Home (\d) in ([a-z-]+)", m["listings"][0]["text"]).group(2, 1) for m in be.messages]

    def test_philadelphia_first_then_chicago_and_nyc_share_and_the_bay_area_waits(self):
        be = FakeBackend(facts_and_headline)
        out = self.run_main(be, "--run-calls", "6", "--max-calls", "6")
        self.assertEqual(self.asked(be), [("philadelphia", "3"), ("philadelphia", "2"), ("philadelphia", "1"),
                                          ("chicago", "3"), ("nyc", "3"), ("chicago", "2")])
        self.assertIn("philadelphia: backlog 3 waiting, 3 done, 0 left", out)
        self.assertIn("chicago: backlog 3 waiting, 2 done, 1 left", out)
        self.assertIn("nyc: backlog 3 waiting, 1 done, 2 left", out)
        self.assertLess(out.index("philadelphia: backlog"), out.index("chicago: backlog"))
        for city in ("san-francisco", "alameda"):
            self.assertRegex(out, rf"{city}: backlog 3 waiting, 0 done, 3 left;.*stopped: run cap reached")
        # the per-place lines keep the priority order
        self.assertLess(out.index("nyc: backlog"), out.index("san-francisco: backlog"))

    def test_the_bay_area_gets_calls_once_the_main_cities_have_nothing_waiting(self):
        be = FakeBackend(facts_and_headline)
        out = self.run_main(be, "--run-calls", "11", "--max-calls", "11")
        cities = [c for c, _ in self.asked(be)]
        self.assertEqual(cities[:9].count("san-francisco") + cities[:9].count("alameda"), 0)
        self.assertEqual(cities[9:], ["san-francisco", "alameda"])
        self.assertIn("all places: backlog 15 waiting, 11 done, 4 left; 11 calls", out)

    def test_the_second_pass_takes_turns_with_the_backlog(self):
        stiff = lambda m: {"listings": [dict(x, summary="A stunning home.") for x in facts_and_headline(m)["listings"]]}
        ls.summarise_city(self.root, "nyc", backend=FakeBackend(stiff), cache_dir=self.cache, now=NOW,
                          log=lambda m: None, keys={"3 NYC ST"}, rewrite_only=False, max_calls=2)
        rec = ls.load_store(self.cache, "nyc")["3 NYC ST"]
        rec.pop("rewriteVersion", None)          # as if the earlier run's budget ran out before the second pass
        ls.save_store(self.cache, "nyc", {"3 NYC ST": rec})
        be = FakeBackend(facts_and_headline)
        be.rewrites = lambda m: {"listings": [{"id": r["id"], "summary": "This home has a two-car garage."}
                                              for r in m["listings"]]}
        r = ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW, log=lambda m: None,
                              batch=1, max_calls=2)
        self.assertEqual((len(be.messages), len(be.rewrite_messages)), (1, 1))   # one backlog batch, then the pass
        self.assertEqual((r["summarised"], r["rewritten"], r["left"], r["stopped"]), (1, 1, 1, "run cap reached"))
        self.assertEqual(ls.load_store(self.cache, "nyc")["3 NYC ST"]["summaryFrom"], "facts")

    def test_the_log_counts_description_lengths_never_text(self):
        c = ls.length_counts(["x" * 150 + ".", "y" * 300 + "...", "z" * 600 + " and the", "Short one\u2026", ""])
        self.assertEqual(c, {"<200": 3, "200-500": 1, ">500": 1, "ellipsis": 2, "noEnd": 1})
        be = FakeBackend(lambda m: {"listings": [{"id": r["id"], "facts": [], "summary": ""} for r in m["listings"]]})
        out = self.run_main(be, "--run-calls", "1", "--city", "nyc", "--batch", "3")
        self.assertIn("description lengths: <200 3, 200-500 0, >500 0, ending '...' 0, no closing punctuation 0; "
                      "of those read with no fact kept: <200 3,", out)
        self.assertNotIn("two-car garage", out)

    def test_a_usage_limit_stops_every_place(self):
        calls = []

        def answer(msg):
            calls.append(1)
            return UsageLimit("usage limit reached|1999999999") if len(calls) > 2 else facts_from_text(msg)
        out = self.run_main(FakeBackend(answer), "--run-calls", "20", "--max-calls", "20")
        self.assertEqual(len(calls), 3)
        self.assertRegex(out, r"alameda: backlog 3 waiting, 0 done, 3 left;.*stopped: usage limit")


V13, V14 = "listing-facts-v13", "listing-facts-v14"


class VersionChange(unittest.TestCase):
    """A PROMPT_VERSION change: stored records are checked again by code; only failures, known-bad versions, new and
    changed listings are asked, the version-driven ones after every new listing and within a per-run cap."""

    TEXTS = {1: "Home 1 with a deck out back and a big lawn.",                       # nothing to state: no facts
             2: "Home 2 is sold as-is. A deck out back, a lawn and a two-car garage.",  # as-is not covered: fails
             3: "Home 3 with a two-car garage and a deck out back.",                  # only fact now fails: fails
             4: "Home 4 with a two-car garage and a deck out back.",                  # passes, keeps its summary
             5: "Home 5 with a two-car garage and a deck out back."}                  # a new listing: no record

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = self.root / "store"
        garage = [{"text": "Two-car garage", "kind": "feature"}]
        self.records = {
            1: {"facts": []},
            2: {"facts": garage, "summary": "This home has a two-car garage."},
            3: {"facts": [{"text": "Stunning two-car garage", "kind": "feature"}]},
            4: {"facts": garage, "summary": "This home has a two-car garage."}}
        self.write("nyc", [1, 2, 3, 4])

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, i, city="nyc"):
        return {"key": f"{i} {city.upper()} ST", "url": f"https://example.test/{city}/{i}", "address": f"{i} Test St",
                "date": f"2026-12-0{i}", "price": 100000, "source": "Example", "description": self.TEXTS[i]}

    def write(self, city, stored, listed=(1, 2, 3, 4, 5)):
        """Listings ``listed`` (5 is a new listing with no record) and today's-style records (no safetyNet, made by
        V13) for ``stored``."""
        texts = self.TEXTS
        (self.root / city).mkdir(exist_ok=True)
        (self.root / city / "listings.json").write_text(json.dumps({"rows": [self.row(i, city) for i in listed]}))
        ls.save_store(self.cache, city, {
            f"{i} {city.upper()} ST": {"hash": ls.text_hash(texts[i]), **self.records[i], "model": "fake",
                                       "promptVersion": V13, "at": "2026-12-05T00:00:00+00:00",
                                       "date": f"2026-12-0{i}", "url": f"https://example.test/{city}/{i}",
                                       "source": "Example"} for i in stored})

    def run_city(self, be, **kw):
        return ls.summarise_city(self.root, "nyc", backend=be, cache_dir=self.cache, now=NOW, log=lambda m: None,
                                 batch=1, **kw)

    @staticmethod
    def asked(be):
        return [int(re.search(r"Home (\d)", r["text"]).group(1)) for m in be.messages for r in m["listings"]]

    def test_todays_store_under_todays_version_is_left_exactly_as_it_is(self):
        before = ls.store_path(self.cache, "nyc").read_text()
        dry = self.run_city(None, dry_run=True)
        be = FakeBackend(facts_from_text)
        r = self.run_city(be, max_calls=0)          # no call: only what it would plan, and what it writes
        self.assertEqual(ls.store_path(self.cache, "nyc").read_text(), before)
        self.assertEqual((dry["planned"], dry["versionWaiting"], r["planned"], r["versionWaiting"]), (1, 0, 1, 0))
        self.assertEqual(r["recheck"], {"rechecked": 0, "passed": 0, "failed": 0, "knownBad": 0, "why": {}})
        self.assertEqual([listing_key for listing_key in ls.load_store(self.cache, "nyc")],
                         ["1 NYC ST", "2 NYC ST", "3 NYC ST", "4 NYC ST"])

    def test_a_bump_asks_only_the_records_failing_the_code_checks_after_the_new_listing(self):
        be = FakeBackend(facts_from_text)
        with mock.patch.object(ls, "PROMPT_VERSION", V14):
            r = self.run_city(be)
            self.assertEqual(self.asked(be)[:3], [5, 3, 2])      # the new listing first, then the failures, newest first
            self.assertEqual(r["recheck"], {"rechecked": 4, "passed": 2, "failed": 2, "knownBad": 0,
                                            "why": {"missed term": 1, "no fact passes": 1}})
            self.assertEqual((r["planned"], r["versionWaiting"], r["versionAsked"], r["versionLeft"]), (1, 2, 2, 0))
            store = ls.load_store(self.cache, "nyc")
            for i in (1, 4):          # passed by code: current under V14, no call, facts and summary kept
                rec = store[f"{i} NYC ST"]
                self.assertEqual((rec["promptVersion"], rec["askedVersion"], rec["checkedAt"]),
                                 (V14, V13, NOW.isoformat(timespec="seconds")))
                self.assertEqual(rec["facts"], self.records[i]["facts"])
            self.assertEqual(store["4 NYC ST"]["summary"], "This home has a two-car garage.")
            for i in (2, 3, 5):       # asked under V14
                self.assertEqual((store[f"{i} NYC ST"]["promptVersion"], store[f"{i} NYC ST"].get("askedVersion")),
                                 (V14, None))
            be2 = FakeBackend(facts_from_text)
            r = self.run_city(be2)    # nothing left: no call, no re-check
            self.assertEqual((len(be2.messages), r["recheck"]["rechecked"], r["versionWaiting"]), (0, 0, 0))

    def test_the_per_run_cap_holds_and_the_rest_is_asked_next_run(self):
        with mock.patch.object(ls, "PROMPT_VERSION", V14):
            be = FakeBackend(facts_from_text)
            r = self.run_city(be, version_reasks=1)
            self.assertEqual(self.asked(be), [5, 3])            # the new listing is never held back by the cap
            self.assertEqual((r["versionWaiting"], r["versionAsked"], r["versionLeft"]), (2, 1, 1))
            be = FakeBackend(facts_from_text)
            r = self.run_city(be, version_reasks=1)
            self.assertEqual(self.asked(be)[:1], [2])                 # (then its safety-net re-ask)
            self.assertEqual((r["versionWaiting"], r["versionAsked"], r["versionLeft"]), (1, 1, 0))
            be = FakeBackend(facts_from_text)
            self.assertEqual(self.run_city(be, version_reasks=0)["versionLeft"], 0)

    def test_a_known_bad_version_or_a_full_reask_asks_every_record_again(self):
        for setting in (frozenset({V13}), ls.ALL_OLDER):
            self.write("nyc", [1, 2, 3, 4])
            with mock.patch.object(ls, "PROMPT_VERSION", V14), mock.patch.object(ls, "REASK_VERSIONS", setting):
                be = FakeBackend(facts_from_text)
                r = self.run_city(be)
                self.assertEqual(list(dict.fromkeys(self.asked(be))), [5, 4, 3, 2, 1])
                self.assertEqual((r["recheck"]["knownBad"], r["recheck"]["rechecked"], r["versionAsked"]), (4, 0, 4))
        # a record carried to V14 by code, and later found to come from a bad version, is asked again too
        self.write("nyc", [4])
        with mock.patch.object(ls, "PROMPT_VERSION", V14):
            self.run_city(FakeBackend(facts_from_text), keys={"4 NYC ST"})
            self.assertEqual(ls.load_store(self.cache, "nyc")["4 NYC ST"]["askedVersion"], V13)
            with mock.patch.object(ls, "REASK_VERSIONS", frozenset({V13})):
                be = FakeBackend(facts_from_text)
                self.run_city(be, keys={"4 NYC ST"})
                self.assertEqual(self.asked(be), [4])

    def test_new_listings_everywhere_come_before_any_version_asks_philadelphia_first(self):
        for city in ("philadelphia", "nyc"):
            self.write(city, [3, 4], listed=(3, 4, 5) if city == "nyc" else (3, 4))
        be = FakeBackend(facts_from_text)
        out = io.StringIO()
        with mock.patch.object(ls, "PROMPT_VERSION", V14), contextlib.redirect_stdout(out):
            main_at_now(["--output", str(self.root), "--cache-dir", str(self.cache), "--batch", "1",
                         "--version-reasks", "1"], make_backend=lambda **kw: be)
        asked = [(re.search(r"Home (\d)", m["listings"][0]["text"]).group(1)) for m in be.messages]
        self.assertEqual(asked, ["5", "3"])          # nyc's new listing, then Philadelphia's failing record (the cap: 1)
        store = ls.load_store(self.cache, "philadelphia")
        self.assertEqual(store["3 PHILADELPHIA ST"].get("askedVersion"), None)   # asked
        self.assertEqual(ls.load_store(self.cache, "nyc")["3 NYC ST"]["promptVersion"], V13)  # waits for the next run
        self.assertIn("nyc: backlog 1 waiting, 1 done, 0 left", out.getvalue())
        self.assertIn("1 to ask again, 0 asked, 1 left", out.getvalue())
        self.assertRegex(out.getvalue(), r"\[summary\] nyc - recheck OK - rechecked=2 passed=1 queued=1 asked=0 left=1")

    def test_a_record_passed_by_code_is_current_on_its_card(self):
        from engine import listing_cards as lc
        card = {"date": "2026-12-01", "url": "https://example.test/nyc/1", "source": "Example"}
        ctx = lambda: {"today": "2026-12-07", "removals": set(), "summaryStore": True,
                       "summaries": ls.load_store(self.cache, "nyc")}
        self.assertEqual(lc.summary_none(card, self.row(1), ctx()), "empty")     # today: read, nothing kept
        with mock.patch.object(ls, "PROMPT_VERSION", V14):
            self.assertEqual(lc.summary_none(card, self.row(1), ctx()), "pending")
            self.run_city(FakeBackend(facts_from_text), max_calls=0)
            self.assertEqual(lc.summary_none(card, self.row(1), ctx()), "empty")  # read, nothing kept: not old or pending
            self.assertEqual(ls.card_summary_for(ls.load_store(self.cache, "nyc"), self.row(4)),
                             "This home has a two-car garage.")

    def test_nothing_in_the_store_gains_description_text(self):
        with mock.patch.object(ls, "PROMPT_VERSION", V14):
            self.run_city(FakeBackend(facts_from_text))
        raw = ls.store_path(self.cache, "nyc").read_text()
        for words in ("deck out back", "big lawn", "is sold", '"quote"', '"description"', '"text": "Home'):
            self.assertNotIn(words, raw)
        names = set(ls.MUST_TERMS) | {"living_area"}
        for rec in json.loads(raw)["results"].values():
            self.assertTrue(set(rec) <= {"hash", "facts", "summary", "summaryFrom", "rewriteVersion", "model",
                                         "promptVersion", "askedVersion", "checkedAt", "at", "date", "url", "source",
                                         "safetyNet", "fullText", "fullHash", "fullChars", "headline",
                                         "headlineVersion"})
            net = rec.get("safetyNet") or {}
            self.assertTrue(set(net.get("covered", [])) | set(net.get("missed", [])) <= names)
        self.assertEqual(json.loads(raw)["results"]["2 NYC ST"]["safetyNet"], {"covered": ["as_is"], "missed": []})

    def test_stored_facts_that_passed_their_checks_pass_the_code_recheck(self):
        items = [item("Sold as-is", "Sold strictly as-is", "issue"), item("New roof 2023", "New roof installed in 2023", "update"),
                 item("Tenant in place, lease to June 2027", "lease runs to June 2027", "terms"),
                 item("Two-car garage", "Two-car garage"), item("HOA $210 a month", "HOA fee of $210 per month", "terms"),
                 item("Rent $1,450 a month", "paying $1,450 a month", "terms")]
        kept, _, _ = ls.check_facts(items, TEXT)
        self.assertGreaterEqual(len(kept), 4)
        for f in kept:
            self.assertIsNone(ls.recheck_fact(f, TEXT), f)
        self.assertEqual(ls.recheck_fact({"text": "Stunning garage", "kind": "feature"}, TEXT), "opinion or people")
        self.assertEqual(ls.recheck_fact({"text": "New roof 2019", "kind": "update"}, TEXT), "number not in quote")


class HeadlineCompose(unittest.TestCase):
    """``compose_headline``: the last step for HEADLINE_REQUIRED places, a headline from the checked facts in code."""
    HOME = HeadlineChecks.HOME

    def compose(self, facts, home=None):
        return ls.compose_headline(facts, home or self.HOME, ls.headline_must(facts))

    def test_the_required_places(self):
        self.assertEqual(ls.HEADLINE_REQUIRED, ("philadelphia", "norfolk"))
        self.assertEqual(ls.HEADLINE_FIRST, ("philadelphia", "norfolk"))

    def test_the_must_fact_leads_and_the_next_fact_follows(self):
        facts = [{"text": "Garage", "kind": "feature"}, {"text": "New roof 2023", "kind": "update"},
                 {"text": "Sold as-is", "kind": "issue"}, {"text": "Three units", "kind": "terms"}]
        self.assertEqual(self.compose(facts), "Sold as-is, new roof 2023")

    def test_a_must_term_ranks_before_an_update_of_the_same_kind(self):
        facts = [{"text": "New roof 2023", "kind": "issue"}, {"text": "Fire damage", "kind": "issue"}]
        self.assertEqual(self.compose(facts), "Fire damage, new roof 2023")

    def test_a_second_part_that_repeats_the_lead_is_skipped(self):
        facts = fact_list("Fire damage in kitchen", "Fire damage to rear wall", "Garage", kind="issue")
        self.assertEqual(self.compose(facts), "Fire damage in kitchen, garage")

    def test_a_trivial_fact_never_leads(self):
        self.assertEqual(self.compose(fact_list("Pets allowed", "Garage parking")), "Garage parking, pets allowed")

    def test_an_hoa_fact_only_as_the_second_part(self):
        self.assertEqual(self.compose(fact_list("HOA $250 a month", "Garage parking")), "Garage parking, HOA $250 a month")
        condo = dict(self.HOME, type="Condo")
        self.assertEqual(self.compose(fact_list("HOA $250 a month"), condo), "Condo, HOA $250 a month")

    def test_a_long_lead_is_cut_at_a_clause_boundary(self):
        facts = fact_list("Tenant in place until April 2027, rent $1,150 a month", kind="terms")
        self.assertEqual(self.compose(facts), "Tenant in place until April 2027")

    def test_a_list_is_never_cut(self):
        self.assertEqual(ls._cuts("Roof, windows, water heaters updated in past 10 years"),
                         ["Roof, windows, water heaters updated in past 10 years"])
        self.assertEqual(ls._cuts("Intended uses need approvals, permits and licenses"),
                         ["Intended uses need approvals, permits and licenses"])
        self.assertEqual(ls._cuts("Needs work; sold as-is with no inspections"),
                         ["Needs work; sold as-is with no inspections", "Needs work"])
        facts = fact_list("Roof, windows, water heaters updated in past 10 years", "Corner property", kind="update")
        self.assertEqual(self.compose(facts), "Corner property")

    def test_no_cut_that_drops_a_limit(self):
        facts = fact_list("New windows throughout the entire house, paid by seller", "Garage parking")
        self.assertEqual(self.compose(facts), "Garage parking")

    def test_the_filters_apply(self):
        self.assertEqual(self.compose(fact_list("Stunning views from the roof deck", "Garage parking")), "Garage parking")

    def test_a_composed_headline_may_run_longer_when_nothing_short_passes(self):
        self.assertEqual((ls.COMPOSED_WORDS, ls.COMPOSED_CHARS), (10, 72))
        facts = fact_list("No interior access allowed at this time for buyers", "Offered clean and vacant", kind="terms")
        self.assertEqual(self.compose(facts), "No interior access allowed at this time for buyers")
        facts = fact_list("Water damage in basement from a past roof leak", "Garage", kind="issue")
        self.assertEqual(self.compose(facts), "Water damage in basement from a past roof leak, garage")

    def test_a_semicolon_becomes_a_comma(self):
        facts = fact_list("Foreclosure deed recorded; shorter closing possible", kind="terms")
        self.assertEqual(self.compose(facts), "Foreclosure deed recorded, shorter closing possible")

    def test_the_short_form_is_preferred(self):
        facts = fact_list("Sold as-is", "New roof installed on the whole house 2023", kind="terms")
        self.assertEqual(self.compose(facts), "Sold as-is")

    def test_the_model_limit_is_unchanged(self):
        facts = fact_list("No interior access allowed at this time for buyers", kind="terms")   # 9 words: v6 allows 8
        self.assertEqual(ls.check_headline_detail("No interior access allowed at this time for buyers", facts,
                                                  self.HOME, ls.headline_must(facts))[1], "too long")

    def test_nothing_fits_when_the_must_fact_cannot(self):
        facts = fact_list("Extensive fire damage throughout the entire second floor rear including attic spaces above", kind="issue") + fact_list("Garage")
        self.assertIsNone(self.compose(facts))

    def test_every_composed_headline_passes_the_pass_checks(self):
        for facts in (fact_list("Sold as-is", "Tenant in place"), fact_list("Three units", "Garage parking")):
            got = self.compose(facts)
            self.assertEqual(ls.check_headline_detail(got, facts, self.HOME, ls.headline_must(facts))[0], got)

    def test_an_empty_answer_is_asked_again_only_when_asked_to(self):
        facts = HeadlineChecks.FACTS
        asker = FakeHeadlineAsker(lambda home, f, problem: "Three units, sold as-is" if problem else "")
        self.assertEqual(ls.headline([(self.HOME, facts, ())], asker)[0]["why"], "empty")   # v6: no must terms
        self.assertEqual(len(asker.calls), 1)
        asker = FakeHeadlineAsker(lambda home, f, problem: "Three units, sold as-is" if problem else "")
        got = ls.headline([(self.HOME, facts, ("as_is",))], asker, retry_empty=True)
        self.assertEqual((got[0]["headline"], len(asker.calls)), ("Three units, sold as-is", 2))


class RequiredPlaces(unittest.TestCase):
    """Philadelphia and Norfolk (HEADLINE_REQUIRED) get a headline composed from facts when the model's fails;
    other places keep the old behaviour. Place order and the cap as run options."""
    TEXT = HeadlinePending.TEXT
    PLACES = ("philadelphia", "norfolk", "nyc")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.cache = Path(tmp.name), Path(tmp.name) / "store"
        self.today = datetime.now(timezone.utc).date()
        for city in self.PLACES:
            rows = [self.row(city, i) for i in (1, 2)]
            self.write(city, rows, {r["key"]: self.record(r) for r in rows})

    def row(self, city, i, text=None):
        return {"key": f"{i} {city.upper()} ST", "url": f"https://example.test/{city}/{i}", "address": f"{i} Test St",
                "date": (self.today - timedelta(days=10 - i)).isoformat(), "description": self.TEXT if text is None else text}

    def record(self, row, **kw):
        return HeadlinePending.record(HeadlinePending(), date=row["date"], rewriteVersion=ls.REWRITE_VERSION, **kw)

    def write(self, city, rows, results):
        (self.root / city).mkdir(exist_ok=True)
        (self.root / city / "listings.json").write_text(json.dumps({"rows": rows}))
        ls.save_store(self.cache, city, results)

    def backend(self, answer):
        be = FakeBackend(facts_from_text)
        be.headlines = lambda m: {"listings": [{"id": r["id"], "headline": answer} for r in m["listings"]]}
        return be

    def run_city(self, city, be, **kw):
        return ls.summarise_city(self.root, city, backend=be, cache_dir=self.cache, log=lambda m: None, **kw)

    def run_main(self, be, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ls.main(["--output", str(self.root), "--cache-dir", str(self.cache), *extra], make_backend=lambda **kw: be)
        return out.getvalue()

    def tried(self, city):
        return sorted(k for k, v in ls.load_store(self.cache, city).items()
                      if v.get("headlineVersion") == ls.HEADLINE_VERSION)

    def test_a_failed_headline_is_composed_from_facts_in_a_required_place(self):
        r = self.run_city("philadelphia", self.backend("A charming home."))
        rec = ls.load_store(self.cache, "philadelphia")["2 PHILADELPHIA ST"]
        self.assertEqual((rec["headline"], rec["headlineBy"]), ("Sold as-is, new roof 2023", "facts"))
        self.assertEqual((r["headlinePlanned"], r["headlined"], r["headlineComposed"], r["headlineNone"]), (2, 0, 2, {}))

    def test_a_model_headline_is_not_stamped(self):
        self.run_city("philadelphia", self.backend("Three units, sold as-is"))
        rec = ls.load_store(self.cache, "philadelphia")["2 PHILADELPHIA ST"]
        self.assertEqual(rec["headline"], "Three units, sold as-is")
        self.assertNotIn("headlineBy", rec)

    def test_another_place_keeps_todays_behaviour(self):
        be = self.backend("")
        r = self.run_city("nyc", be)
        # v6: an empty answer is asked again once only because the listing has a must term (as-is); never composed
        self.assertEqual(len(be.headline_messages), 2)
        rec = ls.load_store(self.cache, "nyc")["2 NYC ST"]
        self.assertFalse({"headline", "headlineBy", "headlineNone"} & set(rec))
        self.assertEqual(rec["headlineVersion"], ls.HEADLINE_VERSION)
        self.assertEqual((r["headlineComposed"], r["headlineNone"]), (0, {}))

    def test_an_empty_answer_is_asked_again_then_composed_in_a_required_place(self):
        be = self.backend("")
        self.run_city("norfolk", be)
        self.assertEqual(len(be.headline_messages), 2)
        self.assertEqual(ls.load_store(self.cache, "norfolk")["2 NORFOLK ST"]["headlineBy"], "facts")

    def test_a_listing_tried_before_is_composed_without_a_call(self):
        rows = [self.row("philadelphia", 1)]
        self.write("philadelphia", rows, {rows[0]["key"]: self.record(rows[0], headlineVersion=ls.HEADLINE_VERSION)})
        be = self.backend("Three units")
        r = self.run_city("philadelphia", be)
        self.assertEqual(getattr(be, "headline_messages", []), [])
        self.assertEqual(ls.load_store(self.cache, "philadelphia")["1 PHILADELPHIA ST"]["headline"], "Sold as-is, new roof 2023")
        self.assertEqual(r["headlineComposed"], 1)

    def test_reasons_are_recorded_and_never_asked_again(self):
        rows = [self.row("philadelphia", i) for i in (1, 2, 3, 4)] + [self.row("philadelphia", 5, "Coming soon")]
        unfit = fact_list("Extensive fire damage throughout the entire second floor rear including attic spaces above", kind="issue") + fact_list("Garage")
        self.write("philadelphia", rows, {
            rows[0]["key"]: self.record(rows[0], facts=unfit, safetyNet={"covered": [], "missed": []}),
            rows[1]["key"]: self.record(rows[1], facts=fact_list("Three units"),
                                        safetyNet={"covered": [], "missed": ["as_is"]}),
            rows[2]["key"]: self.record(rows[2], facts=[]),
            rows[3]["key"]: self.record(rows[3])})
        r = self.run_city("philadelphia", self.backend("Garage"))
        store = ls.load_store(self.cache, "philadelphia")
        self.assertEqual(store["1 PHILADELPHIA ST"]["headlineNone"], "no fact fits")
        # its description says as-is and its facts did not: asked again, now stated, then composed
        self.assertEqual((store["2 PHILADELPHIA ST"]["headline"], store["2 PHILADELPHIA ST"]["problemReask"]),
                         ("Sold as-is", True))
        self.assertEqual(store["4 PHILADELPHIA ST"]["headlineBy"], "facts")
        self.assertEqual(r["headlineNone"], {"no fact fits": 1})
        status = r["headlineStatus"]
        self.assertEqual((status["recent"], status["written"], status["composed"], status["waiting"]), (5, 0, 2, 0))
        self.assertEqual(status["none"], {"no fact fits": 1, "no facts": 1, "no description": 1})
        be = self.backend("Garage")
        r = self.run_city("philadelphia", be)                 # nothing left to ask, nothing changes
        self.assertEqual((be.messages, getattr(be, "headline_messages", [])), ([], []))
        self.assertEqual((r["headlinePlanned"], r["headlineComposed"], r["headlineNone"]), (0, 0, {}))
        self.assertEqual(ls.load_store(self.cache, "philadelphia"), store)

    def missed_as_is(self, city="philadelphia"):
        rows = [self.row(city, 1)]
        self.write(city, rows, {rows[0]["key"]: self.record(rows[0], facts=fact_list("Three units", kind="terms"),
                                                           safetyNet={"covered": [], "missed": ["as_is"]})})
        return rows[0]["key"]

    def test_a_problem_the_facts_miss_is_asked_again_once(self):
        key = self.missed_as_is()
        be = self.backend("Sold as-is")
        r = self.run_city("philadelphia", be)
        self.assertEqual(len(be.messages), 2)        # the facts asked again, and the safety net's own re-ask
        rec = ls.load_store(self.cache, "philadelphia")[key]
        self.assertEqual((rec["problemReask"], rec["headline"], rec.get("headlineBy")), (True, "Sold as-is", None))
        self.assertEqual((r["problemPlanned"], r["problemReasked"]), (1, 1))

    def test_a_problem_still_not_stated_stays_without_a_headline_and_is_not_asked_again(self):
        key = self.missed_as_is()
        units = lambda m: {"listings": [{"id": x["id"], "facts": [item("Three units", "Three units", "terms")],
                                         "summary": ""} for x in m["listings"]]}
        be = FakeBackend(units)
        r = self.run_city("philadelphia", be)
        rec = ls.load_store(self.cache, "philadelphia")[key]
        self.assertEqual((rec["problemReask"], rec["headlineNone"]), (True, "problem not in facts"))
        self.assertNotIn("headline", rec)
        self.assertEqual(getattr(be, "headline_messages", []), [])
        self.assertEqual(r["headlineNone"], {"problem not in facts": 1})
        be = FakeBackend(units)
        self.run_city("philadelphia", be)
        self.assertEqual(be.messages, [])
        self.assertEqual(ls.load_store(self.cache, "philadelphia")[key], rec)

    def test_a_problem_re_ask_that_keeps_no_fact_leaves_the_old_record(self):
        key = self.missed_as_is()
        old = ls.load_store(self.cache, "philadelphia")[key]
        be = FakeBackend(lambda m: {"listings": [{"id": x["id"], "facts": [], "summary": ""} for x in m["listings"]]})
        r = self.run_city("philadelphia", be)
        rec = ls.load_store(self.cache, "philadelphia")[key]
        self.assertEqual((r["problemReasked"], r["keptOld"], rec["facts"], rec["problemReask"]),
                         (1, 1, old["facts"], True))
        be = FakeBackend(facts_from_text)
        self.run_city("philadelphia", be)
        self.assertEqual(be.messages, [])                  # not asked again

    def test_a_problem_re_ask_waits_when_the_budget_is_spent(self):
        key = self.missed_as_is()
        r = self.run_city("philadelphia", self.backend("Sold as-is"), max_calls=0)
        self.assertNotIn("headlineNone", ls.load_store(self.cache, "philadelphia")[key])
        self.assertEqual(r["headlineStatus"]["factsWaiting"], 1)

    def test_no_problem_re_ask_without_the_text_the_facts_came_from(self):
        key = self.missed_as_is()
        rec = ls.load_store(self.cache, "philadelphia")[key]
        rec.update(fullText=True, fullHash=ls.text_hash("Some other own-page text, long enough to ask about here."))
        rec["hash"] = rec["fullHash"]
        ls.save_store(self.cache, "philadelphia", {key: rec})
        rows = [dict(self.row("philadelphia", 1), description="", summary="A short search blurb about this home here.")]
        (self.root / "philadelphia" / "listings.json").write_text(json.dumps({"rows": rows}))
        be = self.backend("Sold as-is")
        r = self.run_city("philadelphia", be)
        self.assertEqual((be.messages, r["headlineNone"]), ([], {"problem not in facts": 1}))

    def test_other_places_never_ask_facts_again_for_a_headline(self):
        self.missed_as_is("nyc")
        be = self.backend("Sold as-is")
        r = self.run_city("nyc", be)
        self.assertEqual((be.messages, r["problemPlanned"]), ([], 0))

    def test_a_dry_run_counts_the_problem_re_asks(self):
        self.missed_as_is()
        r = self.run_city("philadelphia", None, dry_run=True)
        self.assertEqual((r["planned"], r["problemPlanned"]), (1, 1))

    def test_changed_facts_clear_the_reason(self):
        rows = [self.row("philadelphia", 1)]
        self.write("philadelphia", rows, {rows[0]["key"]: self.record(rows[0], headlineVersion=ls.HEADLINE_VERSION,
                                                                      headlineNone="no fact fits")})
        rows[0]["description"] = self.TEXT + " New windows."
        self.write("philadelphia", rows, ls.load_store(self.cache, "philadelphia"))
        self.run_city("philadelphia", self.backend("Two-car garage"), headlines=False)
        self.assertNotIn("headlineNone", ls.load_store(self.cache, "philadelphia")["1 PHILADELPHIA ST"])

    def test_dry_run_counts_without_writing(self):
        rows = [self.row("philadelphia", 1)]
        self.write("philadelphia", rows, {rows[0]["key"]: self.record(rows[0], headlineVersion=ls.HEADLINE_VERSION)})
        before = (self.cache / "summaries" / "philadelphia.json").read_text()
        out = self.run_main(None, "--dry-run", "--headline-places", "philadelphia,norfolk")
        self.assertIn("philadelphia: ", out)
        self.assertIn("headlines in the last 30 days: 1 listings, 0 written, 1 composed from facts, 0 waiting", out)
        self.assertRegex(out, r"norfolk: .*summaries from facts and 2 headlines")
        self.assertRegex(out, r"nyc: .*summaries from facts and 0 headlines")
        self.assertEqual((self.cache / "summaries" / "philadelphia.json").read_text(), before)

    def test_default_order_puts_the_first_places_first_when_the_cap_binds(self):
        self.run_main(self.backend("Three units, sold as-is"), "--batch", "1", "--headline-max", "3")
        self.assertEqual((len(self.tried("philadelphia")), len(self.tried("norfolk")), len(self.tried("nyc"))), (2, 1, 0))
        self.assertEqual(self.tried("norfolk"), ["2 NORFOLK ST"])           # newest first

    def test_headline_places_ask_only_those_in_that_order(self):
        out = self.run_main(self.backend("Three units, sold as-is"), "--batch", "1", "--headline-max", "3",
                            "--headline-places", "nyc,norfolk")
        self.assertEqual((len(self.tried("philadelphia")), len(self.tried("norfolk")), len(self.tried("nyc"))), (0, 1, 2))
        self.assertRegex(out, r"nyc: .*headlines: 2 asked, 2 written by the model, 0 composed from facts, none: none")

    def test_the_cap_defaults_to_the_constant(self):
        with mock.patch.object(ls, "HEADLINE_MAX", 1):
            self.run_main(self.backend("Three units, sold as-is"), "--batch", "1")
        self.assertEqual(self.tried("philadelphia"), ["2 PHILADELPHIA ST"])

    def test_places_restrict_the_facts_pass_in_their_order(self):
        for city in self.PLACES:        # a new listing waiting for facts in every place
            rows = [self.row(city, 3, f"Home in {city} with a two-car garage and a deck out back.")]
            self.write(city, rows, {})
        be = FakeBackend(facts_from_text)
        self.run_main(be, "--batch", "1", "--places", "norfolk,philadelphia", "--headline-max", "0")
        self.assertEqual([re.search(r"in ([a-z]+) with", m["listings"][0]["text"]).group(1) for m in be.messages],
                         ["norfolk", "philadelphia"])

    def test_unknown_places_are_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_main(None, "--dry-run", "--headline-places", "philadelphia,atlantis")


class Command(unittest.TestCase):
    def test_no_tools_and_the_model_flag(self):
        cmd = ls.SummaryCLI(model="sonnet").command()
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertIn("--no-session-persistence", cmd)
        self.assertNotIn("Read(./**)", cmd)


if __name__ == "__main__":
    unittest.main()
