#!/usr/bin/env python3
"""Computer watchdog: the assistant phones you when something finishes.

    python scripts/watch.py process blender "the render"      # by name (all matching processes)
    python scripts/watch.py process 12345 "the build"          # by PID
    python scripts/watch.py file "D:/Downloads/movie.mkv" "the download"
    python scripts/watch.py list
    python scripts/watch.py remove ID

A process watch fires when the process has exited; a file watch fires when
the file exists and hasn't grown for a minute (browser temp files such as
.crdownload/.part must be gone). Low disk space is watched automatically
(DISK_MIN_FREE_GB in .env).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psutil  # noqa: E402

from assistant import store  # noqa: E402


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    proc = sub.add_parser("process")
    proc.add_argument("target", help="process name (e.g. blender) or PID")
    proc.add_argument("label", nargs="?", default="")
    f = sub.add_parser("file")
    f.add_argument("path")
    f.add_argument("label", nargs="?", default="")
    sub.add_parser("list")
    rm = sub.add_parser("remove")
    rm.add_argument("id")
    args = parser.parse_args()

    if args.cmd == "process":
        if args.target.isdigit():
            pid = int(args.target)
            if not psutil.pid_exists(pid):
                sys.exit(f"No process with PID {pid}.")
            name = psutil.Process(pid).name()
            item = {"kind": "process", "pid": pid, "name": name}
        else:
            name = args.target.lower().removesuffix(".exe")
            running = [p for p in psutil.process_iter(["name"])
                       if (p.info["name"] or "").lower().removesuffix(".exe") == name]
            if not running:
                sys.exit(f"No running process called {args.target!r}.")
            item = {"kind": "process", "name": name}
        item["label"] = args.label or name
        item = store.add(store.WATCHES, item)
        print(f"Watch {item['id']}: will call when {item['label']} ({name}) finishes.")
    elif args.cmd == "file":
        path = str(Path(args.path).expanduser().resolve())
        item = store.add(store.WATCHES, {"kind": "file", "path": path, "label": args.label or Path(path).name})
        print(f"Watch {item['id']}: will call when {path} is complete.")
    elif args.cmd == "list":
        items = store.load(store.WATCHES)
        if not items:
            print("Nothing is being watched.")
        for i in items:
            target = i.get("path") or (f"PID {i['pid']}" if i.get("pid") else i.get("name"))
            print(f"{i['id']}  {i['kind']:7}  {i['label']}  ({target})")
    elif args.cmd == "remove":
        print("Removed." if store.remove(store.WATCHES, args.id) else "No such watch.")


if __name__ == "__main__":
    main()
