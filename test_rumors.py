import json
import unittest
from datetime import datetime, timedelta

import rumors as r
import target

NOW = datetime(2026, 12, 8, 16, 0, tzinfo=target.IST)
SALE = datetime(2026, 12, 10, 11, 0, tzinfo=target.IST)


def claim(text="2nd ODI Bengaluru tickets drop Dec 10 at 11 AM", source="reddit",
          claimed=SALE):
    return r.Claim(key="k", text=text, url="https://reddit.com/x", source=source,
                   claimed_time=claimed, first_seen=NOW.timestamp())


def ev(kind, supports, when=None, name="District"):
    return r.Evidence(source=name, kind=kind, supports=supports, detail="d", sale_time=when)


class ParseInputsTest(unittest.TestCase):
    def test_ntfy_poll_lines(self):
        body = "\n".join([
            json.dumps({"id": "a1", "event": "message", "time": 1, "message": "tix Dec 10 11am"}),
            json.dumps({"id": "a2", "event": "keepalive", "time": 2}),
            json.dumps({"id": "a3", "event": "message", "time": 3, "message": "",
                        "attachment": {"url": "https://i.example/p.jpg"}, "title": "insta"}),
            "not json",
        ])
        msgs = r.parse_ntfy_messages(body)
        self.assertEqual([m["id"] for m in msgs], ["a1", "a3"])
        self.assertEqual(msgs[1]["text"], "insta https://i.example/p.jpg")

    def test_reddit_atom(self):
        atom = """<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><title>IND vs SL 2nd ODI Chinnaswamy tickets dropping Dec 10 11 AM?</title>
          <link href="https://www.reddit.com/r/bangalore/comments/abc/"/></entry>
        <entry><title>Best biryani in Indiranagar</title>
          <link href="https://www.reddit.com/r/bangalore/comments/def/"/></entry>
        </feed>"""
        posts = r.parse_reddit_atom(atom)
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0][1], "https://www.reddit.com/r/bangalore/comments/abc/")

    def test_reddit_claims_only_for_our_match_with_ticket_talk(self):
        posts = [("IND vs SL 2nd ODI Chinnaswamy tickets dropping Dec 10 11 AM?", "u1"),
                 ("Best biryani in Indiranagar", "u2"),
                 ("India vs Sri Lanka Pune T20I tickets", "u3")]
        claims = r.claims_from_posts(posts, "reddit", NOW)
        self.assertEqual([c.url for c in claims], ["u1"])
        self.assertEqual(claims[0].claimed_time, SALE)

    def test_user_shared_claim_assumed_about_our_match(self):
        c = r.claim_from_user("Tickets live tomorrow 6 pm!! Dec 9", NOW)
        self.assertEqual(c.source, "you")
        self.assertEqual(c.claimed_time, datetime(2026, 12, 9, 18, 0, tzinfo=target.IST))


class VerdictTest(unittest.TestCase):
    def test_official_support_confirms(self):
        v = r.verdict(claim(), [ev("official", True, SALE)])
        self.assertEqual(v.label, "CONFIRMED")
        self.assertEqual(v.sale_time, SALE)

    def test_official_different_time_contradicts_but_keeps_official_time(self):
        official = SALE + timedelta(hours=7)
        v = r.verdict(claim(), [ev("official", False, official)])
        self.assertEqual(v.label, "CONTRADICTED")
        self.assertEqual(v.sale_time, official)

    def test_two_distinct_news_outlets_make_it_likely(self):
        evidence = [ev("news", True, SALE, "Times"), ev("news", True, SALE, "Hindu")]
        self.assertEqual(r.verdict(claim(), evidence).label, "LIKELY")

    def test_one_outlet_or_duplicates_stay_unconfirmed(self):
        evidence = [ev("news", True, SALE, "Times"), ev("news", True, SALE, "Times")]
        v = r.verdict(claim(), evidence)
        self.assertEqual(v.label, "UNCONFIRMED")
        self.assertIsNone(v.sale_time)

    def test_nothing_found(self):
        self.assertEqual(r.verdict(claim(), []).label, "UNCONFIRMED")

    def test_official_beats_news(self):
        evidence = [ev("news", True, SALE, "A"), ev("news", True, SALE, "B"),
                    ev("official", False, SALE + timedelta(days=1))]
        self.assertEqual(r.verdict(claim(), evidence).label, "CONTRADICTED")


class TimeMatchTest(unittest.TestCase):
    def test_within_tolerance(self):
        self.assertTrue(r.same_sale_time(SALE, SALE + timedelta(minutes=30)))
        self.assertFalse(r.same_sale_time(SALE, SALE + timedelta(minutes=31)))

    def test_unknown_claim_time_matches_any(self):
        self.assertTrue(r.same_sale_time(None, SALE))


class ExpiryTest(unittest.TestCase):
    def test_expires_after_claimed_time_plus_hour(self):
        c = claim()
        self.assertFalse(r.is_expired(c, SALE + timedelta(minutes=59)))
        self.assertTrue(r.is_expired(c, SALE + timedelta(minutes=61)))

    def test_timeless_claim_expires_after_two_days(self):
        c = claim(claimed=None)
        self.assertFalse(r.is_expired(c, NOW + timedelta(hours=47)))
        self.assertTrue(r.is_expired(c, NOW + timedelta(hours=49)))

    def test_claim_roundtrip(self):
        c = claim()
        self.assertEqual(r.Claim.from_dict(c.to_dict()), c)


if __name__ == "__main__":
    unittest.main()
