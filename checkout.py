"""Playwright checkout driver: event page -> stand -> quantity -> proceed, then STOP.

Uses a persistent Firefox profile (log in once with `autobook.py --login`).
Every click goes through `safe_click`, which refuses payment buttons and
unlabeled buttons. On any CAPTCHA, queue, missing element or error it alerts
you and leaves the browser open on the current step so you can finish by hand.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Error as PwError, Locator, Page, sync_playwright

import monitor
import stands
from autobook import (BOOK_LABEL_RE, PROCEED_LABEL_RE, UPI_SEND_LABEL_RE, AutobookConfig,
                      booking_status, cta_state, payable_total,
                      detect_block, is_forbidden_label, is_payment_page, is_queue_page,
                      live_seat_status, people_ahead, shows_quantity)
from stands import Offer

NAG_SECONDS = 60
QUEUE_POLL_MS = 20_000
QUEUE_PUSH_SECONDS = 600

STEP_TIMEOUT_MS = 15_000
PAGE_SETTLE_MS = 3_000
SHOTS_DIR = monitor.BASE_DIR / "autobook-shots"
ADD_LABEL_RE = re.compile(r"^\s*(?:\+|add|increase(?:\s+quantity)?|add\s+ticket)\s*$",
                          re.IGNORECASE)
MAX_EXTRA_STEPS = 2  # e.g. attendee details / review before the payment page
POLL_SECONDS = 5


class HandOver(Exception):
    """Stop automating; the human takes over in the open browser."""


def _shot(page: Page | None, name: str) -> str:
    if page is None:
        return "none"
    SHOTS_DIR.mkdir(exist_ok=True)
    path = SHOTS_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
    except PwError as err:  # screenshot is best-effort evidence, never fatal
        print(f"[warn] screenshot {name}: {err}", file=sys.stderr)
    return path.name


def _all_text(page: Page) -> str:
    """Body text of the page and every frame (payment widgets live in iframes)."""
    parts = []
    for frame in page.frames:
        try:
            parts.append(frame.inner_text("body", timeout=STEP_TIMEOUT_MS))
        except PwError:
            continue
    return "\n".join(parts)


def _frame_urls(page: Page) -> str:
    return " ".join(frame.url for frame in page.frames)


def _check_page(page: Page, step: str) -> None:
    block = detect_block(_all_text(page))
    if block:
        raise HandOver(f"{block} shown at step '{step}'")


def _label(target: Locator) -> str:
    parts = [target.inner_text(timeout=STEP_TIMEOUT_MS)]
    parts += [target.get_attribute(attr) for attr in ("aria-label", "title", "value")]
    return " ".join(p.strip() for p in parts if p and p.strip())


def safe_click(page: Page, locator: Locator, step: str) -> None:
    try:
        target = locator.filter(visible=True).first
        target.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
        label = _label(target)
    except PwError as err:
        raise HandOver(f"could not find element for step '{step}'") from err
    if not label:
        raise HandOver(f"refused to click an unlabeled element at step '{step}'")
    if is_forbidden_label(label):
        raise HandOver(f"refused to click payment button '{label}' at step '{step}'")
    try:
        target.click(timeout=STEP_TIMEOUT_MS)
        page.wait_for_load_state("domcontentloaded")
    except PwError as err:
        raise HandOver(f"click failed at step '{step}': {str(err).splitlines()[0]}") from err
    print(f"[step] {step}: clicked '{label[:40]}'")
    _check_page(page, step)


def _select_stand(page: Page, offer: Offer) -> Locator:
    name = page.get_by_text(offer.name, exact=False)
    safe_click(page, name, f"select stand {offer.name}")
    # nearest ancestor of the stand name that also holds buttons = the stand's row/card
    return name.filter(visible=True).first.locator("xpath=ancestor::*[.//button][1]")


def _set_quantity(page: Page, row: Locator, quantity: int) -> None:
    add = row.get_by_role("button", name=ADD_LABEL_RE)
    for clicks in range(quantity + 1):
        if shows_quantity(row.inner_text(timeout=STEP_TIMEOUT_MS), quantity):
            return
        if clicks == quantity:
            break
        safe_click(page, add, f"quantity click {clicks + 1}")
    raise HandOver(f"could not confirm quantity {quantity} in the stand row")


def _at_payment(page: Page) -> bool:
    return is_payment_page(_all_text(page), f"{page.url} {_frame_urls(page)}")


def wait_in_queue(page: Page, config: dict, cfg: AutobookConfig) -> list:
    """Hold our single place in District's queue until it redirects us. Never skips it.

    Returns the last live seat status seen on the queue page.
    """
    status: list = []
    deadline = time.time() + cfg.queue_max_hours * 3600
    last_push = 0.0
    while is_queue_page(_all_text(page), page.url):
        text = _all_text(page)
        if detect_block(text):
            raise HandOver("CAPTCHA shown while in queue: solve it in the open window")
        status = live_seat_status(text) or status
        if time.time() - last_push >= QUEUE_PUSH_SECONDS:
            ahead = people_ahead(text)
            wanted = stands.pick_target(_offers(status, page.url), list(cfg.stands),
                                        cfg.max_price_per_ticket)
            monitor.notify(config, f"In queue: {ahead if ahead is not None else '?'} ahead",
                           "Bot is holding your place. Wanted stand currently "
                           f"{'AVAILABLE: ' + wanted.name if wanted else 'sold out'}.",
                           monitor.PRIORITY_INFO, page.url)
            last_push = time.time()
        if time.time() > deadline:
            raise HandOver(f"still in queue after {cfg.queue_max_hours} h; place left open")
        page.wait_for_timeout(QUEUE_POLL_MS)
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(PAGE_SETTLE_MS)
    print(f"[step] through the queue: {page.url}")
    return status


def _offers(status: list, url: str) -> list[Offer]:
    return [Offer(name, price, available, url) for name, price, available in status]


def _wait_and_click_book(page: Page, step: str) -> None:
    """Wait for 'Book tickets' button to appear, then click it.

    Polls every 10s for up to 2 min (sale countdown becomes live).
    """
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1_000)
            for btn in page.get_by_role("button").filter(visible=True).all():
                try:
                    label = _label(btn)
                    if BOOK_LABEL_RE.search(label):
                        safe_click(page, btn, step)
                        return
                except:
                    continue
        except PwError:
            pass
        if time.time() > deadline - 10:
            raise HandOver("Book button never appeared (sale did not start)")
        page.wait_for_timeout(10_000)
        page.reload(wait_until="domcontentloaded")


def _choose_after_queue(cfg: AutobookConfig, status: list, fallback: Offer) -> Offer:
    if not status:
        return fallback
    chosen = stands.pick_target(_offers(status, fallback.event_url), list(cfg.stands),
                                cfg.max_price_per_ticket)
    if chosen:
        return chosen
    open_now = ", ".join(f"{n} ₹{p}" for n, p, ok in status if ok)[:200] or "none"
    raise HandOver(f"through the queue but no wanted stand at ≤₹{cfg.max_price_per_ticket}. "
                   f"Open now: {open_now}. You have ~10 min to pick in the open window")


def drive(page: Page, config: dict, cfg: AutobookConfig, offer: Offer, dry_run: bool) -> None:
    page.goto(offer.event_url, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS * 2)
    page.wait_for_timeout(PAGE_SETTLE_MS)  # client-rendered CTA appears after hydration
    _check_page(page, "open event")
    state = cta_state(page.get_by_role("button").filter(visible=True).all_inner_texts())
    if state == "login":
        raise HandOver("not logged in: run `autobook.py --login` once")
    if state == "sold_out":
        raise HandOver("page shows Notify me / Sold out (not bookable right now)")
    _wait_and_click_book(page, "book button")
    page.wait_for_timeout(PAGE_SETTLE_MS)
    if is_queue_page(_all_text(page), page.url):
        status = wait_in_queue(page, config, cfg)
        offer = _choose_after_queue(cfg, status, offer)
        monitor.notify(config, f"THROUGH QUEUE: grabbing {offer.name}",
                       "10-minute window started. Get your phone ready to pay.",
                       monitor.PRIORITY_URGENT, page.url)
    row = _select_stand(page, offer)
    _set_quantity(page, row, cfg.quantity)
    _shot(page, "cart")
    if dry_run:
        raise HandOver("probe finished before final proceed (dry run)")
    proceed = page.get_by_role("button", name=PROCEED_LABEL_RE)
    safe_click(page, proceed, "proceed")
    for step in range(MAX_EXTRA_STEPS):
        page.wait_for_timeout(PAGE_SETTLE_MS)
        if _at_payment(page):
            return
        safe_click(page, proceed, f"proceed (extra step {step + 1})")
    page.wait_for_timeout(PAGE_SETTLE_MS)
    if not _at_payment(page):
        raise HandOver("did not reach the payment page")


UPI_OPTION_RE = re.compile(r"^\s*(?:upi(?:\s*id)?|(?:pay\s*)?(?:via|using|with)\s*upi(?:\s*id)?|"
                           r"enter\s*upi\s*id|add\s*(?:new\s*)?upi\s*id)\s*$", re.IGNORECASE)
UPI_INPUT_SELECTOR = ("input[placeholder*='UPI' i], input[placeholder*='VPA' i], "
                      "input[placeholder*='@'], input[name*='upi' i], input[name*='vpa' i], "
                      "input[aria-label*='UPI' i], input[id*='upi' i], input[id*='vpa' i]")
SHORT_TIMEOUT_MS = 4_000


def _fill_upi_in_frame(frame, upi_id: str) -> bool:
    option = frame.get_by_text(UPI_OPTION_RE).filter(visible=True)
    if option.count():
        option.first.click(timeout=SHORT_TIMEOUT_MS)
        frame.wait_for_timeout(1_500)
    box = frame.locator(UPI_INPUT_SELECTOR).filter(visible=True)
    if not box.count():
        return False
    box.first.fill(upi_id, timeout=SHORT_TIMEOUT_MS)
    return box.first.input_value(timeout=SHORT_TIMEOUT_MS).strip() == upi_id


def send_upi_request(page: Page, cfg: AutobookConfig) -> int:
    """Send a UPI collect request to the user's UPI app. Money moves only after they enter
    their UPI PIN there. Returns the checked total. Raises HandOver on anything unexpected.
    """
    total = payable_total(_all_text(page))
    if total is None:
        raise HandOver("could not read the total on the payment page")
    if total > cfg.max_total:
        raise HandOver(f"total ₹{total} is above your limit ₹{cfg.max_total}; not sending")
    for frame in page.frames:
        try:
            if not _fill_upi_in_frame(frame, cfg.upi_id):
                continue
            send = frame.get_by_role("button", name=UPI_SEND_LABEL_RE).filter(visible=True)
            if not send.count():
                raise HandOver("UPI ID entered but no Verify/Pay button found")
            label = (send.first.inner_text(timeout=SHORT_TIMEOUT_MS) or "").strip()
            send.first.click(timeout=STEP_TIMEOUT_MS)
            print(f"[step] UPI request: clicked '{label}' for ₹{total}")
            return total
        except PwError as err:
            raise HandOver(f"UPI step failed: {str(err).splitlines()[0]}") from err
    raise HandOver("no UPI ID option on the payment page")


def _hold_open(page: Page | None, minutes: int) -> None:
    deadline = time.time() + minutes * 60
    while page is not None and time.time() < deadline and not page.is_closed():
        time.sleep(POLL_SECONDS)


def _notify_payment(config: dict, cfg: AutobookConfig, offer: Offer, page: Page) -> str:
    """Send the UPI request if configured; otherwise (or if that fails) ask user to pay.

    Returns the reminder title to repeat until the outcome is known.
    """
    reason = "no upi_id configured"
    if cfg.upi_id:
        try:
            total = send_upi_request(page, cfg)
            monitor.notify(config, f"APPROVE ₹{total} IN YOUR UPI APP",
                           f"{cfg.quantity} x {offer.name}. Request sent to {cfg.upi_id}: "
                           "open Google Pay, check the amount, enter your PIN. "
                           f"Screenshot: {_shot(page, 'upi-sent')}",
                           monitor.PRIORITY_URGENT, page.url)
            return f"STILL WAITING: approve ₹{total} in Google Pay"
        except HandOver as why:
            reason = str(why)
    monitor.notify(config, "PAY NOW: cart held on laptop",
                   f"{cfg.quantity} x {offer.name} at the payment page ({reason}). Pay in the "
                   f"open window (Remote Desktop) within {cfg.hold_minutes} min. "
                   f"Screenshot: {_shot(page, 'payment')}",
                   monitor.PRIORITY_URGENT, page.url)
    return "STILL WAITING: pay on the laptop (Remote Desktop)"


def watch_payment(config: dict, cfg: AutobookConfig, offer: Offer, page: Page,
                  nag_title: str) -> bool:
    """Re-push every minute with time left until the page shows success/failure.

    Returns True when the booking is confirmed on screen.
    """
    deadline = time.time() + cfg.hold_minutes * 60
    last_nag = time.time()
    while time.time() < deadline and not page.is_closed():
        status = booking_status(_all_text(page))
        if status == "success":
            monitor.notify(config, "BOOKED ✅ tickets confirmed",
                           f"{cfg.quantity} x {offer.name}. Check the District app > bookings. "
                           f"Screenshot: {_shot(page, 'booked')}",
                           monitor.PRIORITY_URGENT, "https://www.district.in/")
            return True
        if status == "failed":
            monitor.notify(config, "PAYMENT FAILED / EXPIRED",
                           "No money taken. Open Remote Desktop now to retry in the open window "
                           f"(cart may still be held). Screenshot: {_shot(page, 'pay-failed')}",
                           monitor.PRIORITY_URGENT, page.url)
            return False
        if time.time() - last_nag >= NAG_SECONDS:
            left = max(0, int((deadline - time.time()) // 60))
            monitor.notify(config, nag_title, f"About {left} min left on the hold. "
                           f"{cfg.quantity} x {offer.name}.", monitor.PRIORITY_URGENT, page.url)
            last_nag = time.time()
        time.sleep(POLL_SECONDS)
    return False


def run_checkout(config: dict, cfg: AutobookConfig, offer: Offer, dry_run: bool) -> bool:
    """Returns True only when the cart reached the payment page."""
    reached = False
    with sync_playwright() as pw:
        context, page = None, None
        try:
            context = pw.firefox.launch_persistent_context(
                cfg.profile_dir, headless=False, viewport={"width": 1280, "height": 900})
            page = context.pages[0] if context.pages else context.new_page()
            drive(page, config, cfg, offer, dry_run)
            reached = True
            nag = _notify_payment(config, cfg, offer, page)
            if watch_payment(config, cfg, offer, page, nag):
                context.close()
                return reached
        except HandOver as why:
            prio = monitor.PRIORITY_INFO if dry_run else monitor.PRIORITY_URGENT
            monitor.notify(config, "AUTO-BOOK: finish manually",
                           f"{why}. Browser left open. Screenshot: {_shot(page, 'handover')}",
                           prio, offer.event_url)
        except Exception as err:  # launch/Playwright failure: still alert, never die silently
            monitor.notify(config, "AUTO-BOOK error: book manually now",
                           f"{type(err).__name__}: {str(err)[:200]}. "
                           f"Screenshot: {_shot(page, 'error')}",
                           monitor.PRIORITY_URGENT, offer.event_url)
        _hold_open(page, cfg.hold_minutes)
        if context is not None:
            context.close()
    return reached


def run_login(cfg: AutobookConfig) -> int:
    with sync_playwright() as pw:
        context = pw.firefox.launch_persistent_context(cfg.profile_dir, headless=False)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.district.in/", wait_until="domcontentloaded")
        print("Log in to District in the opened window, then close it. Session is saved in "
              f"{Path(cfg.profile_dir)}.")
        _hold_open(page, 30)
        context.close()
    return 0
