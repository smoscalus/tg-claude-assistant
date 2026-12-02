#!/usr/bin/env python3
"""Orchestrator tools: run Claude Code workers in your projects.

Projects (short names you can say out loud):
    python scripts/agents.py projects
    python scripts/agents.py project-add bot "D:/code/my-bot" "Telegram bot for the shop"
    python scripts/agents.py project-remove bot

Workers (each runs in the background with its own context):
    python scripts/agents.py start bot "fix the login bug and run the tests"
    python scripts/agents.py start bot --continue "..."   # continue the project's latest conversation
    python scripts/agents.py status [ID]
    python scripts/agents.py tell ID "also update the README"   # follow-up in the same conversation
    python scripts/agents.py log ID [--lines 30]
    python scripts/agents.py stop ID

When a worker finishes, the assistant phones you with a short summary.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


from assistant import roster, store  # noqa: E402
from assistant.config import INTERNAL_ENV_FLAG, exposes_assistant, load_config  # noqa: E402
from assistant.roster import ACTIVE, projects, workers  # noqa: E402


# ------------------------------------------------------------------ projects
def find_project(name: str) -> dict:
    project = roster.find_project(name)
    if project:
        return project
    known = ", ".join(p["name"] for p in projects()) or "none yet"
    sys.exit(f"Unknown project {name!r}. Known: {known}. Add it with project-add.")


def check_may_change_projects() -> None:
    """In restricted mode the list of projects is the list of folders Claude may edit,
    so only the user changes it: from a terminal, not through the assistant's Claude."""
    if load_config(require_telegram=False).permissions != "full" and os.environ.get(INTERNAL_ENV_FLAG):
        sys.exit("Restricted mode: only the user can change the project list, by running this command in a terminal.")


# ------------------------------------------------------------------- workers
def get_worker(worker_id: str) -> dict:
    for w in workers():
        if w["id"] == worker_id:
            return w
    sys.exit(f"No worker {worker_id}. See: status")


def check_voice_line(project: str) -> None:
    if roster.voice_line(project):
        sys.exit(f"The user is talking to the worker of {project} by phone right now, so don't run a "
                 "second one there. Try again after that conversation.")


def spawn(worker_id: str) -> None:
    venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python = str(venv if venv.exists() else sys.executable)
    kwargs: dict = {"cwd": str(ROOT), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        # Hidden console (children inherit it: no flashing windows), own process
        # group, and out of the caller's job so it outlives this command.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            p = subprocess.Popen([python, "-m", "assistant.worker", worker_id],
                                 creationflags=flags | 0x01000000, **kwargs)  # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            p = subprocess.Popen([python, "-m", "assistant.worker", worker_id], creationflags=flags, **kwargs)
    else:
        p = subprocess.Popen([python, "-m", "assistant.worker", worker_id], start_new_session=True, **kwargs)
    store.update(store.WORKERS, worker_id, runner_pid=p.pid)


def _age(iso: str | None) -> str:
    if not iso:
        return ""
    minutes = int((datetime.now() - datetime.fromisoformat(iso)).total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} h"


def _last_log_line(worker_id: str) -> str:
    log = store.WORKER_LOGS / f"{worker_id}.log"
    if not log.exists():
        return ""
    lines = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


# ------------------------------------------------------------------ commands
def cmd_projects(_) -> None:
    items = projects()
    if not items:
        print("No projects yet. Add one: project-add NAME FOLDER \"description\"")
    for p in items:
        print(f"{p['name']:15} {p['path']}  {p.get('description', '')}")


def cmd_project_add(a) -> None:
    check_may_change_projects()
    path = Path(a.path).expanduser().resolve()
    if not path.is_dir():
        sys.exit(f"Not a folder: {path}")
    if load_config(require_telegram=False).permissions != "full" and exposes_assistant(path):
        sys.exit("Restricted mode: a folder that holds the assistant itself can't be a project.")
    for p in projects():
        if p["name"].lower() == a.name.lower():
            store.remove(store.PROJECTS, p["id"])
    store.add(store.PROJECTS, {"name": a.name, "path": str(path), "description": a.description})
    print(f"Project {a.name}: {path}")


def cmd_project_remove(a) -> None:
    check_may_change_projects()
    store.remove(store.PROJECTS, find_project(a.name)["id"])
    print(f"Removed project {a.name} (the folder itself is untouched).")


def cmd_start(a) -> None:
    cfg = load_config(require_telegram=False)
    project = find_project(a.project)
    active = [w for w in workers() if w["status"] in ACTIVE]
    if any(w["project"] == project["name"] for w in active):
        busy = next(w for w in active if w["project"] == project["name"])
        sys.exit(f"Worker {busy['id']} is already working in {project['name']}. "
                 f"Use `tell {busy['id']} ...` or `stop {busy['id']}` first.")
    check_voice_line(project["name"])
    if roster.slots_used() >= cfg.orch_max_workers:
        sys.exit(f"Already {roster.slots_used()} workers busy, counting a phone conversation with one "
                 f"(limit {cfg.orch_max_workers}). Wait or stop one.")
    w = store.add(store.WORKERS, {
        "project": project["name"], "path": project["path"], "task": a.task, "status": "starting",
        "continue": a.cont, "model": a.model or cfg.orch_worker_model or None,
        "created": datetime.now().isoformat(timespec="seconds"), "pending": [],
    })
    spawn(w["id"])
    print(f"Worker {w['id']} started in {project['name']}.")


def cmd_status(a) -> None:
    items = workers()
    if a.id:
        items = [w for w in items if w["id"] == a.id]
    elif not a.all:
        # Running ones plus anything finished in the last 12 hours.
        items = [w for w in items if w["status"] in ACTIVE or (
            w.get("finished") and (datetime.now() - datetime.fromisoformat(w["finished"])).total_seconds() < 12 * 3600)]
    if not items:
        print("No workers.")
    for w in items:
        line = f"{w['id']}  {w['project']:12} {w['status']:8}"
        if w["status"] in ACTIVE:
            line += f" for {_age(w.get('turn_started') or w['created'])}"
            line += f"\n    task: {w['task'][:150]}\n    now: {_last_log_line(w['id'])}"
        else:
            line += f" {_age(w.get('finished'))} ago\n    task: {w['task'][:150]}"
            if w.get("result"):
                line += f"\n    result: {w['result'][:600]}"
        print(line)


def cmd_tell(a) -> None:
    w = get_worker(a.id)
    if w["status"] not in ACTIVE:
        check_voice_line(w["project"])
    store.update(store.WORKERS, w["id"], pending=[*(w.get("pending") or []), a.message])
    if w["status"] in ACTIVE:
        print(f"Queued for worker {w['id']}: it gets this as soon as its current step finishes.")
        return
    if not w.get("session_id"):
        sys.exit("This worker has no saved conversation; start a new one instead.")
    active = [x for x in workers() if x["status"] in ACTIVE]
    if any(x["project"] == w["project"] for x in active):
        sys.exit(f"Another worker is busy in {w['project']}.")
    store.update(store.WORKERS, w["id"], status="starting")
    spawn(w["id"])
    print(f"Worker {w['id']} continues in {w['project']} with the new instruction.")


def cmd_stop(a) -> None:
    w = get_worker(a.id)
    if w["status"] not in ACTIVE:
        print(f"Worker {w['id']} is not running ({w['status']}).")
        return
    roster.stop_worker(w["id"])
    print(f"Stopping worker {w['id']}.")


def cmd_log(a) -> None:
    log = store.WORKER_LOGS / f"{a.id}.log"
    if not log.exists():
        sys.exit("No log yet.")
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(lines[-a.lines:]))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("projects").set_defaults(fn=cmd_projects)
    p = sub.add_parser("project-add")
    p.add_argument("name")
    p.add_argument("path")
    p.add_argument("description", nargs="?", default="")
    p.set_defaults(fn=cmd_project_add)
    p = sub.add_parser("project-remove")
    p.add_argument("name")
    p.set_defaults(fn=cmd_project_remove)
    p = sub.add_parser("start")
    p.add_argument("project")
    p.add_argument("task")
    p.add_argument("--continue", dest="cont", action="store_true",
                   help="continue the project's most recent conversation")
    p.add_argument("--model")
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser("status")
    p.add_argument("id", nargs="?")
    p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("tell")
    p.add_argument("id")
    p.add_argument("message")
    p.set_defaults(fn=cmd_tell)
    p = sub.add_parser("stop")
    p.add_argument("id")
    p.set_defaults(fn=cmd_stop)
    p = sub.add_parser("log")
    p.add_argument("id")
    p.add_argument("--lines", type=int, default=30)
    p.set_defaults(fn=cmd_log)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
