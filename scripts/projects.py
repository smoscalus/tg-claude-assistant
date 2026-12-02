#!/usr/bin/env python3
"""Choose which projects Claude calls you about when it finishes a task.

    python scripts/projects.py list
    python scripts/projects.py add [folder]      # default: current folder
    python scripts/projects.py remove [folder]
    python scripts/projects.py all               # call about every project
    python scripts/projects.py hook-install      # (done automatically by `add`)
    python scripts/projects.py hook-uninstall

The Stop hook is installed once, globally (~/.claude/settings.json), and
stays silent for projects that are not in ANNOUNCE_PROJECTS (.env).
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from assistant.config import ENV_PATH, parse_projects  # noqa: E402

HOOK_SCRIPT = ROOT / "hooks" / "stop_call.py"
GLOBAL_SETTINGS = Path.home() / ".claude" / "settings.json"
LOCAL_SETTINGS = ROOT / ".claude" / "settings.local.json"
KEY = "ANNOUNCE_PROJECTS"


# ------------------------------------------------------------------ .env
def get_projects() -> list[Path]:
    if not ENV_PATH.exists():
        sys.exit(f"{ENV_PATH} does not exist yet. Run `python setup.py` first.")
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        m = re.match(rf"^\s*{KEY}\s*=(.*)$", line)
        if m:
            return parse_projects(m.group(1))
    return []


def set_projects(projects: list[Path]) -> None:
    value = ";".join(str(p) for p in projects)
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if re.match(rf"^\s*{KEY}\s*=", line):
            lines[i] = f"{KEY}={value}"
            break
    else:
        lines.append(f"{KEY}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ hooks
def hook_command() -> str:
    venv_python = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    python = venv_python if venv_python.exists() else Path(sys.executable)
    return f'"{python.as_posix()}" "{HOOK_SCRIPT.as_posix()}"'


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _without_our_hook(settings: dict) -> dict:
    groups = settings.get("hooks", {}).get("Stop", [])
    for group in groups:
        group["hooks"] = [h for h in group.get("hooks", []) if "stop_call.py" not in h.get("command", "")]
    groups[:] = [g for g in groups if g.get("hooks")]
    if "hooks" in settings and not groups:
        settings["hooks"].pop("Stop", None)
        if not settings["hooks"]:
            settings.pop("hooks")
    return settings


def global_hook_installed() -> bool:
    return "stop_call.py" in json.dumps(_load(GLOBAL_SETTINGS))


def hook_install() -> None:
    settings = _load(GLOBAL_SETTINGS)
    if GLOBAL_SETTINGS.exists():
        backup = GLOBAL_SETTINGS.with_name("settings.json.bak-tg-claude-assistant")
        if not backup.exists():
            shutil.copy2(GLOBAL_SETTINGS, backup)
    settings = _without_our_hook(settings)
    settings.setdefault("hooks", {}).setdefault("Stop", []).append(
        {"hooks": [{"type": "command", "command": hook_command(), "timeout": 30}]}
    )
    GLOBAL_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    GLOBAL_SETTINGS.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    print(f"Stop hook installed globally in {GLOBAL_SETTINGS}")
    # The project-level copy would now fire twice in this project.
    if LOCAL_SETTINGS.exists() and "stop_call.py" in LOCAL_SETTINGS.read_text(encoding="utf-8"):
        LOCAL_SETTINGS.write_text(json.dumps(_without_our_hook(_load(LOCAL_SETTINGS)), indent=2) + "\n",
                                  encoding="utf-8")
        print(f"Removed the project-only copy from {LOCAL_SETTINGS.relative_to(ROOT)}")


def hook_uninstall() -> None:
    if not global_hook_installed():
        print("The global hook is not installed.")
        return
    GLOBAL_SETTINGS.write_text(json.dumps(_without_our_hook(_load(GLOBAL_SETTINGS)), indent=2) + "\n",
                               encoding="utf-8")
    print(f"Stop hook removed from {GLOBAL_SETTINGS}. Re-run setup.py to install it for this project only.")


# ------------------------------------------------------------------ commands
def _folder(args: list[str]) -> Path:
    folder = Path(args[0]).expanduser() if args else Path.cwd()
    if not folder.is_dir():
        sys.exit(f"Not a folder: {folder}")
    return folder.resolve()


def cmd_list(_: list[str]) -> None:
    projects = get_projects()
    print(f"Global Stop hook: {'installed' if global_hook_installed() else 'not installed'}")
    if not projects:
        print("Calls about: every project where the hook runs (ANNOUNCE_PROJECTS is empty)")
    else:
        print("Calls about these projects:")
        for p in projects:
            print(f"  {p}{'' if p.is_dir() else '   (folder not found)'}")


def cmd_add(args: list[str]) -> None:
    folder = _folder(args)
    projects = get_projects()
    if folder in projects:
        print(f"Already on: {folder}")
    else:
        set_projects([*projects, folder])
        print(f"Calls on for: {folder}")
    if not global_hook_installed():
        hook_install()


def cmd_remove(args: list[str]) -> None:
    folder = Path(args[0]).expanduser().resolve() if args else Path.cwd().resolve()
    projects = get_projects()
    if folder not in projects:
        print(f"Not in the list: {folder}")
        return
    rest = [p for p in projects if p != folder]
    set_projects(rest)
    print(f"Calls off for: {folder}")
    if not rest:
        print("Note: the list is now empty, which means calls about EVERY project. "
              "Use `hook-uninstall` to turn calls off completely.")


def cmd_all(_: list[str]) -> None:
    set_projects([])
    print("Calls on for every project.")
    if not global_hook_installed():
        hook_install()


COMMANDS = {
    "list": cmd_list, "add": cmd_add, "remove": cmd_remove, "all": cmd_all,
    "hook-install": lambda _: hook_install(), "hook-uninstall": lambda _: hook_uninstall(),
}


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    command = sys.argv[1] if len(sys.argv) > 1 else "list"
    if command not in COMMANDS:
        sys.exit(f"Usage: python scripts/projects.py [{'|'.join(COMMANDS)}] [folder]")
    COMMANDS[command](sys.argv[2:])


if __name__ == "__main__":
    main()
