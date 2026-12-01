#!/usr/bin/env python3
"""Hand the current phone call to a project worker, or back to Jarvis.

    python scripts/switch.py project NAME   # talk to that project's worker directly
    python scripts/switch.py jarvis         # back to the orchestrator
    python scripts/switch.py friend         # the light chat friend (Zyablik)

Claude runs this during a call when the owner asks in words the assistant didn't
recognise by itself. The call is switched after the current reply.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from assistant import ipc  # noqa: E402
from assistant.config import load_config  # noqa: E402


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("jarvis")
    sub.add_parser("friend")
    sub.add_parser("project").add_argument("name")
    args = parser.parse_args()
    cfg = load_config(require_telegram=False)
    target = {"project": getattr(args, "name", ""), "friend": "@friend"}.get(args.cmd, "")
    response = ipc.send(cfg.ipc_host, cfg.ipc_port, cfg.ipc_token, "switch", target=target)
    if not response:
        sys.exit("The assistant is not running.")
    if not response.get("ok"):
        sys.exit(f"Not switched: {response.get('error')}")
    print("OK: the call switches after this reply. Say at most a few words; the new speaker introduces itself.")


if __name__ == "__main__":
    main()
