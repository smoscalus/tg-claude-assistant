"""Reminders and the computer watchdog.

Every few seconds: fire due reminders, check watched processes/files, and
(less often) look for drives that are running out of space. Each event is
handed to `notify(text, context)`, which phones the owner.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path

import psutil

from . import store, usage
from .config import Config

log = logging.getLogger(__name__)

PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".download", ".opdownload", ".tmp")
FILE_STABLE_SECONDS = 60
DISK_CHECK_SECONDS = 300
USAGE_CHECK_SECONDS = 300

Notify = Callable[[str, str | None], Awaitable[None]]


class Watchdog:
    TICK = 15

    def __init__(self, cfg: Config, notify: Notify):
        self.cfg = cfg
        self.notify = notify
        self._file_seen: dict[str, tuple[int, float]] = {}  # watch id -> (size, since)
        self._disk_alerted: set[str] = set()
        self._last_disk_check = float("-inf")
        self._last_usage_check = float("-inf")

    def _fire(self, text: str, context: str | None = None) -> None:
        log.info("Watchdog: %s", text)
        asyncio.create_task(self.notify(text, context))

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:  # noqa: BLE001 - never let the loop die
                log.exception("Watchdog check failed")
            await asyncio.sleep(self.TICK)

    async def check(self) -> None:
        await asyncio.to_thread(self._check_reminders)
        await asyncio.to_thread(self._check_watches)
        if self.cfg.disk_min_free_gb > 0 and time.monotonic() - self._last_disk_check >= DISK_CHECK_SECONDS:
            self._last_disk_check = time.monotonic()
            await asyncio.to_thread(self._check_disks)
        if 0 < self.cfg.usage_warn_percent <= 100 and time.monotonic() - self._last_usage_check >= USAGE_CHECK_SECONDS:
            self._last_usage_check = time.monotonic()
            await asyncio.to_thread(self._check_usage)

    # ------------------------------------------------------------ reminders
    def _check_reminders(self) -> None:
        now = datetime.now()
        for r in store.load(store.REMINDERS):
            due = datetime.fromisoformat(r["due"])
            if due > now:
                continue
            store.remove(store.REMINDERS, r["id"])
            late = now - due > timedelta(minutes=10)  # e.g. the computer was off
            text = self.cfg.reminder_text.format(text=r["text"])
            context = (f"[Note: you just phoned the user with a reminder they asked for: \"{r['text']}\""
                       + (f" (it was due at {due:%H:%M}, you are late because the assistant was offline)"
                          if late else "") + ".]")
            self.loop_call(text, context)

    def loop_call(self, text: str, context: str | None) -> None:
        # Called from a worker thread: hop back onto the event loop.
        self._loop.call_soon_threadsafe(self._fire, text, context)

    # ------------------------------------------------------------- watches
    def _check_watches(self) -> None:
        for w in store.load(store.WATCHES):
            try:
                done = self._process_done(w) if w["kind"] == "process" else self._file_done(w)
            except Exception as e:  # noqa: BLE001
                log.warning("Watch %s: %s", w.get("id"), e)
                continue
            if done:
                store.remove(store.WATCHES, w["id"])
                self._file_seen.pop(w["id"], None)
                text = self.cfg.watch_done_text.format(label=w["label"])
                self.loop_call(text, f"[Note: you just phoned the user to say that {w['label']} has finished.]")

    @staticmethod
    def _process_done(w: dict) -> bool:
        if w.get("pid"):
            try:
                return psutil.Process(w["pid"]).name().lower().removesuffix(".exe") != w["name"].lower().removesuffix(".exe")
            except psutil.NoSuchProcess:
                return True
        name = w["name"].lower()
        return not any((p.info["name"] or "").lower().removesuffix(".exe") == name
                       for p in psutil.process_iter(["name"]))

    def _file_done(self, w: dict) -> bool:
        path = Path(w["path"])
        if not path.exists() or any(Path(str(path) + s).exists() for s in PARTIAL_SUFFIXES):
            self._file_seen.pop(w["id"], None)
            return False
        size = path.stat().st_size
        seen = self._file_seen.get(w["id"])
        if not seen or seen[0] != size:
            self._file_seen[w["id"]] = (size, time.monotonic())
            return False
        return time.monotonic() - seen[1] >= FILE_STABLE_SECONDS

    # --------------------------------------------------------------- disks
    def _check_disks(self) -> None:
        limit = self.cfg.disk_min_free_gb
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype or (psutil.WINDOWS and "fixed" not in part.opts):
                continue
            try:
                free_gb = psutil.disk_usage(part.mountpoint).free / 1024**3
            except OSError:
                continue
            drive = part.mountpoint.rstrip("\\/") or part.mountpoint
            if free_gb < limit and drive not in self._disk_alerted:
                self._disk_alerted.add(drive)
                text = self.cfg.disk_low_text.format(drive=drive, free=f"{free_gb:.1f}")
                self.loop_call(text, f"[Note: you just phoned the user because drive {drive} has only "
                                     f"{free_gb:.1f} GB free. Offer to help find what takes the space.]")
            elif free_gb > limit * 1.2:
                self._disk_alerted.discard(drive)

    # ------------------------------------------------- Claude plan limits
    def _check_usage(self) -> None:
        try:
            windows = usage.fetch(self.cfg.claude_bin)
        except Exception as e:  # noqa: BLE001 - offline, logged out...: try again later
            log.warning("Claude usage check failed: %s", e)
            return
        now = datetime.now()
        alerted = store.load(store.USAGE_ALERTS)
        for a in alerted:  # forget windows that have already reset
            if datetime.fromisoformat(a["until"]) < now:
                store.remove(store.USAGE_ALERTS, a["id"])
        warned = {a["key"] for a in alerted}
        lang = self.cfg.whisper_language or "en"
        for w in windows.values():
            if w.used < self.cfg.usage_warn_percent or w.key in warned:
                continue
            # One call per window: the key changes only when the limit resets.
            until = w.resets_at or now + timedelta(hours=1)
            store.add(store.USAGE_ALERTS, {"key": w.key, "until": until.isoformat()})
            name = "5-hour" if w.kind == "five_hour" else "weekly"
            reset = f", resetting at {w.resets_at:%Y-%m-%d %H:%M} local time" if w.resets_at else ""
            self.loop_call(usage.warning(w, lang, now),
                           f"[Note: you just phoned the user because their {name} Claude plan limit is "
                           f"{w.used:.0f}% used ({w.left:.0f}% left){reset}. You advised pausing work "
                           "until it resets; help them decide (e.g. stop running workers).]")

    def start(self) -> asyncio.Task:
        self._loop = asyncio.get_running_loop()
        return asyncio.create_task(self.run())
