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
    if re.search(r"sold[\s_-]*out", blob):
        return "sold_out"
    if re.search(r"15\s*\+|more[\s_-]*than[\s_-]*15|\bhigh\b|plenty|\bavail", blob) and "unavail" not in blob:
        return "high"
    if re.search(r"<\s*15|&lt;\s*15|less[\s_-]*than[\s_-]*15|\blow\b|limited", blob):
        return "low"
    if re.search(r"\bn/?a\b|not[\s_-]*available|unavailable|disabled|empty", blob):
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


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "text/html",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def notify(msg, ntfy_topic=None):
    print(f"\a*** ALERT: {msg}", flush=True)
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
    ap.add_argument("--dump", metavar="FILE", help="save fetched HTML to FILE and exit")
    ap.add_argument("--interval", type=int, default=300, help="seconds between checks (default 300)")
    ap.add_argument("--ntfy-topic", default=os.environ.get("NTFY_TOPIC"))
    args = ap.parse_args()

    url = BASE + "?" + urllib.parse.urlencode(PARAMS)
    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as f:
            f.write(fetch(url))
        print(f"saved {args.dump}")
        return

    last = None
    while True:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            res = find_target(fetch(url), TARGET_DAY)
            if res is None:
                state = "not_found"
                print(f"[{now}] May {TARGET_DAY}: day cell not found in HTML "
                      f"(calendar may be JS-rendered; run --dump and inspect)")
            else:
                state = res["status"]
                print(f"[{now}] May {TARGET_DAY}: {state}  (text={res['text']!r})")
                if state in ("low", "high") and state != last:
                    extra = (" (<15 left: confirm 2 are available)" if state == "low" else "")
                    notify(f"GoldStar May {TARGET_DAY} 2027 Anchorage->Seward OPEN{extra}. "
                           f"Need {PARTY_SIZE} seats. {url}", args.ntfy_topic)
                elif state == "unknown" and state != last:
                    print(f"    unrecognized status; classes={res['classes']!r}")
            last = state
        except Exception as e:
            print(f"[{now}] error: {e}", file=sys.stderr)
        if args.once:
            return
        time.sleep(args.interval + random.randint(-30, 30))


if __name__ == "__main__":
    main()
