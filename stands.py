"""Stand-level availability from a ticket event page's schema.org ld+json offers.

Pure functions only (unit tested in test_stands.py). No network, no browser.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Iterator

from bs4 import BeautifulSoup

AVAILABLE_STATES = ("instock", "limitedavailability", "onlineonly", "presale")


@dataclass(frozen=True)
class Offer:
    name: str
    price: int
    available: bool
    event_url: str


def _walk(node) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _parse_price(raw) -> int | None:
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, str):
        digits = re.sub(r"[^\d.]", "", raw)
        return int(float(digits)) if digits else None
    return None


def _is_available(raw: str) -> bool:
    state = (raw or "").rsplit("/", 1)[-1].lower()
    return state in AVAILABLE_STATES


def parse_offers(html: str, event_url: str) -> list[Offer]:
    """Every schema.org Offer with a name and price found in ld+json blocks."""
    soup = BeautifulSoup(html, "html.parser")
    offers: list[Offer] = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            kind = node.get("@type")
            if "Offer" not in (kind if isinstance(kind, list) else [kind]):
                continue
            name = str(node.get("name") or "").strip()
            price = _parse_price(node.get("price"))
            if not name or price is None:
                continue
            offers.append(Offer(name, price, _is_available(node.get("availability", "")),
                                event_url))
    return offers


def _stand_pattern(wanted: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in wanted.split()]
    return re.compile(r"(?<![A-Za-z])" + r"\s*".join(words) + r"(?![A-Za-z])", re.IGNORECASE)


def stand_matches(offer_name: str, wanted: str) -> bool:
    """'B Stand' matches 'Shanta Rangaswamy -B Stand' but not 'BS Chandrshekhar Stand'."""
    return bool(_stand_pattern(wanted).search(offer_name))


def pick_target(offers: list[Offer], wanted: list[str], max_price: int) -> Offer | None:
    """First wanted stand (in preference order) that is available at or under the cap."""
    for stand in wanted:
        candidates = [o for o in offers
                      if o.available and o.price <= max_price and stand_matches(o.name, stand)]
        if candidates:
            return min(candidates, key=lambda o: o.price)
    return None


def offer_key(offer: Offer) -> str:
    raw = f"{offer.event_url}|{offer.name.lower()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]
