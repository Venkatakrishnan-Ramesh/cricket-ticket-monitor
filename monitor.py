#!/usr/bin/env python3
"""Ticket-release monitor for India vs Sri Lanka 2nd ODI (Bengaluru, 16 Dec 2026).

Runs once per invocation (systemd timer calls it every 2 minutes).
Fetches public pages / RSS, looks for *new* India-vs-Sri-Lanka mentions,
and pushes alerts to ntfy.sh + desktop. It never logs in, books, or
bypasses any queue or bot protection: it only tells you when to go.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import target

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STATE_PATH = BASE_DIR / "state.json"

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
TIMEOUT_SECONDS = 20
FAILURE_ALERT_THRESHOLD = 15  # 15 runs x 2 min = 30 min of a source failing
MAX_SEEN_PER_SOURCE = 500
SNIPPET_RADIUS = 90

# "India vs Sri Lanka", "IND v SL", "india-vs-sri-lanka", "ind-vs-sl", "IND vs SL" ...
MATCH_RE = re.compile(
    r"\bind(?:ia)?[\s\-_]*(?:vs?\.?|v/s|versus)[\s\-_]*(?:sri[\s\-_]*lanka|sl)\b",
    re.IGNORECASE,
)
TICKET_RE = re.compile(
    r"ticket|book\s*now|booking|buy|on\s*sale|sale\s*(?:open|live|start)|"
    r"ticketgenie|district\.in|bookmyshow|insider\.in|paytm",
    re.IGNORECASE,
)
TICKET_DOMAINS = ("ticketgenie.in", "district.in", "bookmyshow.com", "insider.in", "paytm")

PRIORITY_URGENT = 5
PRIORITY_HIGH = 4
PRIORITY_INFO = 3


@dataclass(frozen=True)
class Signal:
    key: str
    text: str
    url: str
    is_ticket: bool


# ---------- pure detection logic (unit tested) ----------

def is_match_mention(text: str) -> bool:
    return bool(MATCH_RE.search(text or ""))


def is_ticket_context(text: str, url: str = "") -> bool:
    if any(domain in (url or "").lower() for domain in TICKET_DOMAINS):
        return True
    return bool(TICKET_RE.search(text or "")) or bool(TICKET_RE.search(url or ""))


def _key(*parts: str) -> str:
    joined = "|".join(re.sub(r"\s+", " ", p.strip().lower()) for p in parts)
    return hashlib.sha256(joined.encode()).hexdigest()[:20]


def extract_html_signals(html: str, page_url: str) -> list[Signal]:
    """Find links and text snippets that mention the match."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    signals: dict[str, Signal] = {}
    for anchor in soup.find_all("a", href=True):
        href = urljoin(page_url, anchor["href"])
        text = anchor.get_text(" ", strip=True)
        if not (is_match_mention(text) or is_match_mention(href)):
            continue
        key = _key("a", href)
        signals[key] = Signal(key, text or href, href, is_ticket_context(text, href))

    page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    for found in MATCH_RE.finditer(page_text):
        start = max(0, found.start() - SNIPPET_RADIUS)
        snippet = page_text[start: found.end() + SNIPPET_RADIUS]
        key = _key("t", snippet)
        signals.setdefault(key, Signal(key, snippet, page_url, is_ticket_context(snippet)))
    return list(signals.values())


def extract_rss_signals(xml_text: str) -> list[Signal]:
    """News items whose title mentions the match AND tickets."""
    root = ET.fromstring(xml_text)
    signals = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if is_match_mention(title) and is_ticket_context(title):
            signals.append(Signal(_key("rss", link or title), title, link, True))
    return signals


def select_new(signals: list[Signal], seen: set[str]) -> list[Signal]:
    return [s for s in signals if s.key not in seen]


def alert_priority(signal: Signal, kind: str) -> int:
    if kind == "rss":
        return PRIORITY_HIGH
    return PRIORITY_URGENT if signal.is_ticket else PRIORITY_INFO


def should_alert(signal: Signal, kind: str, is_baseline: bool) -> bool:
    """On a source's first run, only alert ticket links (sale may already be live)."""
    if not is_baseline:
        return True
    return kind == "html" and signal.is_ticket


# ---------- IO ----------

def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as err:
        print(f"[warn] {path.name} corrupt ({err}); starting fresh", file=sys.stderr)
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def fetch(url: str) -> str:
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SECONDS)
    resp.raise_for_status()
    return resp.text


def notify(config: dict, title: str, message: str, priority: int, click: str = "") -> None:
    topic = config.get("ntfy_topic", "")
    server = config.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    if topic:
        headers = {"Title": title.encode("utf-8"), "Priority": str(priority), "Tags": "cricket"}
        if click:
            headers["Click"] = click
        try:
            requests.post(f"{server}/{topic}", data=message.encode("utf-8"),
                          headers=headers, timeout=TIMEOUT_SECONDS).raise_for_status()
        except requests.RequestException as err:
            print(f"[error] ntfy push failed: {err}", file=sys.stderr)
    urgency = "critical" if priority >= PRIORITY_HIGH else "normal"
    try:
        subprocess.run(["notify-send", "-u", urgency, "-a", "ticket-monitor", title, message],
                       check=False, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    print(f"[alert p{priority}] {title}: {message}")


def open_in_browser(config: dict, url: str) -> None:
    """Open the ticket page so the user can log in and book. Never automates checkout."""
    browser = config.get("open_browser", "firefox")
    if not browser or not url.startswith("https://"):
        return
    try:
        subprocess.Popen([browser, "--new-tab", url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        print(f"[open] {browser} {url}")
    except FileNotFoundError:
        print(f"[warn] browser '{browser}' not found", file=sys.stderr)


# ---------- sale time -> auto-join the queue ----------

JOIN_LEAD = timedelta(minutes=2)
DISTRICT_EVENT_PREFIX = "https://www.district.in/events/"


def _now() -> datetime:
    return datetime.now(target.IST)


def find_sale_time(signal: Signal) -> datetime | None:
    now = _now()
    when = target.extract_sale_time(signal.text, now)
    if when or not signal.url.startswith(DISTRICT_EVENT_PREFIX):
        return when
    try:
        return target.district_sale_start(fetch(signal.url), now)
    except requests.RequestException as err:
        print(f"[warn] sale-time fetch {signal.url}: {err}", file=sys.stderr)
        return None


def queue_join_command(when: datetime, event_url: str, python: str) -> list[str]:
    join_at = when - JOIN_LEAD
    return [
        "systemd-run", "--user", f"--unit=tix-join-{when:%Y%m%d%H%M}",
        f"--on-calendar={join_at:%Y-%m-%d %H:%M:%S} Asia/Kolkata",
        "--timer-property=AccuracySec=1s", "--property=TimeoutStartSec=11h",
        f"--setenv=DISPLAY={os.environ.get('DISPLAY', ':0')}",
        f"--setenv=WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')}",
        f"--working-directory={BASE_DIR}",
        python, str(BASE_DIR / "autobook.py"), "--queue-now", "--event", event_url,
    ]


REMINDER_LEADS_MIN = (30, 10)


def reminder_commands(when: datetime, python: str) -> list[list[str]]:
    """systemd-run commands for 'sale in N min' pushes; past ones are skipped."""
    cmds = []
    for lead in REMINDER_LEADS_MIN:
        at = when - timedelta(minutes=lead)
        if at <= _now():
            continue
        cmds.append([
            "systemd-run", "--user", f"--unit=tix-remind-{when:%Y%m%d%H%M}-{lead}",
            f"--on-calendar={at:%Y-%m-%d %H:%M:%S} Asia/Kolkata",
            "--timer-property=AccuracySec=1s", f"--working-directory={BASE_DIR}",
            python, str(BASE_DIR / "monitor.py"), "--remind", str(lead),
            "--sale", when.isoformat(),
        ])
    return cmds


def send_reminder(config: dict, lead: int, sale: str) -> None:
    when = datetime.fromisoformat(sale)
    notify(config, f"SALE IN {lead} MIN ({when:%I:%M %p})",
           "Keep your phone in hand: bot joins the queue 2 min before. Then watch for "
           "THROUGH QUEUE and approve the UPI request fast (10-min window).",
           PRIORITY_URGENT, "https://www.district.in/")


def _join_url(url: str, config: dict) -> str:
    """News links are articles: join the queue on the configured District event instead."""
    if url.startswith(DISTRICT_EVENT_PREFIX):
        return url
    events = (config.get("autobook") or {}).get("events") or []
    return events[0] if events else ""


def schedule_queue_join(config: dict, when: datetime, url: str, state: dict) -> None:
    key = when.isoformat()
    scheduled = state.setdefault("_scheduled_joins", [])
    event_url = _join_url(url, config)
    if key in scheduled or not event_url:
        return
    venv = BASE_DIR / ".venv" / "bin" / "python"
    python = str(venv if venv.exists() else sys.executable)
    cmd = queue_join_command(when, event_url, python)
    label = when.strftime("%a %d %b %I:%M %p")
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=20)
    except (subprocess.SubprocessError, FileNotFoundError) as err:
        notify(config, f"SALE TIME {label}: join manually",
               f"Could not schedule the bot ({err}). Be on District 5 min early.",
               PRIORITY_URGENT, event_url)
        return
    scheduled.append(key)
    for reminder in reminder_commands(when, python):
        try:
            subprocess.run(reminder, check=True, capture_output=True, text=True, timeout=20)
        except (subprocess.SubprocessError, FileNotFoundError) as err:
            print(f"[warn] reminder not scheduled: {err}", file=sys.stderr)
    notify(config, f"SALE TIME: {label} IST",
           f"IND vs SL 2nd ODI. Bot joins the queue at {(when - JOIN_LEAD):%I:%M %p} and holds "
           "your place; keep the laptop on. Source: " + url[:120], PRIORITY_URGENT, event_url)


# ---------- orchestration ----------

def is_duplicate_url(signal: Signal, alerted_urls: set[str]) -> bool:
    """Same ticket URL linked from several pages should alert only once."""
    return signal.is_ticket and signal.url in alerted_urls


def check_source(source: dict, state: dict, config: dict) -> None:
    name, kind, url = source["name"], source["kind"], source["url"]
    src_state = state.setdefault(name, {"seen": [], "failures": 0, "baselined": False})
    try:
        body = fetch(url)
        signals = extract_rss_signals(body) if kind == "rss" else extract_html_signals(body, url)
    except (requests.RequestException, ET.ParseError) as err:
        src_state["failures"] += 1
        print(f"[warn] {name}: {err} (fail #{src_state['failures']})", file=sys.stderr)
        if src_state["failures"] == FAILURE_ALERT_THRESHOLD:
            notify(config, f"Monitor: {name} unreachable",
                   f"{url} failing for ~30 min: {err}. Check it manually.", PRIORITY_INFO, url)
        return

    src_state["failures"] = 0
    # only our match: IND vs SL 2nd ODI, Bengaluru (drops Pune/Cuttack/Ahmedabad news)
    signals = [s for s in signals if target.is_target_match(s.text, s.url)]
    seen = set(src_state["seen"])
    is_baseline = not src_state["baselined"]
    alerted_urls = set(state.setdefault("_alerted_urls", []))
    for signal in select_new(signals, seen):
        if should_alert(signal, kind, is_baseline) and not is_duplicate_url(signal, alerted_urls):
            prio = alert_priority(signal, kind)
            prefix = "TICKETS? " if prio == PRIORITY_URGENT else ""
            notify(config, f"{prefix}IND vs SL – {name}", signal.text[:300], prio, signal.url)
            if prio == PRIORITY_URGENT:
                open_in_browser(config, signal.url)
            if signal.is_ticket:
                alerted_urls.add(signal.url)
            when = find_sale_time(signal)
            if when:
                schedule_queue_join(config, when, signal.url, state)
        seen.add(signal.key)
    state["_alerted_urls"] = sorted(alerted_urls)[-MAX_SEEN_PER_SOURCE:]
    src_state["seen"] = list(seen)[-MAX_SEEN_PER_SOURCE:]
    src_state["baselined"] = True
    print(f"[ok] {name}: {len(signals)} mentions, baseline={is_baseline}")


def run_once(config: dict) -> None:
    state = load_json(STATE_PATH, {})
    for source in config["sources"]:
        check_source(source, state, config)
    try:
        import rumors  # lazy: rumors imports this module
        rumors.run(config, state)
    except Exception as err:  # rumour checks must never break release monitoring
        print(f"[error] rumor validation: {type(err).__name__}: {err}", file=sys.stderr)
    state["_last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_json(STATE_PATH, state)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-notify", action="store_true", help="send a test push and exit")
    parser.add_argument("--remind", type=int, metavar="MIN", help="send 'sale in MIN min' push")
    parser.add_argument("--sale", metavar="ISO", help="with --remind: sale time (ISO 8601)")
    args = parser.parse_args()

    config = load_json(CONFIG_PATH, None)
    if not config or not config.get("sources"):
        print(f"[error] missing/invalid {CONFIG_PATH}; run setup.sh", file=sys.stderr)
        return 1
    if args.remind is not None and args.sale:
        send_reminder(config, args.remind, args.sale)
        return 0
    if args.test_notify:
        notify(config, "Ticket monitor test", "Push works. You'll get IND vs SL alerts here.",
               PRIORITY_HIGH, "https://www.ksca.cricket/")
        return 0
    run_once(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
