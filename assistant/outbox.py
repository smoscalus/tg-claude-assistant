"""Outgoing Telegram messages queued by scripts (scripts/notify.py).

The Telegram session belongs to the running assistant, so scripts don't log in
themselves: they append to `data/outbox.json` (files are copied to
`data/outbox/` first) and the assistant sends them to the owner.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import store

log = logging.getLogger(__name__)

TEXT_LIMIT = 4096      # Telegram message length, in UTF-16 code units
CAPTION_LIMIT = 1024   # document caption length (non-premium accounts)
MAX_ATTEMPTS = 5


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _cut(text: str, limit: int) -> int:
    """Largest prefix length (in chars) of `text` that fits `limit` UTF-16 units."""
    units = 0
    for i, ch in enumerate(text):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > limit:
            return i
    return len(text)


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    """Split text into Telegram-sized parts, preferring paragraph/line/word breaks."""
    text = text.strip()
    parts: list[str] = []
    while text:
        if _units(text) <= limit:
            parts.append(text)
            break
        end = _cut(text, limit)
        window = text[:end]
        for sep in ("\n\n", "\n", " "):
            pos = window.rfind(sep)
            if pos > end // 2:  # don't make tiny parts just to break nicely
                end = pos
                break
        parts.append(text[:end].rstrip())
        text = text[end:].lstrip()
    return [p for p in parts if p]


SendText = Callable[[str], Awaitable[None]]
SendFile = Callable[[str, str], Awaitable[None]]


class Outbox:
    TICK = 5

    def __init__(self, send_text: SendText, send_file: SendFile):
        self.send_text = send_text
        self.send_file = send_file
        self.wake = asyncio.Event()  # set by IPC to send right away

    async def run(self) -> None:
        while True:
            try:
                await self.flush()
            except Exception:  # noqa: BLE001 - never let the loop die
                log.exception("Outbox flush failed")
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.TICK)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    async def flush(self) -> None:
        for item in await asyncio.to_thread(store.load, store.OUTBOX):
            if item.get("failed"):  # kept for `notify.py list`; the owner removes it
                continue
            try:
                await self._send(item)
            except Exception as e:  # noqa: BLE001
                attempts = item.get("attempts", 0) + 1
                failed = attempts >= MAX_ATTEMPTS
                log.log(logging.ERROR if failed else logging.WARNING,
                        "Outbox %s: %s (attempt %d%s)", item["id"], e, attempts, ", giving up" if failed else "")
                await asyncio.to_thread(store.update, store.OUTBOX, item["id"], attempts=attempts,
                                        failed=failed, error=str(e)[:300])
                continue
            await asyncio.to_thread(self._done, item)

    async def _send(self, item: dict) -> None:
        if item["kind"] == "text":
            parts = split_text(item["text"])
            for n, part in enumerate(parts[item.get("sent", 0):], start=item.get("sent", 0)):
                await self.send_text(part)
                # Remember progress so a retry doesn't repeat parts already sent.
                item["sent"] = n + 1
                await asyncio.to_thread(store.update, store.OUTBOX, item["id"], sent=n + 1)
        elif item["kind"] == "file":
            caption = item.get("caption", "").strip()
            fits = _units(caption) <= CAPTION_LIMIT
            if not Path(item["path"]).is_file():
                raise FileNotFoundError(item["path"])
            await self.send_file(item["path"], caption if fits else "")
            if not fits:
                for part in split_text(caption):
                    await self.send_text(part)
        else:
            raise ValueError(f"unknown kind {item['kind']!r}")

    @staticmethod
    def _done(item: dict) -> None:
        store.remove(store.OUTBOX, item["id"])
        if item.get("kind") == "file" and item.get("copied"):
            path = Path(item["path"])
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()  # data/outbox/<id>/
            except OSError:
                pass
