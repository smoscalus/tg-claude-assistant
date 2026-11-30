"""Power-outage schedule watcher.

Fetches the hourly outage schedule for your group and warns you shortly
before the power goes off. Providers are small parsers for a utility's
website; add your own to PROVIDERS.

Times are taken as the computer's local time (the schedules are published
in local time too).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import Config

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


@dataclass(frozen=True)
class Outage:
    start: datetime
    end: datetime


def merge_slots(slots: list[tuple[datetime, datetime]]) -> list[Outage]:
    """Merge adjacent/overlapping off-intervals (also across midnight)."""
    merged: list[list[datetime]] = []
    for start, end in sorted(slots):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [Outage(s, e) for s, e in merged]


# --------------------------------------------------------------- providers
def parse_oblenergo_cv(html: str, group: str, maybe_is_off: bool = False) -> list[Outage]:
    """Chernivtsioblenergo, https://oblenergo.cv.ua/shutdowns/

    Each group has `<div id="infN">` with 48 half-hour cells:
    `<o>в</o>` = off, `<u>з</u>` = on, `<s>мз</s>` = maybe on.
    The schedule's date is the nearest `dd.mm.yyyy` before the block, which
    also covers the next day's table once it is published.
    """
    slots: list[tuple[datetime, datetime]] = []
    seen_dates: set[datetime] = set()
    for block in re.finditer(rf'<div id="inf{re.escape(group)}"[^>]*>(.*?)</div>', html, re.S):
        dates = re.findall(r"(\d{2})\.(\d{2})\.(\d{4})", html[: block.start()])
        if not dates:
            continue
        d, m, y = dates[-1]
        day = datetime(int(y), int(m), int(d))
        if day in seen_dates:
            continue
        seen_dates.add(day)
        cells = re.findall(r"<(u|o|s)>", block.group(1))
        step = timedelta(days=1) / max(len(cells), 1)  # 48 cells -> 30 minutes
        off_tags = {"o", "s"} if maybe_is_off else {"o"}
        for i, tag in enumerate(cells):
            if tag in off_tags:
                slots.append((day + i * step, day + (i + 1) * step))
    if not seen_dates:
        raise ValueError(f"group {group} not found on the page (has the site layout changed?)")
    return merge_slots(slots)


PROVIDERS: dict[str, tuple[str, Callable[..., list[Outage]]]] = {
    "oblenergo_cv": ("https://oblenergo.cv.ua/shutdowns/", parse_oblenergo_cv),
}


def _fetch(url: str) -> str:
    import requests

    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    r.raise_for_status()
    r.encoding = r.encoding or "utf-8"
    return r.text


async def fetch_outages(cfg: Config) -> list[Outage]:
    default_url, parser = PROVIDERS[cfg.outage_provider]
    html = await asyncio.to_thread(_fetch, cfg.outage_url or default_url)
    return parser(html, cfg.outage_group, cfg.outage_maybe_is_off)


def describe(outages: list[Outage], now: datetime) -> str:
    upcoming = [o for o in outages if o.end > now]
    if not upcoming:
        return "no outages scheduled"
    return ", ".join(f"{o.start:%d.%m %H:%M}-{o.end:%H:%M}" for o in upcoming)


class OutageWatcher:
    """Polls the schedule and calls `on_warning(outage)` once per outage."""

    TICK = 20  # seconds between checks of the warning time

    def __init__(self, cfg: Config, on_warning: Callable[[Outage], Awaitable[None]]):
        self.cfg = cfg
        self.on_warning = on_warning
        self.outages: list[Outage] = []
        self._warned: set[datetime] = set()
        # loop.time() is the system uptime on Windows, so start from -inf to
        # fetch right away even when the computer has only just booted.
        self._last_fetch = float("-inf")
        self._last_summary = ""

    async def refresh(self) -> None:
        try:
            outages = await fetch_outages(self.cfg)
        except Exception as e:  # noqa: BLE001 - keep the last known schedule
            log.warning("Could not update the outage schedule: %s", e)
            return
        self.outages = outages
        summary = describe(outages, datetime.now())
        if summary != self._last_summary:
            log.info("Outage schedule for group %s: %s", self.cfg.outage_group, summary)
            self._last_summary = summary

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        warn = timedelta(minutes=self.cfg.outage_warn_minutes)
        while True:
            if loop.time() - self._last_fetch >= self.cfg.outage_poll_minutes * 60:
                self._last_fetch = loop.time()
                await self.refresh()
            now = datetime.now()
            for outage in self.outages:
                if outage.start - warn <= now < outage.start and outage.start not in self._warned:
                    self._warned.add(outage.start)
                    log.info("Power goes off at %s: warning the owner", f"{outage.start:%H:%M}")
                    asyncio.create_task(self.on_warning(outage))
            await asyncio.sleep(self.TICK)
