"""Claude subscription limits: the 5-hour window and the weekly limit (what /usage shows).

USAGE_SOURCE=cli (the default for new installations) only parses the output of the local
`claude -p /usage` command. The rest of this description is about USAGE_SOURCE=api, which
older installations keep: Anthropic's terms don't allow third-party tools to use the token.

Reads the OAuth token Claude Code keeps locally and asks the same endpoint `/usage` uses.
The token is never printed or logged. Access tokens are short-lived; Claude Code renews them
whenever it runs, so when ours is stale we run the local `claude -p /usage` command once
(no model call) to let Claude Code renew it, then retry. When the endpoint rate-limits us, the
numbers are read from the output of `claude -p /usage` instead.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .config import child_env
from .store import DATA_DIR

log = logging.getLogger(__name__)

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
WINDOWS = ("five_hour", "seven_day")


class UsageError(RuntimeError):
    pass


@dataclass
class Window:
    kind: str                   # five_hour | seven_day
    used: float                 # percent, 0-100
    resets_at: datetime | None  # local time; None = no active window

    @property
    def left(self) -> float:
        return max(0.0, 100.0 - self.used)

    @property
    def key(self) -> str:
        """Identifies one window of a limit (stable across polls)."""
        reset = self.resets_at.strftime("%Y-%m-%dT%H:%M") if self.resets_at else "none"
        return f"{self.kind}@{reset}"


# ------------------------------------------------------------------ token
def _credentials_file() -> Path:
    base = os.getenv("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / ".credentials.json"


def _read_oauth() -> dict:
    path = _credentials_file()
    raw = None
    if path.exists():
        raw = path.read_text(encoding="utf-8")
    elif sys.platform == "darwin":  # macOS keeps it in the keychain
        try:
            raw = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            raw = None
    if not raw:
        raise UsageError("Claude Code credentials not found; log in to Claude Code first.")
    try:
        oauth = json.loads(raw).get("claudeAiOauth") or {}
    except json.JSONDecodeError as e:
        raise UsageError("Claude Code credentials are unreadable.") from e
    if not oauth.get("accessToken"):
        raise UsageError("Claude Code is not logged in with a Claude subscription.")
    return oauth


def _run_cli(claude_bin: str) -> str:
    """`claude -p /usage`: a local command (no model call). It also renews Claude Code's token."""
    env = child_env(MSYS_NO_PATHCONV="1")
    try:
        return subprocess.run([claude_bin, "-p", "/usage"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=90, env=env, cwd=str(Path.home()),
                              stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Could not run claude /usage: %s", e)
        return ""


_CLI_LINES = {"five_hour": re.compile(r"Current session:\s*([\d.]+)% used(.*)"),
              "seven_day": re.compile(r"Current week \(all models\):\s*([\d.]+)% used(.*)")}
_CLI_RESET = re.compile(r"resets\s+(?:([A-Z][a-z]{2})\w*\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def parse_cli(text: str, now: datetime | None = None) -> dict | None:
    """Turn `claude -p /usage` output into the API's shape (fallback when the API rate-limits us)."""
    now = now or datetime.now()
    out: dict = {}
    for kind, rx in _CLI_LINES.items():
        m = next((m for m in map(rx.search, text.splitlines()) if m), None)
        if not m:
            continue
        reset = None
        r = _CLI_RESET.search(m.group(2))
        if r:
            mon, day, hour, minute, ampm = r.groups()
            hour = int(hour) % 12 + (12 if ampm.lower() == "pm" else 0)
            if mon:
                when = datetime(now.year, _MONTHS.index(mon.lower()) + 1, int(day), hour, int(minute or 0))
                if when < now - timedelta(days=1):  # e.g. "Jan 2" seen on Dec 30
                    when = when.replace(year=now.year + 1)
            else:
                when = now.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
                if when < now:
                    when += timedelta(days=1)
            reset = when.astimezone().isoformat()  # the CLI prints the computer's local time
        out[kind] = {"utilization": float(m.group(1)), "resets_at": reset}
    return out or None


def _request(token: str) -> dict:
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "anthropic-beta": "oauth-2025-04-20",
        "Content-Type": "application/json",
        "User-Agent": "tg-claude-assistant",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def _api(claude_bin: str) -> dict:
    oauth = _read_oauth()
    if (oauth.get("expiresAt") or 0) / 1000 < time.time() + 60:
        _run_cli(claude_bin)
        oauth = _read_oauth()
    try:
        return _request(oauth["accessToken"])
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
    _run_cli(claude_bin)
    return _request(_read_oauth()["accessToken"])


# The endpoint allows only a few requests per several minutes (HTTP 429 + Retry-After), and the
# script and the watchdog share it, so recent answers are cached in data/.
CACHE = DATA_DIR / "usage_cache.json"
CACHE_FRESH_SECONDS = 60
CACHE_STALE_OK_SECONDS = 3600


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_cache(cache: dict) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    tmp = CACHE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cache), encoding="utf-8")
    os.replace(tmp, CACHE)


def fetch_raw(claude_bin: str = "claude", source: str = "cli") -> dict:
    """The limits in the API's shape. `source="api"` also reads Claude Code's OAuth
    token and asks the usage endpoint; "cli" only runs `claude -p /usage`."""
    cache = _load_cache()
    now = time.time()
    if cache.get("data") and now - cache.get("fetched", 0) < CACHE_FRESH_SECONDS:
        return cache["data"]
    error = "rate limited" if source == "api" else "no numbers in the output of claude -p /usage"
    if source == "api" and now >= cache.get("backoff_until", 0):
        try:
            data = _api(claude_bin)
            _save_cache({"fetched": now, "data": data})
            return data
        except urllib.error.HTTPError as e:
            error = f"HTTP {e.code}"
            if e.code == 429:
                retry = e.headers.get("Retry-After", "")
                cache["backoff_until"] = now + (int(retry) if retry.isdigit() else 300)
                _save_cache(cache)
        except urllib.error.URLError as e:
            error = str(e.reason)
        except (OSError, ValueError) as e:
            error = str(e)
    data = parse_cli(_run_cli(claude_bin))  # same numbers, read from Claude Code itself
    if data:
        _save_cache({**cache, "fetched": now, "data": data})
        return data
    if cache.get("data") and now - cache.get("fetched", 0) < CACHE_STALE_OK_SECONDS:
        return cache["data"]
    raise UsageError(f"usage request failed: {error}")


def fetch(claude_bin: str = "claude", source: str = "cli") -> dict[str, Window]:
    data = fetch_raw(claude_bin, source)
    out = {}
    for kind in WINDOWS:
        w = data.get(kind)
        if not isinstance(w, dict) or w.get("utilization") is None:
            out[kind] = Window(kind, 0.0, None)
            continue
        reset = w.get("resets_at")
        out[kind] = Window(kind, float(w["utilization"]),
                           datetime.fromisoformat(reset).astimezone().replace(tzinfo=None) if reset else None)
    return out


# ------------------------------------------------------------- speech text
def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


RU_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
             "сентября", "октября", "ноября", "декабря")
RU_WEEKDAYS = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу",
               "в воскресенье")


def _pct(x: float, lang: str) -> str:
    n = round(x)
    if lang == "ru":
        return f"{n} {_plural_ru(n, 'процент', 'процента', 'процентов')}"
    return f"{n} percent"


def _duration(delta: timedelta, lang: str) -> str:
    mins = max(0, round(delta.total_seconds() / 60))
    d, rest = divmod(mins, 1440)
    h, m = divmod(rest, 60)
    if d:  # days + hours is precise enough
        m = 0
    parts = []
    if lang == "ru":
        if d:
            parts.append(f"{d} {_plural_ru(d, 'день', 'дня', 'дней')}")
        if h:
            parts.append(f"{h} {_plural_ru(h, 'час', 'часа', 'часов')}")
        if m or not parts:
            parts.append(f"{m} {_plural_ru(m, 'минуту', 'минуты', 'минут')}")
    else:
        if d:
            parts.append(f"{d} day{'s' * (d != 1)}")
        if h:
            parts.append(f"{h} hour{'s' * (h != 1)}")
        if m or not parts:
            parts.append(f"{m} minute{'s' * (m != 1)}")
    return " ".join(parts)


def _when(reset: datetime, now: datetime, lang: str) -> str:
    days = (reset.date() - now.date()).days
    t = f"{reset:%H:%M}"
    if lang == "ru":
        day = {0: "сегодня", 1: "завтра"}.get(days) or f"{RU_WEEKDAYS[reset.weekday()]}, {reset.day} {RU_MONTHS[reset.month - 1]},"
        return f"{day} в {t}, через {_duration(reset - now, lang)}"
    day = {0: "today", 1: "tomorrow"}.get(days) or f"on {reset:%A, %B} {reset.day},"
    return f"{day} at {t}, in {_duration(reset - now, lang)}"


NAMES = {
    "ru": {"five_hour": "Пятичасовой лимит", "seven_day": "Недельный лимит"},
    "en": {"five_hour": "The five-hour limit", "seven_day": "The weekly limit"},
}


def describe(w: Window, lang: str = "en", now: datetime | None = None) -> str:
    """One window as a sentence that reads well aloud."""
    lang = "ru" if lang.startswith("ru") else "en"
    now = now or datetime.now()
    name = NAMES[lang][w.kind]
    if lang == "ru":
        text = f"{name}: использовано {_pct(w.used, lang)}, осталось {_pct(w.left, lang)}."
        if w.resets_at:
            text += f" Сброс {_when(w.resets_at, now, lang)}."
        elif w.kind == "five_hour":
            text += " Окно сейчас не идёт: оно начнётся со следующего запроса к Claude."
        return text
    text = f"{name}: {_pct(w.used, lang)} used, {_pct(w.left, lang)} left."
    if w.resets_at:
        text += f" It resets {_when(w.resets_at, now, lang)}."
    elif w.kind == "five_hour":
        text += " No window is running now; it starts with the next Claude request."
    return text


def warning(w: Window, lang: str = "en", now: datetime | None = None) -> str:
    """What the assistant says when a limit is nearly used up."""
    lang = "ru" if lang.startswith("ru") else "en"
    now = now or datetime.now()
    if lang == "ru":
        state = "закончился" if w.left < 0.5 else "почти закончился"
        text = (f"Внимание! {NAMES[lang][w.kind]} Claude {state}: использовано "
                f"{_pct(w.used, lang)}, осталось {_pct(w.left, lang)}.")
        if w.resets_at:
            text += f" Сброс {_when(w.resets_at, now, lang)}."
        return text
    state = "used up" if w.left < 0.5 else "almost used up"
    text = f"Heads up! {NAMES[lang][w.kind]} of your Claude plan is {state}: {_pct(w.used, lang)} used, {_pct(w.left, lang)} left."
    if w.resets_at:
        text += f" It resets {_when(w.resets_at, now, lang)}."
    return text


def paused_text(projects: list[str], lang: str = "en") -> str:
    """What was paused, and what the owner can still do."""
    names = ", ".join(projects)
    if lang.startswith("ru"):
        done = (f"Я поставил на паузу работу в проектах: {names}. Сам возобновлять не буду, "
                "по вашей просьбе работа продолжится с того же места." if projects else
                "Запущенных работников не было, останавливать некого.")
        return done + " Пока лимит ещё есть, можно, например, попросить меня выключить компьютер."
    done = (f"I paused the work in these projects: {names}. I won't resume it myself; "
            "it continues where it stopped when you ask." if projects else
            "No workers were running, so there was nothing to pause.")
    return done + " While some limit is left, you can ask for something else, such as shutting down the computer."
