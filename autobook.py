#!/usr/bin/env python3
"""Auto-book watcher: catch a wanted stand the moment it is (back) in stock.

Every run (systemd timer, ~1 min) it reads the public event pages' schema.org
offers. When a wanted stand is available at or under the price cap it pushes an
urgent alert and launches checkout.py, which drives a logged-in Firefox profile
through stand + quantity selection up to the payment page and then STOPS.

Hard limits, by design:
  * never enters card/UPI details, OTPs or clicks a pay/place-order button
  * never solves CAPTCHAs or skips a queue/waiting room; it hands over to you
  * one checkout per stand per cooldown window, quantity capped at MAX_QUANTITY
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests

import monitor
import stands

AUTOBOOK_STATE_PATH = monitor.BASE_DIR / "autobook_state.json"
# outside the repo so the saved login survives re-clones, worktrees and merges
DEFAULT_PROFILE_DIR = Path.home() / ".ticket-monitor-browser"
ALLOWED_HOSTS = ("district.in", "www.district.in")
MAX_QUANTITY = 6
DEFAULT_HOLD_MINUTES = 15
MAX_HOLD_MINUTES = 20  # systemd TimeoutStartSec is 25min; never kill Firefox mid-payment
DEFAULT_COOLDOWN_MINUTES = 30
BOOKED_KEY = "_reached_payment_at"

FORBIDDEN_RE = re.compile(
    r"\bpay|place\s*order|complete\s*purchase|purchase\s*now|submit\s*order", re.IGNORECASE)
PAYMENT_URL_RE = re.compile(r"[/.]pay(?:ment)?s?[/.?#-]|checkout/pay|razorpay|juspay|paytm",
                            re.IGNORECASE)
PROCEED_LABEL_RE = re.compile(
    r"^\s*(?:proceed|continue|next|checkout)(?:\s+to\s+(?:checkout|summary|review))?\s*$",
    re.IGNORECASE)
CAPTCHA_RE = re.compile(r"captcha|verify\s+you\s+are\s+(?:a\s+)?human|are\s+you\s+a\s+robot",
                        re.IGNORECASE)
QUEUE_RE = re.compile(r"waiting\s*room|in\s+(?:the\s+)?queue|queue\s*position|est\.?\s*wait",
                      re.IGNORECASE)
BOOK_LABEL_RE = re.compile(r"^\s*(?:book|buy|get)(?:\s+(?:now|tickets?))?\s*$", re.IGNORECASE)
SOLD_OUT_LABEL_RE = re.compile(r"^\s*(?:notify\s*me|sold\s*out|coming\s*soon)\s*$",
                               re.IGNORECASE)
PAYMENT_PAGE_RE = re.compile(r"payment\s*method|netbanking|net\s*banking|card\s*number|\bupi\b",
                             re.IGNORECASE)


@dataclass(frozen=True)
class AutobookConfig:
    events: tuple[str, ...]
    stands: tuple[str, ...]
    quantity: int
    max_price_per_ticket: int
    hold_minutes: int
    cooldown_minutes: int
    profile_dir: str


# ---------- pure logic (unit tested) ----------

def _is_allowed_event(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS


def validate_config(raw: dict | None) -> AutobookConfig:
    if not isinstance(raw, dict):
        raise ValueError("config.json has no 'autobook' block")
    events = tuple(raw.get("events") or ())
    wanted = tuple(raw.get("stands") or ())
    quantity = raw.get("quantity")
    cap = raw.get("max_price_per_ticket")
    if not events or not all(_is_allowed_event(u) for u in events):
        raise ValueError(f"autobook.events must be https URLs on {ALLOWED_HOSTS}")
    if not wanted:
        raise ValueError("autobook.stands must list at least one stand, in preference order")
    if not isinstance(quantity, int) or not 1 <= quantity <= MAX_QUANTITY:
        raise ValueError(f"autobook.quantity must be 1..{MAX_QUANTITY}")
    if not isinstance(cap, int) or cap <= 0:
        raise ValueError("autobook.max_price_per_ticket must be a positive integer (INR)")
    hold = int(raw.get("hold_minutes", DEFAULT_HOLD_MINUTES))
    cooldown = int(raw.get("cooldown_minutes", DEFAULT_COOLDOWN_MINUTES))
    if not 1 <= hold <= MAX_HOLD_MINUTES:
        raise ValueError(f"autobook.hold_minutes must be 1..{MAX_HOLD_MINUTES}")
    if cooldown <= hold:
        raise ValueError("autobook.cooldown_minutes must be longer than hold_minutes")
    return AutobookConfig(
        events=events,
        stands=wanted,
        quantity=quantity,
        max_price_per_ticket=cap,
        hold_minutes=hold,
        cooldown_minutes=cooldown,
        profile_dir=str(raw.get("profile_dir") or DEFAULT_PROFILE_DIR),
    )


def should_trigger(key: str, triggered: dict, now: float, cooldown_minutes: int) -> bool:
    last = triggered.get(key)
    return last is None or now - last > cooldown_minutes * 60


def is_forbidden_label(label: str) -> bool:
    """Buttons the bot must never click: anything that spends money."""
    return bool(FORBIDDEN_RE.search(label or ""))


def detect_block(page_text: str) -> str | None:
    if CAPTCHA_RE.search(page_text or ""):
        return "captcha"
    if QUEUE_RE.search(page_text or ""):
        return "queue"
    return None


def is_payment_page(page_text: str, url: str = "") -> bool:
    """Text (pass all frames' text joined) or URL looks like a payment step."""
    return bool(PAYMENT_PAGE_RE.search(page_text or "") or PAYMENT_URL_RE.search(url or ""))


def shows_quantity(row_text: str, quantity: int) -> bool:
    """A stand row shows the selected count as its own line, e.g. '−\\n2\\n+'."""
    return any(line.strip() == str(quantity) for line in (row_text or "").splitlines())


def is_booked(state: dict) -> bool:
    """Once a cart reached payment, stop auto-booking until the user resets state."""
    return BOOKED_KEY in state


def cta_state(button_labels: list[str]) -> str | None:
    """Classify the event page's main call-to-action from visible button labels."""
    labels = [re.sub(r"\s+", " ", label).strip() for label in button_labels]
    if any(BOOK_LABEL_RE.match(label) for label in labels):
        return "book"
    if any(SOLD_OUT_LABEL_RE.match(label) for label in labels):
        return "sold_out"
    if any(label.lower() == "login" for label in labels):
        return "login"
    return None


# ---------- watcher ----------

def find_target(cfg: AutobookConfig) -> stands.Offer | None:
    for url in cfg.events:
        try:
            offers = stands.parse_offers(monitor.fetch(url), url)
        except requests.RequestException as err:
            print(f"[warn] autobook fetch {url}: {err}", file=sys.stderr)
            continue
        target = stands.pick_target(offers, list(cfg.stands), cfg.max_price_per_ticket)
        available = sum(o.available for o in offers)
        print(f"[ok] autobook {url.rsplit('/', 1)[-1][:50]}: {len(offers)} offers, "
              f"{available} available, target={target.name if target else None}")
        if target:
            return target
    return None


def run_watch(config: dict, cfg: AutobookConfig) -> int:
    state = monitor.load_json(AUTOBOOK_STATE_PATH, {})
    if is_booked(state):
        print(f"[info] cart reached payment at {state[BOOKED_KEY]}; auto-book paused. "
              f"Delete {AUTOBOOK_STATE_PATH.name} to re-arm.")
        return 0
    target = find_target(cfg)
    if not target:
        return 0
    key = stands.offer_key(target)
    if not should_trigger(key, state, time.time(), cfg.cooldown_minutes):
        print(f"[skip] {target.name} triggered recently; cooldown {cfg.cooldown_minutes} min")
        return 0
    state = {**state, key: time.time()}
    monitor.save_json(AUTOBOOK_STATE_PATH, state)
    total = target.price * cfg.quantity
    monitor.notify(config, f"AUTO-BOOK: {target.name} available",
                   f"{cfg.quantity} x ₹{target.price} = ₹{total}. Browser is filling the cart; "
                   "get your phone ready for payment/OTP.", monitor.PRIORITY_URGENT,
                   target.event_url)
    import checkout  # lazy: Playwright only needed when actually booking
    reached_payment = checkout.run_checkout(config, cfg, target, dry_run=False)
    # cooldown counts from the end of the hold, so a failed attempt is not retried mid-hold
    finished = {**state, key: time.time()}
    if reached_payment:
        finished[BOOKED_KEY] = time.strftime("%Y-%m-%d %H:%M:%S")
    monitor.save_json(AUTOBOOK_STATE_PATH, finished)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true",
                      help="open the bot's browser profile so you can log in to District once")
    mode.add_argument("--probe", metavar="STAND",
                      help="dry run on the first event for STAND (any availability); "
                           "stops before the final proceed click")
    args = parser.parse_args()

    config = monitor.load_json(monitor.CONFIG_PATH, None) or {}
    raw = config.get("autobook")
    try:
        cfg = validate_config(raw)
    except ValueError as err:
        print(f"[error] {err}", file=sys.stderr)
        return 1

    if args.login:
        import checkout
        return checkout.run_login(cfg)
    if args.probe:
        import checkout
        offer = stands.Offer(args.probe, cfg.max_price_per_ticket, True, cfg.events[0])
        checkout.run_checkout(config, cfg, offer, dry_run=True)
        return 0
    if not raw.get("enabled"):
        print("[info] autobook disabled (set autobook.enabled=true in config.json)")
        return 0
    return run_watch(config, cfg)


if __name__ == "__main__":
    sys.exit(main())
