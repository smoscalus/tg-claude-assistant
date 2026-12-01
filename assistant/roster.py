"""Who is working where: projects, background workers and direct voice lines.

A "voice line" is a worker the owner is talking to by phone. It occupies its
project like a background worker does, so the two never run side by side in one
project, and it counts towards ORCH_MAX_WORKERS.
"""

from __future__ import annotations

import os

import psutil

from . import store

ACTIVE = ("starting", "running", "stopping")


def alive(pid: int | None) -> bool:
    return bool(pid) and psutil.pid_exists(pid)


def projects() -> list[dict]:
    return store.load(store.PROJECTS)


def find_project(name: str) -> dict | None:
    return next((p for p in projects() if p["name"].lower() == name.lower()), None)


def workers() -> list[dict]:
    """All workers; ones whose runner died are marked failed."""
    items = store.load(store.WORKERS)
    for w in items:
        if w["status"] in ACTIVE and w.get("runner_pid") and not alive(w["runner_pid"]):
            w["status"] = "failed"
            store.update(store.WORKERS, w["id"], status="failed", result="The worker process died.")
    return items


def voice_lines() -> list[dict]:
    """Live direct conversations; ones left over by a dead assistant are dropped."""
    lines = []
    for line in store.load(store.VOICE_LINES):
        if alive(line.get("pid")):
            lines.append(line)
        else:
            store.remove(store.VOICE_LINES, line["id"])
    return lines


def voice_line(project: str) -> dict | None:
    return next((x for x in voice_lines() if x["project"] == project), None)


def busy_worker(project: str) -> dict | None:
    return next((w for w in workers() if w["project"] == project and w["status"] in ACTIVE), None)


def slots_used() -> int:
    return sum(w["status"] in ACTIVE for w in workers()) + len(voice_lines())


def claim_line(project: str, max_workers: int) -> tuple[str | None, str, dict | None]:
    """Reserve a project for a direct conversation.

    Returns (line id, "", None), or (None, reason, busy worker) where reason is
    "busy" (a task is running there), "talking" (an earlier voice request is
    still running there) or "limit" (all worker slots are taken).
    """
    worker = busy_worker(project)
    if worker:
        return None, "busy", worker
    if voice_line(project):
        return None, "talking", None
    if slots_used() >= max_workers:
        return None, "limit", None
    return store.add(store.VOICE_LINES, {"project": project, "pid": os.getpid()})["id"], "", None


def release_line(line_id: str) -> None:
    store.remove(store.VOICE_LINES, line_id)


def latest_conversation(project: str) -> dict | None:
    """The most recently active worker in a project that has a saved conversation."""
    saved = [w for w in workers() if w["project"] == project and w.get("session_id")]
    return max(saved, key=lambda w: max(w.get(k) or "" for k in ("voice_used", "finished", "turn_started", "created")),
               default=None)
