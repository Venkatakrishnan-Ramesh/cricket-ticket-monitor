import unittest

import autobook as ab

VALID = {
    "enabled": True,
    "events": ["https://www.district.in/events/lmla-2nd-odi-buy-tickets"],
    "stands": ["B Stand", "C Stand"],
    "quantity": 2,
    "max_price_per_ticket": 4000,
}


class ConfigTest(unittest.TestCase):
    def test_valid_config_gets_defaults(self):
        cfg = ab.validate_config(VALID)
        self.assertEqual(cfg.quantity, 2)
        self.assertEqual(cfg.stands, ("B Stand", "C Stand"))
        self.assertGreater(cfg.hold_minutes, 0)
        self.assertGreater(cfg.cooldown_minutes, 0)

    def test_rejects_bad_values(self):
        bad = [
            {**VALID, "quantity": 0},
            {**VALID, "quantity": ab.MAX_QUANTITY + 1},
            {**VALID, "max_price_per_ticket": 0},
            {**VALID, "stands": []},
            {**VALID, "events": []},
            {**VALID, "events": ["http://www.district.in/x"]},
            {**VALID, "events": ["https://evil.example/district.in"]},
            {**VALID, "hold_minutes": ab.MAX_HOLD_MINUTES + 1},
            {**VALID, "hold_minutes": 15, "cooldown_minutes": 15},
        ]
        for cfg in bad:
            with self.assertRaises(ValueError, msg=cfg):
                ab.validate_config(cfg)

    def test_missing_block_raises(self):
        with self.assertRaises(ValueError):
            ab.validate_config(None)


class CooldownTest(unittest.TestCase):
    def test_first_time_triggers(self):
        self.assertTrue(ab.should_trigger("k", {}, now=1000.0, cooldown_minutes=10))

    def test_within_cooldown_skips(self):
        state = {"k": 1000.0}
        self.assertFalse(ab.should_trigger("k", state, now=1000.0 + 599, cooldown_minutes=10))

    def test_after_cooldown_triggers_again(self):
        state = {"k": 1000.0}
        self.assertTrue(ab.should_trigger("k", state, now=1000.0 + 601, cooldown_minutes=10))

    def test_default_cooldown_exceeds_hold(self):
        cfg = ab.validate_config(VALID)
        self.assertGreater(cfg.cooldown_minutes, cfg.hold_minutes)

    def test_reached_payment_stops_watcher(self):
        self.assertTrue(ab.is_booked({ab.BOOKED_KEY: "2026-12-08 12:00"}))
        self.assertFalse(ab.is_booked({"k": 1.0}))


class GuardTest(unittest.TestCase):
    def test_payment_labels_are_forbidden(self):
        for label in ["Pay ₹6,000", "PAY NOW", "Place order", "Confirm payment",
                      "Make Payment", "Pay securely", "PayNow", "Paynow ₹6000"]:
            self.assertTrue(ab.is_forbidden_label(label), label)

    def test_payment_url_detected(self):
        self.assertTrue(ab.is_payment_page("", "https://www.district.in/payments/abc"))
        self.assertTrue(ab.is_payment_page("", "https://pay.district.in/x"))
        self.assertFalse(ab.is_payment_page("", "https://www.district.in/events/x"))

    def test_quantity_read_back(self):
        self.assertTrue(ab.shows_quantity("B Stand\n₹3,000\n−\n2\n+", 2))
        self.assertFalse(ab.shows_quantity("B Stand\n₹3,000\n−\n1\n+", 2))
        self.assertFalse(ab.shows_quantity("B Stand ₹3,000", 2))

    def test_proceed_label_anchored(self):
        for ok in ["Proceed", "Continue", "Next", "Proceed to checkout", "Checkout"]:
            self.assertTrue(ab.PROCEED_LABEL_RE.match(ok), ok)
        for bad in ["Next slide", "Continue with Google", "Continue Booking"]:
            self.assertFalse(ab.PROCEED_LABEL_RE.match(bad), bad)

    def test_navigation_labels_are_allowed(self):
        for label in ["Book tickets", "Proceed", "Continue", "Add", "+", "Buy now"]:
            self.assertFalse(ab.is_forbidden_label(label), label)

    def test_detects_captcha_and_queue(self):
        self.assertEqual(ab.detect_block("Please complete the CAPTCHA"), "captcha")
        self.assertEqual(ab.detect_block("You are in the queue. Est wait 4 min"), "queue")
        self.assertEqual(ab.detect_block("Verify you are human"), "captcha")
        self.assertIsNone(ab.detect_block("Select your stand"))

    def test_detects_payment_page(self):
        self.assertTrue(ab.is_payment_page("Choose payment method UPI Cards Netbanking"))
        self.assertFalse(ab.is_payment_page("Select quantity"))


class CtaStateTest(unittest.TestCase):
    def test_book_button(self):
        self.assertEqual(ab.cta_state(["Login", "Book tickets", "Continue Booking"]), "book")
        self.assertEqual(ab.cta_state(["Buy now"]), "book")

    def test_logged_out(self):
        self.assertEqual(ab.cta_state(["Events", "Login", "View image", "Continue Booking"]),
                         "login")

    def test_sold_out_or_not_on_sale(self):
        self.assertEqual(ab.cta_state(["Login", "Notify me", "Continue Booking"]), "sold_out")
        self.assertEqual(ab.cta_state(["Sold out"]), "sold_out")

    def test_modal_continue_booking_is_not_a_book_button(self):
        self.assertIsNone(ab.cta_state(["Continue Booking", "Okay"]))


if __name__ == "__main__":
    unittest.main()
