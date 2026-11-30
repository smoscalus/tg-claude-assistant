#!/usr/bin/env python3
"""Send the owner a Telegram message or file from a script.

    python scripts/notify.py text "Tests passed: 42/42"
    python scripts/notify.py text - < report.txt              # text from stdin
    python scripts/notify.py file TEST_REPORT.md "Test report for the bot"
    python scripts/notify.py list | remove ID                  # what is still waiting

The running assistant owns the Telegram session, so this only queues the
message (data/outbox.json; files are copied to data/outbox/) and the
assistant sends it within seconds. Long text is split into several messages;
files go as documents. If the assistant isn't running, the message waits
until it starts.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import ipc, store  # noqa: E402
from assistant.config import load_config  # noqa: E402

MAX_FILE_BYTES = 2000 * 1024 * 1024  # Telegram's limit for regular accounts
WAIT_SECONDS = 60


def wait_sent(item_id: str) -> str:
    """Nudge the running assistant and wait: 'sent', 'failed', 'offline', 'outdated' or 'pending'."""
    cfg = load_config(require_telegram=False)
    resp = ipc.send(cfg.ipc_host, cfg.ipc_port, cfg.ipc_token, "outbox")
    if resp is None:
        return "offline"
    if not resp.get("ok"):  # an assistant started before notify.py existed
        return "outdated"
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        item = next((i for i in store.load(store.OUTBOX) if i["id"] == item_id), None)
        if item is None:
            return "sent"
        if item.get("failed"):
            return "failed"
        time.sleep(0.5)
    return "pending"


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("text")
    t.add_argument("text", help="the message, or - to read it from stdin")
    f = sub.add_parser("file")
    f.add_argument("path")
    f.add_argument("caption", nargs="?", default="")
    for p in (t, f):
        p.add_argument("--no-wait", action="store_true", help="queue and return without waiting for delivery")
    sub.add_parser("list")
    rm = sub.add_parser("remove")
    rm.add_argument("id")
    args = parser.parse_args()

    if args.cmd == "text":
        text = sys.stdin.read() if args.text == "-" else args.text
        if not text.strip():
            sys.exit("Empty message.")
        item = store.add(store.OUTBOX, {"kind": "text", "text": text})
        what = f"message ({len(text)} chars)"
    elif args.cmd == "file":
        src = Path(args.path).expanduser().resolve()
        if not src.is_file():
            sys.exit(f"No such file: {src}")
        if src.stat().st_size == 0:
            sys.exit(f"File is empty: {src}")
        if src.stat().st_size > MAX_FILE_BYTES:
            sys.exit(f"File is too big for Telegram (over 2000 MB): {src}")
        # Copy it, so the file can change or be deleted before the assistant sends it.
        item_id = uuid.uuid4().hex[:6]
        dest = store.OUTBOX_FILES / item_id / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        item = store.add(store.OUTBOX, {"id": item_id, "kind": "file", "path": str(dest),
                                        "caption": args.caption, "copied": True})
        what = f"file {src.name}"
    elif args.cmd == "list":
        items = store.load(store.OUTBOX)
        if not items:
            print("Nothing waiting to be sent.")
        for i in items:
            body = Path(i["path"]).name if i["kind"] == "file" else i["text"].replace("\n", " ")[:60]
            tries = f"  (FAILED: {i.get('error')})" if i.get("failed") else (
                f"  (retrying, {i['attempts']} failed attempts)" if i.get("attempts") else "")
            print(f"{i['id']}  {i['kind']:4}  {body}{tries}")
        return
    else:
        items = [i for i in store.load(store.OUTBOX) if i["id"] == args.id]
        if not items or not store.remove(store.OUTBOX, args.id):
            sys.exit("No such message.")
        if items[0].get("copied"):
            shutil.rmtree(store.OUTBOX_FILES / args.id, ignore_errors=True)
        print("Removed.")
        return

    state = "pending" if args.no_wait else wait_sent(item["id"])
    if state == "sent":
        print(f"Sent {what} to the owner.")
    elif state == "failed":
        error = next((i.get("error") for i in store.load(store.OUTBOX) if i["id"] == item["id"]), "")
        sys.exit(f"Could not send {what}: {error}. It stays in the outbox as {item['id']} (see list/remove).")
    elif state == "offline":
        print(f"Queued {what} as {item['id']}: the assistant isn't running; it will be sent when it starts.")
    elif state == "outdated":
        print(f"Queued {what} as {item['id']}: the running assistant is an older version; "
              "it will be sent after the assistant restarts.")
    else:
        print(f"Queued {what} as {item['id']}; the assistant will send it shortly.")


if __name__ == "__main__":
    main()
