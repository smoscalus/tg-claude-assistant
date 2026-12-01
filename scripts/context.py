#!/usr/bin/env python3
"""Start the voice conversation over, to save tokens.

    python scripts/context.py clear    # the next turn starts a new, empty conversation
    python scripts/context.py status
    python scripts/context.py cancel   # undo a clear that is not applied yet

The assistant applies it after the current reply. Old conversation files are
kept, and so are notes.md, reminders, watches, projects and workers.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from assistant import context  # noqa: E402


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "clear":
        context.request_clear()
        print("OK: after this reply, the next turn starts a new conversation.")
    elif action == "cancel":
        print("Cancelled." if context.cancel() else "There is no clear waiting to be applied.")
    elif action == "status":
        state = context.get()
        if not state:
            print("No clear is pending; the current conversation continues.")
        elif state.get("session_id"):
            print(f"Cleared; the new conversation is {state['session_id']}.")
        else:
            print("A clear is pending: the next turn starts a new conversation.")
    else:
        sys.exit(f"Usage: python {Path(__file__).name} [clear|status|cancel]")


if __name__ == "__main__":
    main()
