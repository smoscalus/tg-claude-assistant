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

from . import roster, store, usage
from .config import Config

log = logging.getLogger(__name__)

PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".download", ".opdownload", ".tmp")
FILE_STABLE_SECONDS = 60
DISK_CHECK_SECONDS = 300
USAGE_CHECK_SECONDS = 300
# Check more often near the limit, so that fast spending doesn't run far past the threshold:
# (percent points still to go, seconds between checks).
USAGE_NEAR = ((10, 60), (25, 120))

Notify = Callable[[str, str | None], Awaitable[None]]
PauseCalls = Callable[[], Awaitable[list[str]]]


class Watchdog:
    TICK = 15

    def __init__(self, cfg: Config, notify: Notify, pause_calls: PauseCalls | None = None):
        self.cfg = cfg
        self.notify = notify
        self.pause_calls = pause_calls  # pauses phone requests still running after a hang-up
        self._usage_interval = USAGE_CHECK_SECONDS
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
        if 0 < self.cfg.usage_warn_percent <= 100 and time.monotonic() - self._last_usage_check >= self._usage_interval:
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
        """At the threshold: pause the workers (no model involved), then phone the owner."""
        try:
            windows = usage.fetch(self.cfg.claude_bin, self.cfg.usage_source)
        except Exception as e:  # noqa: BLE001 - offline, logged out...: try again later
            log.warning("Claude usage check failed: %s", e)
            return  # the interval stays: still short if we were close to the threshold
        now = datetime.now()
        alerted = []
        for a in store.load(store.USAGE_ALERTS):
            if datetime.fromisoformat(a["until"]) < now:  # forget windows that have already reset
                store.remove(store.USAGE_ALERTS, a["id"])
            else:
                alerted.append(a)
        crossed, to_go = [], []
        for w in windows.values():
            if w.resets_at and w.resets_at < now:
                continue  # old cached numbers of a window that is over
            if any(self._same_window(a, w) for a in alerted):
                continue
            if w.used < self.cfg.usage_warn_percent:
                to_go.append(self.cfg.usage_warn_percent - w.used)
                continue
            # Once per window.
            until = w.resets_at or now + timedelta(hours=1)
            store.add(store.USAGE_ALERTS, {"key": w.key, "until": until.isoformat()})
            crossed.append(w)
        margin = min(to_go, default=float("inf"))
        self._usage_interval = next((sec for near, sec in USAGE_NEAR if margin <= near), USAGE_CHECK_SECONDS)
        if crossed:
            self._pause_and_call(crossed, now)

    @staticmethod
    def _same_window(alert: dict, w: usage.Window) -> bool:
        """Is `alert` about this window? The reported reset time can differ slightly between checks."""
        if alert["key"].split("@")[0] != w.kind:
            return False
        return not w.resets_at or abs(w.resets_at - datetime.fromisoformat(alert["until"])) < timedelta(minutes=30)

    def _pause_and_call(self, crossed: list[usage.Window], now: datetime) -> None:
        paused = roster.pause_workers()
        resumable = {w["id"] for w in roster.workers() if w.get("session_id")}
        names = [w["project"] for w in paused]
        if self.pause_calls:
            try:
                names += asyncio.run_coroutine_threadsafe(self.pause_calls(), self._loop).result(timeout=15)
            except Exception:  # noqa: BLE001 - the call must still happen
                log.exception("Could not pause the phone requests")
        names = list(dict.fromkeys(names))
        log.info("Usage limit: paused %s", ", ".join(names) or "nothing")

        lang = self.cfg.whisper_language or "en"
        text = " ".join([*(usage.warning(w, lang, now) for w in crossed), usage.paused_text(names, lang)])
        limits = "; ".join(
            f"{'5-hour' if w.kind == 'five_hour' else 'weekly'} limit {w.used:.0f}% used ({w.left:.0f}% left)"
            + (f", resetting at {w.resets_at:%Y-%m-%d %H:%M} local time" if w.resets_at else "")
            for w in crossed)
        stopped = "; ".join(
            f"worker {w['id']} in {w['project']}"
            + ("" if w["id"] in resumable else
               f" (no saved conversation yet, so start it again with its task: {w['task'][:300]})")
            for w in paused) or "none"
        phone = ", ".join(n for n in names if n not in {w["project"] for w in paused})
        self.loop_call(text, (
            f"[Note: you just phoned the user because of their Claude plan: {limits}. The system itself "
            f"has already paused the running work. Background workers paused: {stopped}."
            + (f" Phone requests paused in projects: {phone}." if phone else "")
            + " Resume only when the user asks: `agents.py tell ID \"continue\"` goes on in the same "
              "conversation. While some limit is left they may want something else, e.g. to shut down "
              "the computer.]"))

    def start(self) -> asyncio.Task:
        self._loop = asyncio.get_running_loop()
        return asyncio.create_task(self.run())
