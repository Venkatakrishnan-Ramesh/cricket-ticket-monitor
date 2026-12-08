import json
import unittest
from datetime import datetime

import target as t

NOW = datetime(2026, 12, 8, 16, 0, tzinfo=t.IST)


class TargetMatchTest(unittest.TestCase):
    def test_second_odi_bengaluru_matches(self):
        for text in [
            "IND vs SL 2nd ODI tickets: sale opens on District",
            "India vs Sri Lanka Chinnaswamy tickets released again",
            "KSCA announces fresh ticket sale for India vs Sri Lanka",
            "India vs Sri Lanka ODI in Bengaluru: tickets",
            "IND vs SL second ODI Bangalore ticket booking",
        ]:
            self.assertTrue(t.is_target_match(text), text)

    def test_url_counts(self):
        url = ("https://www.district.in/events/muthoot-fincorp-series-2nd-odi--india-vs-"
               "sri-lanka--bengaluru-buy-tickets")
        self.assertTrue(t.is_target_match("Book now", url))

    def test_other_matches_rejected(self):
        for text in [
            "IND vs SL Pune 3rd T20I Tickets: Price, Booking Date & Guide",
            "Barabati T20 Tickets | India vs Sri Lanka Ticket Prices Announced",
            "IND vs SL 2026, 3rd ODI ticket booking: Narendra Modi Stadium",
            "IND vs SL ODI series 2026 tickets: Prices, guide on how to book",
            "India vs Sri Lanka 1st ODI tickets Guwahati",
        ]:
            self.assertFalse(t.is_target_match(text), text)

    def test_bengaluru_wins_over_series_listing(self):
        text = "IND vs SL ODI series: 1st ODI Guwahati, 2nd ODI Bengaluru tickets on sale"
        self.assertTrue(t.is_target_match(text))


class SaleTimeTest(unittest.TestCase):
    def at(self, day, hour, minute=0):
        return datetime(2026, 12, day, hour, minute, tzinfo=t.IST)

    def test_month_day_then_time(self):
        text = "Tickets for the 2nd ODI go on sale on December 10 at 11 AM on District"
        self.assertEqual(t.extract_sale_time(text, NOW), self.at(10, 11))

    def test_day_month_with_minutes(self):
        self.assertEqual(t.extract_sale_time("Sale opens 10th Dec, 6:30 PM", NOW),
                         self.at(10, 18, 30))

    def test_time_before_date(self):
        self.assertEqual(t.extract_sale_time("Ticket sale from 7 p.m. on Dec 11", NOW),
                         self.at(11, 19))

    def test_twelve_noon_and_midnight(self):
        self.assertEqual(t.extract_sale_time("Booking opens Dec 10, 12 PM", NOW),
                         self.at(10, 12))
        self.assertEqual(t.extract_sale_time("Booking opens Dec 10, 12 AM", NOW),
                         self.at(10, 0))

    def test_needs_sale_context(self):
        self.assertIsNone(t.extract_sale_time("Gill fit for ODI on Dec 16 at 2 PM", NOW))

    def test_past_or_dateless_is_none(self):
        self.assertIsNone(t.extract_sale_time("Sale opened on Dec 6 at 11 AM", NOW))
        self.assertIsNone(t.extract_sale_time("Sale opens at 11 AM", NOW))
        self.assertIsNone(t.extract_sale_time("Sale opens December 10", NOW))

    def test_match_start_is_not_a_sale_time(self):
        self.assertIsNone(t.extract_sale_time(
            "IND vs SL 2nd ODI tickets for the Dec 16 match at 2 PM", NOW))

    def test_relative_days(self):
        self.assertEqual(t.extract_sale_time("Tickets drop tomorrow 6 pm", NOW), self.at(9, 18))
        self.assertEqual(t.extract_sale_time("Sale live today at 8 PM", NOW), self.at(8, 20))
        self.assertIsNone(t.extract_sale_time("Sale live today at 9 AM", NOW))  # already past

    def test_earliest_of_several(self):
        text = "Member sale opens Dec 12 at 10 AM. Public sale opens Dec 10 at 11 AM."
        self.assertEqual(t.extract_sale_time(text, NOW), self.at(10, 11))


class DistrictSaleStartTest(unittest.TestCase):
    def page(self, offers):
        event = {"@type": "Event", "offers": offers}
        return f'<script type="application/ld+json">{json.dumps(event)}</script>'

    def test_valid_from(self):
        html = self.page([{"@type": "Offer", "name": "B", "price": 3000,
                           "validFrom": "2026-12-10T05:30:00.000Z"}])
        self.assertEqual(t.district_sale_start(html, NOW),
                         datetime(2026, 12, 10, 11, 0, tzinfo=t.IST))

    def test_past_valid_from_ignored(self):
        html = self.page([{"@type": "Offer", "validFrom": "2026-12-05T05:30:00Z"}])
        self.assertIsNone(t.district_sale_start(html, NOW))

    def test_missing(self):
        self.assertIsNone(t.district_sale_start("<html></html>", NOW))


if __name__ == "__main__":
    unittest.main()
