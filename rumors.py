#!/usr/bin/env python3
"""Rumour validation for the IND vs SL 2nd ODI (Bengaluru) ticket sale.

Rumours come from the user sharing a post (e.g. Instagram) to the private
'<ntfy_topic>-rumors' topic, from optional Atom feeds (config "rumor_feeds"), or the CLI. Each is checked against official
sources (District event pages, KSCA site) and news outlets, then pushed back as
CONFIRMED / LIKELY / UNCONFIRMED / CONTRADICTED. Open rumours are re-checked on every
monitor run until they expire. A confirmed future sale time schedules the queue join.

Usage: rumors.py "text or link"   # validate one claim now
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

import monitor
import target

TIME_TOLERANCE = timedelta(minutes=30)
CLAIM_GRACE = timedelta(hours=1)
TIMELESS_CLAIM_TTL = timedelta(hours=48)
MIN_NEWS_OUTLETS = 2
MAX_PENDING = 30
REDDIT_UA = "personal-ticket-monitor/1.0 (single user, polls every 2 min)"
# Reddit now refuses unauthenticated feed reads (404/429 seen 2026-12-08), so feeds are
# opt-in via config "rumor_feeds": a list of Atom feed URLs that do work for you.
KSCA_PAGES = ("https://www.ksca.cricket/", "https://www.ksca.cricket/news/")
NEWS_QUERY = ('"Sri Lanka" (Chinnaswamy OR Bengaluru OR Bangalore OR KSCA) ODI tickets '
              "when:2d")
ATOM = "{http://www.w3.org/2005/Atom}"
RANK = {"CONFIRMED": 4, "CONTRADICTED": 3, "LIKELY": 2, "UNCONFIRMED": 1}


@dataclass(frozen=True)
class Claim:
    key: str
    text: str
    url: str
    source: str
    claimed_time: datetime | None
    first_seen: float

    def to_dict(self) -> dict:
        data = asdict(self)
        data["claimed_time"] = self.claimed_time.isoformat() if self.claimed_time else None
        return data

    @staticmethod
    def from_dict(data: dict) -> "Claim":
        raw = data.get("claimed_time")
        return Claim(data["key"], data["text"], data["url"], data["source"],
                     datetime.fromisoformat(raw) if raw else None, data["first_seen"])


@dataclass(frozen=True)
class Evidence:
    source: str
    kind: str  # "official" | "news"
    supports: bool
    detail: str
    sale_time: datetime | None


@dataclass(frozen=True)
class Verdict:
    label: str
    reason: str
    sale_time: datetime | None


# ---------- pure logic (unit tested) ----------

def _key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def parse_ntfy_messages(body: str) -> list[dict]:
    msgs = []
    for line in body.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("event") != "message":
            continue
        attach = (item.get("attachment") or {}).get("url", "")
        text = " ".join(p for p in (item.get("title"), item.get("message"), attach) if p)
        if text:
            msgs.append({"id": item["id"], "text": text})
    return msgs


def parse_reddit_atom(xml_text: str) -> list[tuple[str, str]]:
    root = ET.fromstring(xml_text)
    posts = []
    for entry in root.iter(f"{ATOM}entry"):
        title = (entry.findtext(f"{ATOM}title") or "").strip()
        link = entry.find(f"{ATOM}link")
        posts.append((title, link.get("href", "") if link is not None else ""))
    return posts


def claims_from_posts(posts: list[tuple[str, str]], source: str, now: datetime) -> list[Claim]:
    claims = []
    for title, url in posts:
        if not (monitor.is_match_mention(title) or target.is_target_match(title)):
            continue
        if not (target.is_target_match(title, url) and monitor.is_ticket_context(title)):
            continue
        claims.append(Claim(_key(source, url or title), title, url, source,
                            target.extract_sale_time(title, now), now.timestamp()))
    return claims


def claim_from_user(text: str, now: datetime) -> Claim:
    """Something the user shared: assumed to be about our match."""
    urls = re.findall(r"https?://\S+", text)
    return Claim(_key("you", text), text.strip()[:500], urls[0] if urls else "", "you",
                 target.extract_sale_time(text, now), now.timestamp())


def same_sale_time(claimed: datetime | None, official: datetime | None) -> bool:
    if claimed is None or official is None:
        return True
    return abs(claimed - official) <= TIME_TOLERANCE


def verdict(claim: Claim, evidence: list[Evidence]) -> Verdict:
    official = [e for e in evidence if e.kind == "official"]
    for e in official:
        if e.supports:
            return Verdict("CONFIRMED", f"{e.source}: {e.detail}", e.sale_time or claim.claimed_time)
    for e in official:
        if e.sale_time:
            return Verdict("CONTRADICTED", f"{e.source} says {e.sale_time:%a %d %b %I:%M %p}: "
                           f"{e.detail}", e.sale_time)
    outlets = {e.source for e in evidence if e.kind == "news" and e.supports}
    if len(outlets) >= MIN_NEWS_OUTLETS:
        return Verdict("LIKELY", f"{len(outlets)} outlets agree ({', '.join(sorted(outlets))}), "
                       "nothing official yet", None)
    if outlets:
        return Verdict("UNCONFIRMED", f"only {next(iter(outlets))} reports it", None)
    return Verdict("UNCONFIRMED", "no official or news source backs it", None)


def is_expired(claim: Claim, now: datetime) -> bool:
    if claim.claimed_time:
        return now > claim.claimed_time + CLAIM_GRACE
    return now.timestamp() - claim.first_seen > TIMELESS_CLAIM_TTL.total_seconds()


# ---------- evidence collection (network) ----------

def _page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))


def _official_from_page(name: str, html: str, claim: Claim, now: datetime) -> Evidence | None:
    sale = target.district_sale_start(html, now) or target.extract_sale_time(_page_text(html), now)
    if sale:
        agrees = same_sale_time(claim.claimed_time, sale)
        return Evidence(name, "official", agrees, f"sale time {sale:%a %d %b %I:%M %p}", sale)
    return None


def _district_urls(config: dict, state: dict) -> list[str]:
    configured = (config.get("autobook") or {}).get("events") or []
    discovered = [u for u in state.get("_alerted_urls", [])
                  if u.startswith(monitor.DISTRICT_EVENT_PREFIX) and target.is_target_match("", u)]
    return list(dict.fromkeys([*configured, *discovered]))


def official_evidence(config: dict, state: dict, claim: Claim, now: datetime) -> list[Evidence]:
    evidence = []
    for url in [*_district_urls(config, state), *KSCA_PAGES]:
        try:
            html = monitor.fetch(url)
        except requests.RequestException as err:
            print(f"[warn] rumor check {url}: {err}", file=sys.stderr)
            continue
        name = "District" if "district.in" in url else "KSCA"
        found = _official_from_page(name, html, claim, now)
        if found:
            evidence.append(found)
    new_events = [u for u in _district_urls({}, state) if u not in state.get("_known_events", [])]
    if new_events and claim.claimed_time is None:
        evidence.append(Evidence("District", "official", True,
                                 f"new 2nd ODI event listed: {new_events[0]}", None))
    return evidence


def news_evidence(claim: Claim, now: datetime) -> list[Evidence]:
    url = ("https://news.google.com/rss/search?q=" + quote_plus(NEWS_QUERY)
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    try:
        root = ET.fromstring(monitor.fetch(url))
    except (requests.RequestException, ET.ParseError) as err:
        print(f"[warn] rumor news check: {err}", file=sys.stderr)
        return []
    evidence = []
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        outlet = item.findtext("source") or title.rsplit(" - ", 1)[-1]
        if not (target.is_target_match(title) and monitor.is_ticket_context(title)):
            continue
        sale = target.extract_sale_time(title, now)
        if claim.claimed_time and not sale:
            continue
        evidence.append(Evidence(outlet.strip(), "news",
                                 same_sale_time(claim.claimed_time, sale), title[:120], sale))
    return evidence


# ---------- rumour intake ----------

def poll_user_rumors(config: dict, state: dict, now: datetime) -> list[Claim]:
    topic = config.get("ntfy_topic")
    if not topic:
        return []
    server = config.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    since = state.get("_ntfy_rumor_since", "10m")
    try:
        resp = requests.get(f"{server}/{topic}-rumors/json", params={"poll": "1", "since": since},
                            timeout=monitor.TIMEOUT_SECONDS)
        resp.raise_for_status()
    except requests.RequestException as err:
        print(f"[warn] rumor topic poll: {err}", file=sys.stderr)
        return []
    msgs = parse_ntfy_messages(resp.text)
    if msgs:
        state["_ntfy_rumor_since"] = msgs[-1]["id"]
    return [claim_from_user(m["text"], now) for m in msgs]


def poll_feeds(config: dict, now: datetime) -> list[Claim]:
    claims = []
    for feed in config.get("rumor_feeds") or []:
        try:
            resp = requests.get(feed, headers={"User-Agent": REDDIT_UA},
                                timeout=monitor.TIMEOUT_SECONDS)
            resp.raise_for_status()
            claims += claims_from_posts(parse_reddit_atom(resp.text), "reddit", now)
        except (requests.RequestException, ET.ParseError) as err:
            print(f"[warn] reddit {feed[:60]}: {err}", file=sys.stderr)
    return claims


# ---------- orchestration ----------

def _push(config: dict, claim: Claim, v: Verdict) -> None:
    prio = {"CONFIRMED": monitor.PRIORITY_URGENT, "CONTRADICTED": monitor.PRIORITY_HIGH,
            "LIKELY": monitor.PRIORITY_HIGH}.get(v.label, monitor.PRIORITY_INFO)
    when = f" Sale: {v.sale_time:%a %d %b %I:%M %p}." if v.sale_time else ""
    monitor.notify(config, f"RUMOUR {v.label} ({claim.source})",
                   f"\"{claim.text[:140]}\" -> {v.reason}.{when}", prio, claim.url)


def check_claim(config: dict, state: dict, claim: Claim, entry: dict, now: datetime) -> None:
    evidence = official_evidence(config, state, claim, now) + news_evidence(claim, now)
    v = verdict(claim, evidence)
    previous = entry.get("label")
    changed = previous is None or RANK[v.label] > RANK.get(previous, 0)
    if changed and (claim.source == "you" or v.label != "UNCONFIRMED"):
        _push(config, claim, v)
    if v.sale_time and v.sale_time > now and v.label in ("CONFIRMED", "CONTRADICTED"):
        monitor.schedule_queue_join(config, v.sale_time, claim.url, state)
    entry["label"] = v.label if changed else previous
    print(f"[rumor] {claim.source}: {v.label} - {v.reason[:100]}")


def run(config: dict, state: dict, now: datetime | None = None) -> None:
    now = now or monitor._now()
    pending = {c["claim"]["key"]: c for c in state.get("_rumors", [])}
    for claim in poll_user_rumors(config, state, now) + poll_feeds(config, now):
        pending.setdefault(claim.key, {"claim": claim.to_dict()})
    kept = []
    for entry in list(pending.values())[-MAX_PENDING:]:
        claim = Claim.from_dict(entry["claim"])
        if is_expired(claim, now):
            continue
        check_claim(config, state, claim, entry, now)
        kept.append(entry)
    state["_rumors"] = kept
    state["_known_events"] = _district_urls({}, state)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    config = monitor.load_json(monitor.CONFIG_PATH, None) or {}
    state = monitor.load_json(monitor.STATE_PATH, {})
    now = monitor._now()
    claim = claim_from_user(" ".join(sys.argv[1:]), now)
    entry = {"claim": claim.to_dict()}
    check_claim(config, state, claim, entry, now)
    state.setdefault("_rumors", []).append(entry)
    monitor.save_json(monitor.STATE_PATH, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
