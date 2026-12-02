"""Entry point: `python -m assistant` (daemon) or `python -m assistant --announce-file F`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

# Windows without Developer Mode can't symlink; HF falls back to copies, which is fine.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
from pathlib import Path

from .app import Assistant
from .config import PROJECT_ROOT, load_config


def main() -> None:
    parser = argparse.ArgumentParser(description="Telegram voice bridge to Claude Code")
    parser.add_argument("--announce-file", type=Path, help="call the owner, read this file, then exit")
    parser.add_argument("--announce", help="call the owner, say this text, then exit")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # Windows consoles default to a legacy codepage
            stream.reconfigure(encoding="utf-8", errors="replace")

    cfg = load_config()
    session_file = cfg.session_dir / f"{cfg.session_name}.session"
    if not session_file.exists():
        sys.exit(f"Session {session_file} not found. Run `python setup.py` first.")

    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=cfg.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(log_dir / "assistant.log", encoding="utf-8")],
    )
    for noisy in ("pyrogram", "httpx", "httpx2", "huggingface_hub", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if os.getenv("CLAUDE_PERMISSIONS") is None:
        logging.getLogger("assistant").warning(
            "CLAUDE_PERMISSIONS is not set: Claude runs with FULL access to this computer, as before. "
            "Set it in .env to 'full' to confirm, or to 'restricted'.")
    logging.getLogger("assistant").info("Claude permissions: %s; voice folder: %s", cfg.permissions,
                                        cfg.claude_workdir)

    text = None
    if args.announce_file or args.announce:
        logging.getLogger("assistant").info("One-shot call mode started (pid %s)", os.getpid())
    if args.announce_file:
        text = args.announce_file.read_text(encoding="utf-8")
        args.announce_file.unlink(missing_ok=True)
    elif args.announce:
        text = args.announce

    async def run() -> None:
        # Create clients inside the running loop: PyTgCalls/Pyrogram bind to
        # the loop that is current when they are constructed.
        await Assistant(cfg).run(announce_text=text)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
