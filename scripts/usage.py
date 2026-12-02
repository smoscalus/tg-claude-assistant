#!/usr/bin/env python3
"""Claude subscription limits, the same numbers as /usage in Claude Code.

    python scripts/usage.py five-hour     # the 5-hour window: % used, % left, when it resets
    python scripts/usage.py week          # the weekly limit
    python scripts/usage.py all           # both

Text is in the assistant's language (WHISPER_LANGUAGE=ru -> Russian), written to be read aloud.
The assistant also phones you when a limit reaches USAGE_WARN_PERCENT (see .env).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import usage  # noqa: E402
from assistant.config import load_config  # noqa: E402

COMMANDS = {"five-hour": ["five_hour"], "5h": ["five_hour"], "session": ["five_hour"],
            "week": ["seven_day"], "weekly": ["seven_day"], "all": list(usage.WINDOWS)}


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("which", choices=COMMANDS, help="five-hour | week | all")
    args = parser.parse_args()

    cfg = load_config(require_telegram=False)
    lang = cfg.whisper_language or "en"
    try:
        windows = usage.fetch(cfg.claude_bin, cfg.usage_source)
    except usage.UsageError as e:
        sys.exit(("Не удалось узнать лимиты Claude: " if lang.startswith("ru") else
                  "Could not get the Claude limits: ") + str(e))
    print("\n".join(usage.describe(windows[k], lang) for k in COMMANDS[args.which]))


if __name__ == "__main__":
    main()
