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
            {**VALID, "queue_max_hours": 0},
            {**VALID, "queue_max_hours": ab.MAX_QUEUE_HOURS + 1},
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
        self.assertEqual(ab.detect_block("Verify you are human"), "captcha")
        self.assertIsNone(ab.detect_block("Select your stand"))

    def test_detects_payment_page(self):
        self.assertTrue(ab.is_payment_page("Choose payment method UPI Cards Netbanking"))
        self.assertFalse(ab.is_payment_page("Select quantity"))


QUEUE_TEXT = """79,480 People ahead of you

Muthoot Fincorp Series 2nd ODI

You'll be auto-redirected to ticket selection page when it's your turn
Complete your purchase within 10 minutes

Current seat status

Syed Kirmani Stand - P Corporate

₹10000

Available

Grand Terrace

₹5000

Sold out

Shanta Rangaswamy -B Stand

₹3000

Filling fast
"""
QUEUE_URL = ("https://www.district.in/webviews/events/queue/?sid=abc&target="
             "https%3A%2F%2Fwww.district.in%2Fsgw%2Fevents%2Fbuy-page%2Fx")


class QueueTest(unittest.TestCase):
    def test_queue_page_detected_by_url_or_text(self):
        self.assertTrue(ab.is_queue_page("", QUEUE_URL))
        self.assertTrue(ab.is_queue_page(QUEUE_TEXT, "https://www.district.in/x"))
        self.assertFalse(ab.is_queue_page("Select tickets", "https://www.district.in/sgw/buy"))

    def test_queue_is_not_a_block(self):
        self.assertIsNone(ab.detect_block(QUEUE_TEXT))

    def test_people_ahead(self):
        self.assertEqual(ab.people_ahead(QUEUE_TEXT), 79480)
        self.assertEqual(ab.people_ahead("1 Person ahead of you"), 1)
        self.assertIsNone(ab.people_ahead("Select tickets"))

    def test_live_seat_status(self):
        status = ab.live_seat_status(QUEUE_TEXT)
        self.assertEqual(status[0], ("Syed Kirmani Stand - P Corporate", 10000, True))
        self.assertEqual(status[1], ("Grand Terrace", 5000, False))
        self.assertEqual(status[2], ("Shanta Rangaswamy -B Stand", 3000, True))
        self.assertEqual(ab.live_seat_status("no list here"), [])


class UpiTest(unittest.TestCase):
    def test_upi_id_validation(self):
        cfg = ab.validate_config({**VALID, "upi_id": "someone-1@oksbi"})
        self.assertEqual(cfg.upi_id, "someone-1@oksbi")
        self.assertIsNone(ab.validate_config(VALID).upi_id)
        for bad in ["no-at-sign", "a@", "@oksbi", "a b@oksbi", "x@ok sbi"]:
            with self.assertRaises(ValueError, msg=bad):
                ab.validate_config({**VALID, "upi_id": bad})

    def test_max_total_defaults_to_cap_plus_fees(self):
        cfg = ab.validate_config(VALID)  # 2 x 4000
        self.assertEqual(cfg.max_total, int(8000 * (1 + ab.FEE_MARGIN)))
        self.assertEqual(ab.validate_config({**VALID, "max_total": 8500}).max_total, 8500)

    def test_payable_total(self):
        self.assertEqual(ab.payable_total("Tickets ₹6,000\nFee ₹708\nTotal amount ₹6,708"), 6708)
        self.assertEqual(ab.payable_total("Amount payable\n₹ 7,080.00"), 7080)
        self.assertEqual(ab.payable_total("Grand Total: ₹9,440"), 9440)
        self.assertIsNone(ab.payable_total("Choose payment method"))

    def test_upi_send_label(self):
        for ok in ["Verify and Pay", "Pay", "Pay ₹6,708", "Proceed", "Verify & Pay"]:
            self.assertTrue(ab.UPI_SEND_LABEL_RE.match(ok), ok)
        for bad in ["Pay with card", "Netbanking", "Cancel"]:
            self.assertFalse(ab.UPI_SEND_LABEL_RE.match(bad), bad)


class BookingStatusTest(unittest.TestCase):
    def test_success(self):
        for text in ["Booking confirmed! Booking ID: DIS123", "Payment successful",
                     "Your tickets are booked", "Order confirmed"]:
            self.assertEqual(ab.booking_status(text), "success", text)

    def test_failure(self):
        for text in ["Payment failed. Try again", "Transaction declined",
                     "UPI request expired", "Payment cancelled"]:
            self.assertEqual(ab.booking_status(text), "failed", text)

    def test_pending(self):
        self.assertIsNone(ab.booking_status("Waiting for payment approval in your UPI app"))
        self.assertIsNone(ab.booking_status("Order summary. Booking ID: DIS123. Pay ₹6,708"))

    def test_success_wins_over_retry_text(self):
        self.assertEqual(ab.booking_status("Payment successful. Earlier attempt failed"),
                         "success")


class ProfileLockTest(unittest.TestCase):
    def test_lock_symlink_means_in_use(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(ab.profile_in_use(tmp))
            os.symlink("127.0.0.1:+1234", os.path.join(tmp, "lock"))  # dangling, like Firefox
            self.assertTrue(ab.profile_in_use(tmp))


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
