import json
import unittest

import stands as s

EVENT_URL = "https://www.district.in/events/lmla-2nd-odi-buy-tickets"


def page(offers: list[dict]) -> str:
    event = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": "LM/LA - 2nd ODI",
        "offers": [{"@type": "Offer", "url": EVENT_URL, "priceCurrency": "INR", **o}
                   for o in offers],
    }
    faq = {"@type": "FAQPage", "mainEntity": []}
    return (
        "<html><head>"
        f'<script type="application/ld+json">{json.dumps(event)}</script>'
        f'<script type="application/ld+json">{json.dumps(faq)}</script>'
        '<script type="application/ld+json">{broken json</script>'
        "</head><body></body></html>"
    )


SOLD = "http://schema.org/SoldOut"
IN = "http://schema.org/InStock"

REAL_SHAPE = page([
    {"name": "A Stand", "availability": SOLD, "price": 2500},
    {"name": "Shanta Rangaswamy -B Stand", "availability": SOLD, "price": 3000},
    {"name": "BS Chandrshekhar P Terrace", "availability": SOLD, "price": 15000},
    {"name": "D Corporate Box 1", "availability": SOLD, "price": 3500},
])


class ParseOffersTest(unittest.TestCase):
    def test_parses_all_offers_from_ld_json(self):
        offers = s.parse_offers(REAL_SHAPE, EVENT_URL)
        self.assertEqual(len(offers), 4)
        b = offers[1]
        self.assertEqual(b.name, "Shanta Rangaswamy -B Stand")
        self.assertEqual(b.price, 3000)
        self.assertFalse(b.available)
        self.assertEqual(b.event_url, EVENT_URL)

    def test_instock_and_limited_count_as_available(self):
        html = page([{"name": "B Stand", "availability": IN, "price": 3000},
                     {"name": "C Stand", "availability": "https://schema.org/LimitedAvailability",
                      "price": 3000}])
        self.assertTrue(all(o.available for o in s.parse_offers(html, EVENT_URL)))

    def test_single_offer_object_not_list(self):
        event = {"@type": "Event", "offers": {"@type": "Offer", "name": "C Stand",
                                              "availability": IN, "price": "2,750"}}
        html = f'<script type="application/ld+json">{json.dumps(event)}</script>'
        [offer] = s.parse_offers(html, EVENT_URL)
        self.assertEqual(offer.price, 2750)

    def test_list_valued_type(self):
        event = {"@type": "Event", "offers": [{"@type": ["Offer"], "name": "C Stand",
                                               "availability": IN, "price": 3000}]}
        html = f'<script type="application/ld+json">{json.dumps(event)}</script>'
        self.assertEqual(len(s.parse_offers(html, EVENT_URL)), 1)

    def test_no_offers_returns_empty(self):
        self.assertEqual(s.parse_offers("<html></html>", EVENT_URL), [])

    def test_offer_without_price_is_skipped(self):
        html = page([{"name": "B Stand", "availability": IN}])
        self.assertEqual(s.parse_offers(html, EVENT_URL), [])


class StandMatchTest(unittest.TestCase):
    def test_b_stand_matches_district_naming(self):
        self.assertTrue(s.stand_matches("Shanta Rangaswamy -B Stand", "B Stand"))
        self.assertTrue(s.stand_matches("B stand (Upper)", "B Stand"))

    def test_b_stand_does_not_match_other_stands(self):
        for name in ["BS Chandrshekhar P Terrace", "A Stand", "Bs Chandrshekhar Stand -P Terrace",
                     "Syed Kirmani Stand - P Corporate", "AB Stand"]:
            self.assertFalse(s.stand_matches(name, "B Stand"), name)

    def test_c_stand(self):
        self.assertTrue(s.stand_matches("C Stand", "C Stand"))
        self.assertFalse(s.stand_matches("D Corporate Box 1", "C Stand"))


class PickTargetTest(unittest.TestCase):
    def offers(self, *rows):
        return [s.Offer(name, price, avail, EVENT_URL) for name, price, avail in rows]

    def test_none_when_wanted_stands_sold_out(self):
        offers = self.offers(("Shanta Rangaswamy -B Stand", 3000, False),
                             ("P3 - Block 2", 1000, True))
        self.assertIsNone(s.pick_target(offers, ["B Stand", "C Stand"], 4000))

    def test_picks_available_wanted_stand_under_cap(self):
        offers = self.offers(("Shanta Rangaswamy -B Stand", 3000, True))
        self.assertEqual(s.pick_target(offers, ["B Stand", "C Stand"], 4000).price, 3000)

    def test_respects_price_cap(self):
        offers = self.offers(("B Stand", 4500, True))
        self.assertIsNone(s.pick_target(offers, ["B Stand"], 4000))

    def test_cap_is_inclusive(self):
        offers = self.offers(("B Stand", 4000, True))
        self.assertIsNotNone(s.pick_target(offers, ["B Stand"], 4000))

    def test_preference_order_wins_over_price(self):
        offers = self.offers(("C Stand", 2000, True), ("B Stand", 3000, True))
        self.assertEqual(s.pick_target(offers, ["B Stand", "C Stand"], 4000).name, "B Stand")
        self.assertEqual(s.pick_target(offers, ["C Stand", "B Stand"], 4000).name, "C Stand")

    def test_cheapest_within_same_preference(self):
        offers = self.offers(("B Stand Upper", 3500, True), ("B Stand Lower", 3000, True))
        self.assertEqual(s.pick_target(offers, ["B Stand"], 4000).price, 3000)


class OfferKeyTest(unittest.TestCase):
    def test_key_stable_and_distinct(self):
        a = s.Offer("B Stand", 3000, True, EVENT_URL)
        b = s.Offer("B Stand", 3000, False, EVENT_URL)
        c = s.Offer("C Stand", 3000, True, EVENT_URL)
        self.assertEqual(s.offer_key(a), s.offer_key(b))
        self.assertNotEqual(s.offer_key(a), s.offer_key(c))


if __name__ == "__main__":
    unittest.main()
