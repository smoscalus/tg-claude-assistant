"""Who is working where: projects, background workers and direct voice lines.

A "voice line" is a worker the owner is talking to by phone. It occupies its
project like a background worker does, so the two never run side by side in one
project, and it counts towards ORCH_MAX_WORKERS.
"""

from __future__ import annotations

import logging
import os

import psutil

from . import store

ACTIVE = ("starting", "running", "stopping")

log = logging.getLogger(__name__)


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


def stop_worker(worker_id: str) -> None:
    """Stop a background worker. Its saved conversation stays, so `agents.py tell` can resume it."""
    store.update(store.WORKERS, worker_id, status="stopping")
    # Read after marking it: the runner checks the mark after storing a new claude_pid,
    # so one of the two always sees the other.
    pid = next((w.get("claude_pid") for w in store.load(store.WORKERS) if w["id"] == worker_id), None)
    if alive(pid):
        kill_tree(pid)


def kill_tree(pid: int) -> None:
    try:
        proc = psutil.Process(pid)
        tree = [*proc.children(recursive=True), proc]
    except psutil.NoSuchProcess:
        return
    for p in tree:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def pause_workers() -> list[dict]:
    """Stop every running background worker; returns the ones that were stopped."""
    paused = []
    for w in workers():
        if w["status"] not in ("starting", "running"):
            continue
        try:
            stop_worker(w["id"])
        except Exception:  # noqa: BLE001 - one failure must not leave the others running
            log.exception("Could not stop worker %s", w["id"])
            continue
        paused.append(w)
    return paused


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
