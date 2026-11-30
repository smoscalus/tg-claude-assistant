#!/usr/bin/env python3
"""Start the assistant automatically when you log in (Windows).

    python scripts/autostart.py install    # add to autostart and start it now
    python scripts/autostart.py uninstall  # remove from autostart and stop it
    python scripts/autostart.py status

It puts a tiny launcher into your Startup folder (no admin rights needed).
The launcher runs scripts/run_forever.cmd hidden, which restarts the
assistant if it exits. Output goes to logs/service.log.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "scripts" / "run_forever.cmd"
NAME = "tg-claude-assistant.vbs"


def startup_dir() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def launcher() -> Path:
    return startup_dir() / NAME


def _powershell(command: str) -> str:
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True,
    )
    return out.stdout.strip()


def running_pids() -> list[int]:
    """The hidden runner loop and the assistant processes it started."""
    root = str(ROOT).replace("'", "''")
    out = _powershell(
        "Get-CimInstance Win32_Process | Where-Object { "
        f"($_.Name -eq 'cmd.exe' -and $_.CommandLine -like '*{RUNNER.name}*') -or "
        f"($_.Name -eq 'python.exe' -and $_.CommandLine -like '*-m assistant*' -and $_.ExecutablePath -like '{root}*') "
        "} | ForEach-Object { $_.ProcessId }"
    )
    return [int(x) for x in out.split() if x.isdigit()]


def start() -> None:
    subprocess.run(["wscript.exe", str(launcher())], check=True)


def stop() -> None:
    pids = running_pids()
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    print(f"Stopped {len(pids)} process(es)." if pids else "Nothing was running.")


def install() -> None:
    path = launcher()
    # 0 = hidden window, False = don't wait.
    path.write_text(f'CreateObject("WScript.Shell").Run """{RUNNER}""", 0, False\r\n', encoding="utf-8")
    print(f"Added to autostart: {path}")
    if running_pids():
        print("The assistant is already running; the autostart copy will take over when it stops.")
    start()
    print("Started in the background. Logs: logs/service.log and logs/assistant.log")


def uninstall() -> None:
    path = launcher()
    if path.exists():
        path.unlink()
        print(f"Removed from autostart: {path}")
    else:
        print("It was not in autostart.")
    stop()


def restart() -> None:
    """Load new code: the assistant exits when idle and the runner starts it again."""
    sys.path.insert(0, str(ROOT))
    from assistant import ipc
    from assistant.config import load_config

    cfg = load_config(require_telegram=False)
    response = ipc.send(cfg.ipc_host, cfg.ipc_port, cfg.ipc_token, "restart")
    if not response:
        print("The assistant is not running; starting it.")
        start()
    elif response.get("in_call"):
        print("Will restart as soon as the current call ends.")
    else:
        print("Restarting (back in about 20 seconds).")


def status() -> None:
    print(f"Autostart: {'on' if launcher().exists() else 'off'} ({launcher()})")
    pids = running_pids()
    print(f"Running processes: {', '.join(map(str, pids)) if pids else 'none'}")


def main() -> None:
    if os.name != "nt":
        sys.exit(
            "This helper is for Windows. On Linux, use a systemd user service that runs\n"
            f"  {ROOT}/.venv/bin/python -m assistant  (WorkingDirectory={ROOT}, Restart=always);\n"
            "on macOS, a launchd agent with KeepAlive."
        )
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    actions = {"install": install, "uninstall": uninstall, "status": status, "stop": stop, "restart": restart}
    if action not in actions:
        sys.exit(f"Usage: python {Path(__file__).name} [{'|'.join(actions)}]")
    actions[action]()


if __name__ == "__main__":
    main()
