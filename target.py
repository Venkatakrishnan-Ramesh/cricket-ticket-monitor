"""What counts as news for OUR match (IND vs SL 2nd ODI, Bengaluru) and when its sale opens.

Pure functions only (unit tested in test_target.py).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from stands import _walk

IST = ZoneInfo("Asia/Kolkata")

# Positive markers for the 2nd ODI at Chinnaswamy. Other series matches (Pune, Cuttack,
# Ahmedabad, Guwahati, T20Is, the generic series guide) carry none of these.
TARGET_RE = re.compile(
    r"\b(?:2nd|second)\s*odi\b|\bbengaluru\b|\bbangalore\b|\bchinnaswamy\b|\bksca\b",
    re.IGNORECASE)

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
          r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DATE_RE = re.compile(
    rf"\b(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m1>{_MONTH})\b"
    rf"|\b(?P<m2>{_MONTH})\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE)
TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE)
SALE_RE = re.compile(r"\bsales?\b|\bbooking\b|\bgo(?:es)?\s+live\b|\blive\b|\bopens?\b|"
                     r"\bavailable\s+from\b|\bon\s+sale\b|\btickets?\b|\bdrop(?:s|ping)?\b",
                     re.IGNORECASE)
# 2nd ODI first ball; a "sale" time from an hour before this is really the match time
MATCH_START = datetime(2026, 12, 16, 14, 0, tzinfo=IST)
LATEST_SALE = MATCH_START - timedelta(hours=1)
RELATIVE_DAY_RE = re.compile(r"\btomorrow\b|\btoday\b|\btonight\b", re.IGNORECASE)
YEAR_ROLLOVER = timedelta(days=180)


def is_target_match(text: str, url: str = "") -> bool:
    haystack = f"{text or ''} {re.sub(r'[-_/]+', ' ', url or '')}"
    return bool(TARGET_RE.search(haystack))


def _normalise(text: str) -> str:
    text = re.sub(r"\b([ap])\.\s?m\.?", r"\1m", text, flags=re.IGNORECASE)
    return re.sub(rf"\b({_MONTH})\.", r"\1", text, flags=re.IGNORECASE)


def _sentence_date(sentence: str, now: datetime) -> tuple[int, int] | None:
    date = DATE_RE.search(sentence)
    if date:
        return (MONTHS[(date.group("m1") or date.group("m2"))[:3].lower()],
                int(date.group("d1") or date.group("d2")))
    relative = RELATIVE_DAY_RE.search(sentence)
    if relative:
        day = now + timedelta(days=1 if relative.group(0).lower() == "tomorrow" else 0)
        return day.month, day.day
    return None


def _sentence_time(sentence: str, now: datetime) -> datetime | None:
    date, clock = _sentence_date(sentence, now), TIME_RE.search(sentence)
    if not (date and clock and SALE_RE.search(sentence)):
        return None
    month, day = date
    hour, minute = int(clock.group(1)) % 12, int(clock.group(2) or 0)
    if clock.group(3).lower() == "pm":
        hour += 12
    try:
        when = datetime(now.year, month, day, hour, minute, tzinfo=IST)
    except ValueError:
        return None
    if when < now - YEAR_ROLLOVER:
        when = when.replace(year=now.year + 1)
    return when if now < when < LATEST_SALE else None


def extract_sale_time(text: str, now: datetime) -> datetime | None:
    """Earliest future 'sale opens <date> <time>' found in one sentence of the text."""
    # not split on ! or ?: social posts write "Tickets live tomorrow 6 pm!! Dec 9"
    found = [_sentence_time(s, now) for s in re.split(r"[.\n|;]", _normalise(text or ""))]
    future = [when for when in found if when]
    return min(future) if future else None


def district_sale_start(html: str, now: datetime) -> datetime | None:
    """Earliest future Offer.validFrom / availabilityStarts on a District event page."""
    starts = []
    for script in BeautifulSoup(html, "html.parser").find_all(
            "script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            for field in ("validFrom", "availabilityStarts"):
                raw = node.get(field)
                if not isinstance(raw, str):
                    continue
                try:
                    starts.append(datetime.fromisoformat(raw).astimezone(IST))
                except ValueError:
                    continue
    future = [s for s in starts if s > now]
    return min(future) if future else None
