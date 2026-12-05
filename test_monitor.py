import unittest

import monitor as m

KSCA_SALE_HTML = """
<html><body>
<a href="https://ticketgenie.in/member/india-vs-sri-lanka-2nd-odi-bengaluru-Dec16-2026/530">
  Book tickets</a>
<a href="/news/">News</a>
</body></html>
"""

KSCA_NEWS_HTML = """
<html><body><p>Team India arrives in Bengaluru ahead of the India vs Sri Lanka ODI.</p>
<script>var x = "India vs Sri Lanka tickets";</script></body></html>
"""

UNRELATED_HTML = "<p>Born to Sri Lankan Tamil refugee parents, she sings.</p>"

RSS = """<rss><channel>
<item><title>India vs Sri Lanka 2nd ODI tickets: sale opens Dec 8 on District</title>
<link>https://news.example/a</link></item>
<item><title>India vs Sri Lanka: Gill fit for Bengaluru ODI</title>
<link>https://news.example/b</link></item>
</channel></rss>"""


class MatchRegexTest(unittest.TestCase):
    def test_matches_common_spellings(self):
        for text in ["India vs Sri Lanka", "IND v SL", "india-vs-sri-lanka-2nd-odi",
                     "IND vs. SL", "ind-vs-sl", "India versus Sri Lanka"]:
            self.assertTrue(m.is_match_mention(text), text)

    def test_ignores_unrelated_sri_lanka_text(self):
        self.assertFalse(m.is_match_mention("Sri Lankan Tamil refugee parents"))
        self.assertFalse(m.is_match_mention("India vs West Indies"))
        self.assertFalse(m.is_match_mention("indvsslow"))


class HtmlSignalTest(unittest.TestCase):
    def test_ticket_link_is_urgent(self):
        signals = m.extract_html_signals(KSCA_SALE_HTML, "https://www.ksca.cricket/")
        links = [s for s in signals if "ticketgenie" in s.url]
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0].is_ticket)
        self.assertEqual(m.alert_priority(links[0], "html"), m.PRIORITY_URGENT)

    def test_news_text_is_info_and_scripts_ignored(self):
        signals = m.extract_html_signals(KSCA_NEWS_HTML, "https://www.ksca.cricket/news/")
        self.assertEqual(len(signals), 1)
        self.assertFalse(signals[0].is_ticket)
        self.assertEqual(m.alert_priority(signals[0], "html"), m.PRIORITY_INFO)

    def test_unrelated_page_has_no_signals(self):
        self.assertEqual(m.extract_html_signals(UNRELATED_HTML, "https://x/"), [])


class RssSignalTest(unittest.TestCase):
    def test_only_ticket_headlines(self):
        signals = m.extract_rss_signals(RSS)
        self.assertEqual([s.url for s in signals], ["https://news.example/a"])


class DedupeAndBaselineTest(unittest.TestCase):
    def test_select_new_skips_seen(self):
        a = m.Signal("a", "t", "u", False)
        b = m.Signal("b", "t", "u", True)
        self.assertEqual(m.select_new([a, b], {"a"}), [b])

    def test_baseline_alerts_only_ticket_links(self):
        ticket = m.Signal("a", "t", "u", True)
        info = m.Signal("b", "t", "u", False)
        self.assertTrue(m.should_alert(ticket, "html", is_baseline=True))
        self.assertFalse(m.should_alert(info, "html", is_baseline=True))
        self.assertFalse(m.should_alert(ticket, "rss", is_baseline=True))
        self.assertTrue(m.should_alert(info, "html", is_baseline=False))


class DuplicateUrlTest(unittest.TestCase):
    def test_same_ticket_url_from_two_pages_alerts_once(self):
        sent, opened = [], []
        orig = (m.fetch, m.notify, m.open_in_browser)
        m.fetch = lambda url: KSCA_SALE_HTML
        m.notify = lambda c, t, msg, p, click="": sent.append(click)
        m.open_in_browser = lambda c, u: opened.append(u)
        try:
            state = {}
            for name in ("KSCA home", "KSCA news"):
                m.check_source({"name": name, "kind": "html", "url": "https://k/"}, state, {})
        finally:
            m.fetch, m.notify, m.open_in_browser = orig
        self.assertEqual(len(opened), 1)
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
