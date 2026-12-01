"""Tiny JSON stores shared by the CLI tools (scripts/) and the running assistant.

Reminders, watches, the outbox etc. live in `data/*.json` (git-ignored). A lock file keeps
a CLI write and the assistant's update from overwriting each other.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
REMINDERS = DATA_DIR / "reminders.json"
WATCHES = DATA_DIR / "watches.json"
PROJECTS = DATA_DIR / "projects.json"   # orchestrator: name -> folder
WORKERS = DATA_DIR / "workers.json"     # orchestrator: background Claude workers
WORKER_LOGS = DATA_DIR / "workers"
OUTBOX = DATA_DIR / "outbox.json"      # messages/files for the owner (scripts/notify.py)
OUTBOX_FILES = DATA_DIR / "outbox"     # copies of queued files
USAGE_ALERTS = DATA_DIR / "usage_alerts.json"  # limit windows the owner was already warned about
VOICE_LINES = DATA_DIR / "voice_lines.json"  # workers the owner is talking to (assistant/roster.py)
IDEAS = DATA_DIR / "ideas.json"        # ideas the friend formulated for Jarvis, until he hears them
CONTEXT = DATA_DIR / "context.json"    # a "clear the context" being applied (assistant/context.py)


@contextmanager
def _locked(path: Path, timeout: float = 10.0) -> Iterator[None]:
    lock = path.with_suffix(path.suffix + ".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            # A crashed writer can leave a stale lock behind.
            if time.time() - lock.stat().st_mtime > timeout:
                lock.unlink(missing_ok=True)
            elif time.monotonic() > deadline:
                raise TimeoutError(f"{lock} is locked")
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _read(path: Path) -> list[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _write(path: Path, items: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load(path: Path) -> list[dict]:
    DATA_DIR.mkdir(exist_ok=True)
    with _locked(path):
        return _read(path)


def replace(path: Path, items: list[dict]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with _locked(path):
        _write(path, items)


def add(path: Path, item: dict) -> dict:
    DATA_DIR.mkdir(exist_ok=True)
    item = {"id": uuid.uuid4().hex[:6], **item}
    with _locked(path):
        _write(path, [*_read(path), item])
    return item


def remove(path: Path, item_id: str) -> bool:
    DATA_DIR.mkdir(exist_ok=True)
    with _locked(path):
        items = _read(path)
        rest = [i for i in items if i.get("id") != item_id]
        _write(path, rest)
    return len(rest) != len(items)


def update(path: Path, item_id: str, **changes) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with _locked(path):
        items = _read(path)
        for i in items:
            if i.get("id") == item_id:
                i.update(changes)
        _write(path, items)
