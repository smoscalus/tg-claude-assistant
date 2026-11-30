#!/usr/bin/env python3
"""Voice reminders: the assistant phones you at the given time.

    python scripts/remind.py add --in 90m "call mom"
    python scripts/remind.py add --at "2026-12-01 09:30" "stand-up meeting"
    python scripts/remind.py add --at 21:00 "take the laundry out"   # today (or tomorrow if past)
    python scripts/remind.py list
    python scripts/remind.py remove ID

Claude uses this itself when you ask it during a call ("remind me in an hour to...").
The running assistant checks the list every few seconds; times are local.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import store  # noqa: E402


def parse_in(value: str) -> timedelta:
    """'90m', '2h', '1h30m', '45s', '1d' -> timedelta."""
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", value.lower())
    if not parts or "".join(n + u for n, u in parts) != re.sub(r"\s+", "", value.lower()):
        raise argparse.ArgumentTypeError(f"bad duration {value!r}; use e.g. 90m, 2h, 1h30m")
    unit = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
    return sum((timedelta(**{unit[u]: float(n)}) for n, u in parts), timedelta())


def parse_at(value: str) -> datetime:
    now = datetime.now()
    for fmt in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%d.%m %H:%M", "%H:%M"):
        try:
            when = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            when = now.replace(hour=when.hour, minute=when.minute, second=0, microsecond=0)
            if when <= now:
                when += timedelta(days=1)
        elif fmt == "%d.%m %H:%M":
            when = when.replace(year=now.year)
        return when
    raise argparse.ArgumentTypeError(f"bad time {value!r}; use HH:MM or YYYY-MM-DD HH:MM")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    when = add.add_mutually_exclusive_group(required=True)
    when.add_argument("--in", dest="delay", type=parse_in)
    when.add_argument("--at", type=parse_at)
    add.add_argument("text")
    sub.add_parser("list")
    rm = sub.add_parser("remove")
    rm.add_argument("id")
    args = parser.parse_args()

    if args.cmd == "add":
        due = args.at or datetime.now() + args.delay
        item = store.add(store.REMINDERS, {"due": due.isoformat(timespec="seconds"), "text": args.text})
        print(f"Reminder {item['id']} set for {due:%Y-%m-%d %H:%M}: {args.text}")
    elif args.cmd == "list":
        items = sorted(store.load(store.REMINDERS), key=lambda i: i["due"])
        if not items:
            print("No reminders.")
        for i in items:
            print(f"{i['id']}  {i['due'].replace('T', ' ')[:16]}  {i['text']}")
    elif args.cmd == "remove":
        print("Removed." if store.remove(store.REMINDERS, args.id) else "No such reminder.")


if __name__ == "__main__":
    main()
