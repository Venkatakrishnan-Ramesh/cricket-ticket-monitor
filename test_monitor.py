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


OTHER_MATCH_RSS = """<rss><channel>
<item><title>IND vs SL Pune 3rd T20I Tickets: Price, Booking Date &amp; Guide</title>
<link>https://news.example/pune</link></item>
<item><title>India vs Sri Lanka 2nd ODI Bengaluru tickets: fresh sale opens Dec 10 at 11 AM</title>
<link>https://news.example/blr</link></item>
</channel></rss>"""


class TargetFilterAndScheduleTest(unittest.TestCase):
    def run_source(self, body, kind="rss", existing_state=None):
        sent, scheduled = [], []
        orig = (m.fetch, m.notify, m.open_in_browser, m.schedule_queue_join, m._now)
        from datetime import datetime
        import target
        m._now = lambda: datetime(2026, 12, 8, 16, 0, tzinfo=target.IST)
        m.fetch = lambda url: body
        m.notify = lambda c, t, msg, p, click="": sent.append(t)
        m.open_in_browser = lambda c, u: None
        m.schedule_queue_join = lambda c, when, url, state: scheduled.append((when, url))
        state = existing_state or {"News": {"seen": [], "failures": 0, "baselined": True}}
        try:
            m.check_source({"name": "News", "kind": kind, "url": "https://n/"}, state, {})
        finally:
            m.fetch, m.notify, m.open_in_browser, m.schedule_queue_join, m._now = orig
        return sent, scheduled

    def test_other_matches_are_not_alerted(self):
        sent, _ = self.run_source(OTHER_MATCH_RSS)
        self.assertEqual(len(sent), 1)
        self.assertIn("News", sent[0])

    def test_sale_time_in_headline_schedules_join(self):
        _, scheduled = self.run_source(OTHER_MATCH_RSS)
        self.assertEqual(len(scheduled), 1)
        when, url = scheduled[0]
        self.assertEqual((when.month, when.day, when.hour), (12, 10, 11))


class ScheduleCommandTest(unittest.TestCase):
    def test_builds_systemd_run_two_minutes_early(self):
        from datetime import datetime
        import target
        when = datetime(2026, 12, 10, 11, 0, tzinfo=target.IST)
        cmd = m.queue_join_command(when, "https://www.district.in/events/x", "/py")
        self.assertIn("--on-calendar=2026-12-10 10:58:00 Asia/Kolkata", cmd)
        self.assertEqual(cmd[-3:], ["--queue-now", "--event", "https://www.district.in/events/x"])
        self.assertTrue(any(a.startswith("--unit=tix-join-202612101100") for a in cmd))

    def test_reminder_commands_30_and_10_min_before(self):
        from datetime import datetime
        import target
        when = datetime(2026, 12, 10, 11, 0, tzinfo=target.IST)
        cmds = m.reminder_commands(when, "/py")
        calendars = [a for c in cmds for a in c if a.startswith("--on-calendar=")]
        self.assertEqual(calendars, ["--on-calendar=2026-12-10 10:30:00 Asia/Kolkata",
                                     "--on-calendar=2026-12-10 10:50:00 Asia/Kolkata"])
        self.assertTrue(all("--remind" in c for c in cmds))

    def test_past_reminders_skipped(self):
        from datetime import datetime
        import target
        when = datetime(2026, 12, 10, 11, 0, tzinfo=target.IST)
        orig = m._now
        m._now = lambda: datetime(2026, 12, 10, 10, 45, tzinfo=target.IST)
        try:
            self.assertEqual(len(m.reminder_commands(when, "/py")), 1)
        finally:
            m._now = orig


if __name__ == "__main__":
    unittest.main()
