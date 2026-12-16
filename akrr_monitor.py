#!/usr/bin/env python3
"""
Alaska Railroad availability monitor (stdlib only, Python 3.8+).

Watches the Coastal Classic, Anchorage -> Seward, GoldStar calendar for one date
and alerts you when that date stops being "Sold Out".

Legend used by the site:  Sold Out | < 15 seats | 15+ seats | N/A

Usage:
  python3 akrr_monitor.py                      # poll forever, every ~5 min
  python3 akrr_monitor.py --once               # single check, then exit
  python3 akrr_monitor.py --dump page.html     # save raw HTML to inspect/debug
  python3 akrr_monitor.py --ntfy-topic my-secret-topic-123   # phone push via ntfy.sh

Phone alerts: install the free "ntfy" app, subscribe to your topic name
(pick something long and unguessable), and pass --ntfy-topic.
"""
import argparse
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser

BASE = "https://www.alaskarailroad.com/ride-a-train/availability-calendar"
PARAMS = {
    "service_type_id": 3,          # Coastal Classic
    "outbound_from_region": 6002,  # Anchorage
    "outbound_to_region": 6032,    # Seward
    "service_class": "g",          # GoldStar
    "the_year": 2027,
    "the_month": "05",
}
TARGET_DAY = 14
PARTY_SIZE = 2


class CellParser(HTMLParser):
    """Collects (classes, text) for every td/li/div/a/span that looks like a day cell."""

    def __init__(self):
        super().__init__()
        self.stack = []   # [tag, classes, text_parts]
        self.cells = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "") + " " + (a.get("data-status") or "") + " " + (a.get("title") or "")
        self.stack.append([tag, cls.strip().lower(), []])

    def handle_data(self, data):
        t = data.strip()
        if t:
            for item in self.stack:
                item[2].append(t)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                t, cls, parts = self.stack[i]
                del self.stack[i:]
                if t in ("td", "li", "div", "a", "span"):
                    self.cells.append((t, cls, " ".join(parts)))
                break


def classify(text, classes):
    """Return one of: sold_out, low, high, na, unknown."""
    blob = f"{text} {classes}".lower()
    # The site's own legend classes come first (exact, unambiguous).
    if "sold-out" in blob or "sold_out" in blob:
        return "sold_out"
    if "less-than-10" in blob:
        return "low"
    if "plenty-of-seats" in blob:
        return "high"
    if "not-available" in blob:
        return "na"
    if re.search(r"sold[\s_-]*out", blob):
        return "sold_out"
    if re.search(r"<\s*15|&lt;\s*15|less[\s_-]*than[\s_-]*15", blob):
        return "low"
    if re.search(r"15\s*\+|more[\s_-]*than[\s_-]*15", blob):
        return "high"
    if re.search(r"\bn/?a\b|unavailable", blob):
        return "na"
    return "unknown"


def find_target(html, day):
    p = CellParser()
    p.feed(html)
    # Smallest cell whose text starts with the day number = the day's own cell.
    cands = [
        (len(text), tag, cls, text)
        for tag, cls, text in p.cells
        if re.match(rf"^0?{day}(\D|$)", text) and len(text) < 120
    ]
    if not cands:
        return None
    cands.sort()
    _, tag, cls, text = cands[0]
    return {"text": text, "classes": cls, "status": classify(text, cls)}


EVENTS_URL = "https://www.alaskarailroad.com/ride-a-train/availability-calendar/events.json"
DATE_PATTERNS = ["2027-05-14", "20270514", "05/14/2027", "5/14/2027", "May 14, 2027", "May 14 2027"]


def events_variants():
    base = dict(PARAMS)
    return [
        ("plain", base),
        ("fullcalendar", {**base, "start": "2027-05-01", "end": "2027-06-01"}),
        ("fullcalendar-wide", {**base, "start": "2027-04-25", "end": "2027-06-07"}),
        ("fullcalendar-ts", {**base, "start": 1619827200, "end": 1622505600}),
    ]


def fetch_json_text(params):
    url = EVENTS_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": BASE + "?" + urllib.parse.urlencode(PARAMS),
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode("utf-8", "replace")


def walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def find_in_json(text):
    """Look for the target date in the JSON feed. Returns dict or None."""
    import json
    try:
        data = json.loads(text)
    except ValueError:
        return None
    best = None
    for d in walk(data):
        flat = json.dumps(d)
        if any(p in flat for p in DATE_PATTERNS) and (best is None or len(flat) < len(best)):
            best = flat   # smallest entry mentioning the date = that day's own record
    if best is None:
        return None
    return {"text": best[:300], "classes": best, "status": classify(best, best)}


def check_events():
    """Try request variants until one contains the target date. Returns (res, variant, log)."""
    log = []
    for name, params in events_variants():
        try:
            code, text = fetch_json_text(params)
        except Exception as e:
            log.append(f"{name}: error {e}")
            continue
        res = find_in_json(text)
        log.append(f"{name}: HTTP {code}, {len(text)} chars, date found: {bool(res)}")
        if res:
            return res, name, log
    return None, None, log


def dump_feed(path):
    out = []
    for name, params in events_variants():
        out.append(f"##### VARIANT {name}: {params}")
        try:
            code, text = fetch_json_text(params)
            out.append(f"HTTP {code}, {len(text)} chars")
            out.append(text[:6000])
        except Exception as e:
            out.append(f"ERROR {e}")
        out.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "text/html",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def notify(msg, ntfy_topic=None):
    print(f"\a*** ALERT: {msg}", flush=True)
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            api = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org")
            data = urllib.parse.urlencode({"chat_id": chat, "text": "\U0001F682 " + msg}).encode()
            urllib.request.urlopen(f"{api}/bot{token}/sendMessage", data=data, timeout=15).read()
            print("(telegram sent)", flush=True)
        except Exception as e:
            print(f"(telegram failed: {e})", file=sys.stderr)
    if ntfy_topic:
        try:
            req = urllib.request.Request(
                f"https://ntfy.sh/{ntfy_topic}",
                data=msg.encode(),
                headers={"Title": "Alaska Railroad seats!", "Priority": "urgent", "Tags": "train"},
            )
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            print(f"(ntfy failed: {e})", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--heartbeat", action="store_true", help="send a daily check-in message and exit")
    ap.add_argument("--dump", metavar="FILE", help="save fetched HTML to FILE and exit")
    ap.add_argument("--interval", type=int, default=300, help="seconds between checks (default 300)")
    ap.add_argument("--ntfy-topic", default=os.environ.get("NTFY_TOPIC"))
    args = ap.parse_args()

    url = BASE + "?" + urllib.parse.urlencode(PARAMS)
    if args.heartbeat:
        runs = os.environ.get("RUNS", "?")
        bad = os.environ.get("BAD", "?")
        try:
            res, variant, log = check_events()
            state = res["status"] if res else "not found in data feed"
        except Exception as e:
            state = f"could not read the calendar ({e})"
        label = {"sold_out": "Sold Out", "low": "OPEN (<15 seats)", "high": "OPEN (15+ seats)", "na": "N/A"}.get(state, state)
        when = datetime.now().strftime("%b %d")
        notify(f"Daily check-in ({when}): May {TARGET_DAY} GoldStar is {label}. "
               f"Monitor ran {runs} checks in the last 24h ({bad} had errors or alerts).", args.ntfy_topic)
        return
    if args.dump:
        dump_feed(args.dump)
        print(f"saved {args.dump}")
        return

    last = None
    alerted = False
    while True:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            res, variant, log = check_events()
            if res is None:
                state = "not_found"
                print(f"[{now}] May {TARGET_DAY}: not found in data feed. " + " | ".join(log))
            else:
                state = res["status"]
                print(f"[{now}] May {TARGET_DAY}: {state}  (text={res['text']!r})")
                if state in ("low", "high") and state != last:
                    extra = (" (<15 left: confirm 2 are available)" if state == "low" else "")
                    notify(f"GoldStar May {TARGET_DAY} 2027 Anchorage->Seward OPEN{extra}. "
                           f"Need {PARTY_SIZE} seats. {url}", args.ntfy_topic)
                    alerted = True
                elif state == "unknown" and state != last:
                    print(f"    unrecognized status; classes={res['classes']!r}")
            last = state
        except Exception as e:
            print(f"[{now}] error: {e}", file=sys.stderr)
        if args.once:
            if alerted:
                # Non-zero exit makes the GitHub run show as "failed", and GitHub
                # emails you about failed runs. This is the email backup alert.
                print("SEATS OPEN - exiting with error so GitHub emails you.", flush=True)
                sys.exit(1)
            return
        time.sleep(args.interval + random.randint(-30, 30))


if __name__ == "__main__":
    main()
