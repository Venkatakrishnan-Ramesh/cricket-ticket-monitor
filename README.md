# cricket-ticket-monitor

Get a phone alert the moment tickets for a cricket match go on sale — no more
refreshing pages or relying on hourly alerts.

Built for **India vs Sri Lanka, 2nd ODI — M. Chinnaswamy Stadium, Bengaluru (16 Dec 2026)**,
easy to retarget at any match.

## How it works

```
systemd timer (every 2 min)
   └─ monitor.py ── polls ──> KSCA (home, news, Chinnaswamy page), BCCI, District, Google News RSS
          │
          ├─ new "India vs Sri Lanka" + ticket link?  ──> ntfy.sh topic ──> phone push (urgent)
          │                                           ──> desktop notification
          │                                           ──> opens the link in Firefox
          └─ state.json (dedupe, so each finding alerts once)
```

- **Polling in, pub/sub out:** official sites have no event feed, so the script polls;
  alerts fan out through [ntfy](https://ntfy.sh) pub/sub to any subscribed device.
- **Strict matching:** only `India vs Sri Lanka` / `IND v SL` / `india-vs-sri-lanka`
  patterns count, avoiding false hits on unrelated "Sri Lanka" text.
- **Priorities:** ticket link = urgent (5), ticket headline in news = high (4),
  other new match mention = info (3), source down for ~30 min = info.
- **Baseline:** first run records what already exists and only alerts if a ticket link is
  already live, so you don't get flooded on install.

## What it does NOT do

`monitor.py` never logs in or buys. Nothing here solves CAPTCHAs, bypasses
queues/bot protection or pays: the optional auto-book fills the cart and stops at payment. Sites that block scripts (e.g. BookMyShow returns 403) are
covered only through news, not scraped around.

## Auto-book (optional): fill the cart, you pay

`autobook.py` watches stand-level availability (the event page's schema.org offers)
every minute. When a wanted stand is in stock at or under your price cap, often a
returned/released ticket after a sell-out, it:

1. pushes an urgent ntfy alert ("AUTO-BOOK: B Stand available"),
2. opens a logged-in Firefox (Playwright, own profile) on the event, clicks Book,
   picks the stand in your preference order and sets the quantity,
3. proceeds to the **payment page and stops**, pushes "PAY NOW", holds the window
   open `hold_minutes` for you to pay and enter the OTP.

Hard limits: it never clicks pay/place-order buttons (every click is checked),
never types card/UPI/OTP details, never solves CAPTCHAs or skips a queue. On a CAPTCHA,
queue, "Notify me", logged-out page or any unexpected layout it hands over: urgent push
plus a screenshot in `autobook-shots/`, browser left open on that step.
One attempt per stand per `cooldown_minutes` (must exceed `hold_minutes`, max 20);
quantity capped at 6 and read back from the page before proceeding. Once a cart reaches
payment the watcher pauses for good; delete `autobook_state.json` to re-arm it.

```bash
./setup-autobook.sh                                # venv + Playwright Firefox + 1-min timer
.venv/bin/python autobook.py --login               # log in to District once, close window
.venv/bin/python autobook.py --probe "B Stand"     # dry run; stops before final proceed
# then set "enabled": true under "autobook" in config.json
```

**Queue:** on District's waiting room the bot holds its single place (never skips it),
pushes "N ahead" every 10 min for up to `queue_max_hours`, then buys from the queue
page's live seat list. `autobook.py --queue-now` joins immediately.

**UPI request (optional `upi_id`):** at the payment page the bot checks the total is at
most `max_total` (default 2 x cap + 18% fees), picks UPI, types your UPI ID and sends
the request. No money moves until you approve it with your UPI PIN in your UPI app.
Anything unexpected falls back to a "PAY NOW" push with the cart held on the laptop.

Config (`config.json` → `autobook`): `events` (District URLs), `stands` (preference
order, e.g. `["B Stand", "C Stand"]`; `B Stand` matches `Shanta Rangaswamy -B Stand`
but not `BS Chandrshekhar`), `quantity`, `max_price_per_ticket` (INR, inclusive),
`hold_minutes`, `cooldown_minutes`.

The stand/quantity selectors are generic text/role matches: the logged-in booking
flow differs per event, so run `--probe` once logged in and check the screenshots.
Booking with automation may conflict with the ticket site's terms; you are the buyer
and the final click is always yours.

## Rumour check

Seen a claim on Instagram/WhatsApp ("tickets drop tomorrow 6 pm")? Share it in the ntfy
app to your private topic with `-rumors` appended (e.g. `tix-abc123-rumors`), or run
`python3 rumors.py "the claim"`. Within one monitor run (2 min) you get a push:

| Verdict | Meaning | Bot action |
|---|---|---|
| CONFIRMED | District/KSCA page shows that sale time, or a new 2nd ODI event appeared | schedules queue join |
| CONTRADICTED | official page shows a different sale time | schedules join at the official time |
| LIKELY | 2+ news outlets agree, nothing official yet | re-checks every run |
| UNCONFIRMED | nothing backs it | re-checks every run |

Open rumours are re-checked until an hour after the claimed time (48 h if no time) and you
are pushed again when the verdict improves. Optional `rumor_feeds` (Atom URLs) in
config.json adds feed sources; Reddit blocks unauthenticated feeds, so none by default.
Only 2nd ODI / Bengaluru / Chinnaswamy / KSCA items count, and a "sale" time later than an
hour before first ball is treated as the match time, not a sale.

## Setup (Linux, systemd)

```bash
git clone https://github.com/Venkatakrishnan-Ramesh/cricket-ticket-monitor
cd cricket-ticket-monitor
pip install requests beautifulsoup4   # or your distro packages
./setup.sh                            # creates config.json with a random private topic + timer
python3 monitor.py --test-notify      # check the push arrives
```

Phone: install the **ntfy** app → `+` → enter the topic printed by `setup.sh`.
On Android set ntfy battery usage to *Unrestricted* for instant delivery.
Treat the topic like a password — anyone who knows it can read or send your alerts.

Keep the laptop awake and running:

```bash
systemd-run --user --unit=ticket-inhibit systemd-inhibit \
  --what=sleep:idle:handle-lid-switch --why="ticket monitor" sleep 12d
loginctl enable-linger   # keep timer running after logout
```

## Commands

| Task | Command |
|---|---|
| Run once now | `python3 monitor.py` |
| Test push | `python3 monitor.py --test-notify` |
| Logs | `journalctl --user -u ticket-monitor -f` |
| Tests | `python3 -m unittest -v test_monitor test_stands test_autobook` |
| Auto-book logs | `journalctl --user -u ticket-autobook -f` |
| Stop after match | `systemctl --user disable --now ticket-monitor.timer && systemctl --user stop ticket-inhibit` |

## Adapting to another match

1. Edit `MATCH_RE` in `monitor.py` for the teams (e.g. `india vs australia`).
2. Edit `sources` in `config.example.json` / `config.json` for the host association's pages.
3. Run the tests and add a case for the new spelling.

## License

MIT
