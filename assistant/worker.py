"""A background Claude Code worker in one project (started by scripts/agents.py).

    python -m assistant.worker WORKER_ID

Runs `claude -p` in the project's folder, logs what it does to
data/workers/<id>.log, keeps its session so follow-up instructions continue
the same conversation, and when it is done asks the running assistant to
tell the owner (a call, or speech in the current call).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import ipc, roster, store
from .config import (WORKER_SCRIPTS, child_env, exposes_assistant, load_config, notify_prompt, permission_args,
                     restricted_note)
from .personas import introduced

WORKER_PROMPT = (
    "You are a worker agent started by the user's voice assistant (the orchestrator, Jarvis). "
    "You have no name: you are the worker of this project. "
    "Work autonomously on the task in this project; only stop to ask if you are truly blocked. "
    "Finish with a short plain-language summary: what you did, what is left, and anything "
    "the user has to decide.\n"
    "The user will hear that summary by phone in your voice, after the phone system says which "
    "project's worker is speaking: write it in the first person and don't introduce yourself. "
    "To send something better read than heard (a test report, a log, a list), message them in "
    "Telegram:\n"
) + notify_prompt()


def _get(worker_id: str) -> dict:
    for w in store.load(store.WORKERS):
        if w["id"] == worker_id:
            return w
    raise SystemExit(f"No worker {worker_id}")


def _log(f, text: str) -> None:
    f.write(f"[{datetime.now():%H:%M:%S}] {text}\n")
    f.flush()


def _describe_tool(block: dict) -> str:
    args = block.get("input") or {}
    detail = args.get("command") or args.get("file_path") or args.get("pattern") or args.get("description") or ""
    return f"{block.get('name')}: {str(detail)[:150]}"


def run_turn(cfg, w: dict, prompt: str, logf) -> tuple[str, bool]:
    restricted = cfg.permissions != "full"
    if restricted and exposes_assistant(Path(w["path"])):
        return "Restricted mode: workers may not run in a folder that holds the assistant itself.", False
    args = [cfg.claude_bin, "-p", "--output-format", "stream-json", "--verbose",
            *permission_args(cfg, scripts=WORKER_SCRIPTS),
            "--append-system-prompt", WORKER_PROMPT + (restricted_note() if restricted else "")]
    if w.get("model"):
        args += ["--model", w["model"]]
    if w.get("session_id"):
        args += ["--resume", w["session_id"]]
    elif w.get("continue"):
        args.append("--continue")
    # child_env also marks the process, so the Stop hook stays quiet; we report ourselves.
    proc = subprocess.Popen(args, cwd=w["path"], env=child_env(), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=logf)
    store.update(store.WORKERS, w["id"], claude_pid=proc.pid)
    if _get(w["id"]).get("status") == "stopping":  # stopped while claude was starting
        roster.kill_tree(proc.pid)
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.close()
    except OSError:
        pass  # it was killed; the output below just ends

    result, ok = "", False
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
            w["session_id"] = ev["session_id"]
            store.update(store.WORKERS, w["id"], session_id=ev["session_id"])
        elif kind == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    _log(logf, "says: " + block["text"].strip().replace("\n", " ")[:400])
                elif block.get("type") == "tool_use":
                    _log(logf, "tool " + _describe_tool(block))
        elif kind == "result":
            result = ev.get("result") or ""
            ok = not ev.get("is_error")
    proc.wait()
    return result, ok


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    worker_id = sys.argv[1]
    cfg = load_config(require_telegram=False)
    store.WORKER_LOGS.mkdir(parents=True, exist_ok=True)
    w = _get(worker_id)

    with open(store.WORKER_LOGS / f"{worker_id}.log", "a", encoding="utf-8") as logf:
        while True:
            w = _get(worker_id)
            if w.get("status") == "stopping":  # stopped before this turn began
                store.update(store.WORKERS, worker_id, status="stopped",
                             finished=datetime.now().isoformat(timespec="seconds"))
                return
            pending = w.get("pending") or []
            prompt = "\n\n".join(pending) if pending else w["task"]
            store.update(store.WORKERS, worker_id, status="running", pending=[],
                         runner_pid=os.getpid(), claude_pid=None, turn_started=datetime.now().isoformat(timespec="seconds"))
            _log(logf, f"=== task: {prompt}")
            try:
                result, ok = run_turn(cfg, w, prompt, logf)
            except Exception as e:  # noqa: BLE001
                result, ok = f"The worker crashed: {e}", False
            _log(logf, f"=== {'done' if ok else 'failed'}: {result[:1000]}")

            w = _get(worker_id)
            if w.get("status") == "stopping":
                store.update(store.WORKERS, worker_id, status="stopped",
                             finished=datetime.now().isoformat(timespec="seconds"))
                return
            if w.get("pending"):  # follow-up instructions arrived while it was busy
                continue
            store.update(store.WORKERS, worker_id, status="done" if ok else "failed", result=result[:4000],
                         finished=datetime.now().isoformat(timespec="seconds"))
            break

    text = cfg.worker_done_text.format(project=w["project"], result=result or "no summary")
    if not ok:
        text = cfg.worker_failed_text.format(project=w["project"], result=result or "no details")
    report(cfg, w, text)


def report(cfg, w: dict, text: str, attempts: int = 12, pause: float = 5.0) -> None:
    """Ask the assistant to phone this report in the workers' voice.

    It may be restarting (a task can ask for that), so try for a while, then
    leave a Telegram message in the outbox for when it is back.
    """
    for attempt in range(attempts):
        if ipc.send(cfg.ipc_host, cfg.ipc_port, cfg.ipc_token, "announce", text=text,
                    project=w["project"], worker_id=w["id"]):
            return
        if attempt < attempts - 1:
            time.sleep(pause)
    store.add(store.OUTBOX, {"kind": "text", "text": f"📞 {introduced(cfg, w['project'], text)}"})


if __name__ == "__main__":
    main()
