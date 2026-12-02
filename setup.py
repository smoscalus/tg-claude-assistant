#!/usr/bin/env python3
"""Interactive first-time setup for tg-claude-assistant.

  1. Gets API_ID / API_HASH from my.telegram.org (or lets you paste them).
  2. Logs the userbot (second) account in and saves the session.
  3. Resolves your main account (owner) by @username or numeric id.
  4. Writes everything to `.env` and installs the Claude Code Stop hook
     into `.claude/settings.local.json`.

Run:  python setup.py

Non-interactive use (e.g. driven by another program): set SETUP_INPUT_DIR to
a directory; each answer is then read from `<dir>/<key>.txt` as it appears.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import random
import re
import secrets
import shutil
import string
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
SETTINGS_LOCAL = ROOT / ".claude" / "settings.local.json"
HOOK_SCRIPT = ROOT / "hooks" / "stop_call.py"

sys.path.insert(0, str(ROOT))

LANG_PRESETS = {
    "en": {
        "TTS_VOICE": "en-GB-RyanNeural",
        "WORKER_TTS_VOICE": "en-US-AriaNeural",
        "WORKER_PIPER_VOICE": "en_US-amy-medium",
        "PIPER_VOICE": "en_US-ryan-medium",
        "WHISPER_LANGUAGE": "en",
        "GREETING_TEXT": "I'm listening.",
        "ANNOUNCE_PREFIX": "Claude has finished a task.",
        "INTRO_TEXT": "This is {name}.",
        "WORKER_INTRO_TEXT": "This is the worker of project {project}.",
    },
    "ru": {
        "TTS_VOICE": "fr-FR-RemyMultilingualNeural",  # speaks Russian; Dmitry is the friend's voice
        "WORKER_TTS_VOICE": "ru-RU-SvetlanaNeural",
        "WORKER_PIPER_VOICE": "ru_RU-dmitri-medium",
        "PIPER_VOICE": "ru_RU-denis-medium",
        "WHISPER_LANGUAGE": "ru",
        "GREETING_TEXT": "Слушаю.",
        "ANNOUNCE_PREFIX": "Задача выполнена.",
        "INTRO_TEXT": "Говорит {name}.",
        "WORKER_INTRO_TEXT": "Говорит работник проекта {project}.",
    },
}


# --------------------------------------------------------------------------- io
def ask(key: str, prompt: str, default: str = "", secret: bool = False) -> str:
    suffix = f" [{default}]" if default and not secret else ""
    input_dir = os.environ.get("SETUP_INPUT_DIR")
    if input_dir:
        path = Path(input_dir) / f"{key}.txt"
        print(f"? {prompt}{suffix}  (waiting for {path})", flush=True)
        while not path.exists():
            time.sleep(0.5)
        time.sleep(0.2)
        value = path.read_text(encoding="utf-8").strip()
        path.unlink(missing_ok=True)
    elif secret:
        value = getpass.getpass(f"? {prompt}: ")
    else:
        value = input(f"? {prompt}{suffix}: ")
    value = value.strip()
    return value or default


YES = {"y", "yes", "д", "да", "н"}   # "н" = the Y key on a Russian keyboard layout
NO = {"n", "no", "нет", "т"}        # "т" = the N key on a Russian keyboard layout


def yes(key: str, prompt: str, default: bool = True) -> bool:
    while True:
        answer = ask(key, f"{prompt} (y/n)", "y" if default else "n").lower()
        if answer in YES:
            return True
        if answer in NO:
            return False
        info("Please answer y or n.")


def normalize_phone(raw: str) -> str | None:
    phone = re.sub(r"[\s()-]", "", raw)
    if phone.startswith("00"):
        phone = "+" + phone[2:]
    if not re.fullmatch(r"\+\d{8,15}", phone):
        return None
    return phone


def ask_phone(default: str = "") -> str:
    while True:
        phone = normalize_phone(ask("phone", "Userbot phone number with country code (e.g. +<country code><number>)", default))
        if phone:
            return phone
        info("Use international format with '+' and country code, e.g. +<country code><number>, no spaces needed.")
        default = ""


def info(msg: str) -> None:
    print(f"  {msg}", flush=True)


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*([A-Z0-9_]+)\s*=(.*)$", line)
            if m:
                values[m.group(1)] = m.group(2).strip()
    return values


def write_env(values: dict[str, str]) -> None:
    """Fill the .env.example template so the comments are preserved."""
    lines, seen = [], set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Z0-9_]+)\s*=", line)
        if m and m.group(1) in values:
            key = m.group(1)
            lines.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            lines.append(line)
    extra = [f"{k}={v}" for k, v in values.items() if k not in seen]
    if extra:
        lines += ["", "# Extra settings", *extra]
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_PATH, 0o600)
    except OSError:
        pass


def load_settings(example: Path, current: Path) -> dict[str, str]:
    """The saved settings on top of the template's defaults.

    An existing installation must not silently get the template's value for a
    setting that changes behaviour and that its .env doesn't have yet.
    """
    saved = read_env(current)
    env = read_env(example) | saved
    if saved.get("OWNER_ID") or saved.get("OWNER_USERNAME"):
        for key, old_behaviour in (("CLAUDE_PERMISSIONS", "full"), ("USAGE_SOURCE", "api"), ("CLAUDE_WORKDIR", "")):
            if key not in saved:
                env[key] = old_behaviour
    return env


# ------------------------------------------------------------- my.telegram.org
class MyTelegram:
    BASE = "https://my.telegram.org"

    def __init__(self) -> None:
        import requests

        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (X11; Linux x86_64) tg-claude-assistant-setup"

    def login(self, phone: str) -> None:
        r = self.s.post(f"{self.BASE}/auth/send_password", data={"phone": phone}, timeout=30)
        try:
            random_hash = r.json()["random_hash"]
        except Exception:
            raise RuntimeError(f"my.telegram.org refused to send a code: {r.text.strip()[:200]}")
        code = ask(
            "mytg_code",
            "Code from my.telegram.org (sent as a message to the userbot account in Telegram)",
        )
        r = self.s.post(
            f"{self.BASE}/auth/login",
            data={"phone": phone, "random_hash": random_hash, "password": code},
            timeout=30,
        )
        if r.text.strip() != "true":
            raise RuntimeError(f"my.telegram.org login failed: {r.text.strip()[:200]}")

    @staticmethod
    def _parse(html: str) -> tuple[str, str] | None:
        api_id = re.search(r"App api_id:.*?<strong>(\d+)</strong>", html, re.S)
        api_hash = re.search(r"App api_hash:.*?>\s*([0-9a-f]{32})\s*<", html, re.S)
        if api_id and api_hash:
            return api_id.group(1), api_hash.group(1)
        return None

    def get_credentials(self) -> tuple[str, str]:
        html = self.s.get(f"{self.BASE}/apps", timeout=30).text
        creds = self._parse(html)
        if creds:
            return creds
        form_hash = re.search(r'name="hash"\s+value="([^"]+)"', html)
        if not form_hash:
            raise RuntimeError("Could not find the app creation form on my.telegram.org/apps")
        suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
        r = self.s.post(
            f"{self.BASE}/apps/create",
            data={
                "hash": form_hash.group(1),
                "app_title": f"Voice Assistant {suffix}",
                "app_shortname": f"voiceassist{suffix}",
                "app_url": "",
                "app_platform": "desktop",
                "app_desc": "Personal voice assistant",
            },
            timeout=30,
        )
        if r.text.strip().upper().startswith("ERROR"):
            raise RuntimeError("my.telegram.org rejected app creation (often happens on VPN/new accounts)")
        creds = self._parse(self.s.get(f"{self.BASE}/apps", timeout=30).text)
        if not creds:
            raise RuntimeError("App created, but its credentials could not be read")
        return creds


def obtain_api_credentials(phone: str, env: dict[str, str]) -> tuple[str, str]:
    if env.get("API_ID") and env.get("API_HASH"):
        if yes("reuse_api", f"Reuse saved API_ID {env['API_ID']}?"):
            return env["API_ID"], env["API_HASH"]
    if yes("auto_api", "Fetch API_ID/API_HASH automatically from my.telegram.org?"):
        try:
            mt = MyTelegram()
            mt.login(phone)
            api_id, api_hash = mt.get_credentials()
            info(f"Got API_ID {api_id}")
            return api_id, api_hash
        except Exception as e:  # noqa: BLE001
            info(f"Automatic retrieval failed: {e}")
            info("Open https://my.telegram.org -> API development tools and paste the values.")
    api_id = ask("api_id", "API_ID")
    api_hash = ask("api_hash", "API_HASH (input is hidden, just paste and press Enter)", secret=True)
    if not api_id.isdigit() or not re.fullmatch(r"[0-9a-f]{32}", api_hash):
        raise SystemExit("API_ID must be a number and API_HASH 32 hex characters.")
    return api_id, api_hash


# -------------------------------------------------------------- telegram login
async def login_and_resolve_owner(api_id: str, api_hash: str, phone: str, env: dict[str, str]) -> dict[str, str]:
    from pyrogram import Client
    from pyrogram.errors import (
        FloodWait,
        PasswordHashInvalid,
        PeerIdInvalid,
        PhoneCodeExpired,
        PhoneCodeInvalid,
        PhoneNumberBanned,
        PhoneNumberInvalid,
        SessionPasswordNeeded,
        UsernameInvalid,
        UsernameNotOccupied,
    )

    session_dir = ROOT / (env.get("SESSION_DIR") or "sessions")
    session_dir.mkdir(parents=True, exist_ok=True)
    session_name = env.get("SESSION_NAME") or "userbot"
    client = Client(session_name, api_id=int(api_id), api_hash=api_hash, workdir=str(session_dir))

    authorized = await client.connect()
    try:
        if not authorized:
            try:
                sent = await client.send_code(phone)
            except FloodWait as e:
                wait = int(e.value)
                raise SystemExit(f"Telegram asks to wait {wait // 3600}h {wait % 3600 // 60}m before sending "
                                 f"another code to {phone}. Run setup.py again after that.")
            except (PhoneNumberInvalid, PhoneNumberBanned) as e:
                raise SystemExit(f"Telegram rejected {phone}: {e.MESSAGE if hasattr(e, 'MESSAGE') else e}. "
                                 "Check the number (with country code) and run setup.py again.")
            for attempt in range(3):
                code = ask("tg_code", "Login code Telegram sent to the userbot account")
                try:
                    await client.sign_in(phone, sent.phone_code_hash, code)
                    break
                except PhoneCodeInvalid:
                    info("Invalid code, try again.")
                except PhoneCodeExpired:
                    raise SystemExit("The code expired. Run setup.py again.")
                except SessionPasswordNeeded:
                    for _ in range(3):
                        password = ask("tg_password", "Two-step verification password", secret=True)
                        try:
                            await client.check_password(password)
                            break
                        except PasswordHashInvalid:
                            info("Wrong password, try again.")
                    else:
                        raise SystemExit("Too many wrong passwords.")
                    break
            else:
                raise SystemExit("Too many invalid codes.")
        me = await client.get_me()
        info(f"Userbot logged in as {me.first_name} (id {me.id})")

        default_owner = env.get("OWNER_USERNAME") and "@" + env["OWNER_USERNAME"] or env.get("OWNER_ID", "")
        while True:
            owner = ask("owner", "Your MAIN account: @username (recommended) or numeric id", default_owner)
            target: int | str = int(owner) if owner.lstrip("-").isdigit() else owner.lstrip("@")
            try:
                user = await client.get_users(target)
                break
            except (PeerIdInvalid, UsernameNotOccupied, UsernameInvalid, KeyError, ValueError) as e:
                info(f"Could not find that account ({type(e).__name__}).")
                if isinstance(target, int):
                    info("A bare id only works once the userbot has 'met' you: send it any message")
                    info("from your main account first, or enter your @username instead.")
        if user.id == me.id:
            raise SystemExit("The owner must be a different account than the userbot.")
        info(f"Owner: {user.first_name} (id {user.id})")
        return {
            "OWNER_ID": str(user.id),
            "OWNER_USERNAME": user.username or "",
            "SESSION_NAME": session_name,
            "SESSION_DIR": env.get("SESSION_DIR") or "sessions",
        }
    finally:
        await client.disconnect()


# ------------------------------------------------------------------ the hook
def install_hook() -> None:
    python = Path(sys.executable).as_posix()
    command = f'"{python}" "{HOOK_SCRIPT.as_posix()}"'
    settings: dict = {}
    if SETTINGS_LOCAL.exists():
        try:
            settings = json.loads(SETTINGS_LOCAL.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            info(f"{SETTINGS_LOCAL} is not valid JSON; leaving it untouched.")
            return
    stop_groups = settings.setdefault("hooks", {}).setdefault("Stop", [])
    # Drop any previous version of our hook, keep everything else.
    for group in stop_groups:
        group["hooks"] = [h for h in group.get("hooks", []) if "stop_call.py" not in h.get("command", "")]
    stop_groups[:] = [g for g in stop_groups if g.get("hooks")]
    stop_groups.append({"hooks": [{"type": "command", "command": command, "timeout": 30}]})
    SETTINGS_LOCAL.parent.mkdir(exist_ok=True)
    SETTINGS_LOCAL.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    info(f"Stop hook installed in {SETTINGS_LOCAL.relative_to(ROOT)}")


# ---------------------------------------------------------------------- main
def main() -> None:
    from assistant.config import find_claude_bin

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # Windows consoles default to a legacy codepage
            stream.reconfigure(encoding="utf-8", errors="replace")

    print("\n== tg-claude-assistant setup ==\n")
    print("You need a SECOND Telegram account for the bot (the 'userbot').")
    print("Nothing you enter here leaves this machine except to Telegram itself.\n")

    if not shutil.which("ffmpeg"):
        info("Warning: ffmpeg is not on PATH. Install it before starting the assistant (see README).\n")

    saved = read_env(ENV_PATH)
    env = load_settings(ENV_EXAMPLE, ENV_PATH)

    phone = ask_phone(normalize_phone(env.get("USERBOT_PHONE", "")) or "")
    env["USERBOT_PHONE"] = phone

    print("\n[1/4] Telegram API credentials")
    env["API_ID"], env["API_HASH"] = obtain_api_credentials(phone, env)
    write_env(env)  # save progress early

    print("\n[2/4] Userbot login and owner account")
    env |= asyncio.run(login_and_resolve_owner(env["API_ID"], env["API_HASH"], phone, env))
    write_env(env)

    print("\n[3/4] Voice settings")
    current_lang = env.get("WHISPER_LANGUAGE") or "en"
    lang = ask("lang", f"Conversation language ({'/'.join(LANG_PRESETS)} or other code)", current_lang).lower()
    if lang in LANG_PRESETS:
        if saved.get("OWNER_ID") and lang == saved.get("WHISPER_LANGUAGE"):
            env = LANG_PRESETS[lang] | env  # same language again: keep the chosen voices and phrases
        else:
            env |= LANG_PRESETS[lang]
    else:
        env["WHISPER_LANGUAGE"] = lang
        env["TTS_VOICE"] = ask("voice", "edge-tts voice (see `edge-tts --list-voices`)", env.get("TTS_VOICE", ""))
    if env.get("ASSISTANT_NAME") in (None, "", "Jarvis", "Джарвис"):
        env["ASSISTANT_NAME"] = "Джарвис" if lang == "ru" else "Jarvis"
    env["WHISPER_MODEL"] = ask(
        "whisper_model", "Whisper model (tiny/base/small/medium/large-v3/turbo)", env.get("WHISPER_MODEL") or "small"
    )
    if yes("persona", "Playful mascot persona (talks about itself by name: 'Jarvis finished it!')?",
           env.get("VOICE_PERSONA") == "mascot"):
        env |= {
            "VOICE_PERSONA": "mascot",
            "ASSISTANT_NAME": ask("assistant_name", "Name it calls itself", env["ASSISTANT_NAME"]),
            "ANNOUNCE_PREFIX": "",
            "ANNOUNCE_SUMMARIZE": "true",  # retell task reports in the persona's voice
        }
        env["GREETING_TEXT"] = "Что делаем?" if lang == "ru" else "What are we doing?"
    else:
        env["VOICE_PERSONA"] = "serious"  # calm and businesslike

    print("\n[4/4] Claude Code")
    claude_bin = env.get("CLAUDE_BIN") or find_claude_bin() or ""
    env["CLAUDE_BIN"] = ask("claude_bin", "Path to the claude executable", claude_bin)
    if not env["CLAUDE_BIN"]:
        info("claude not found - install Claude Code and set CLAUDE_BIN in .env later.")
    if not env.get("IPC_TOKEN"):
        env["IPC_TOKEN"] = secrets.token_hex(24)
    write_env(env)
    info(f"Settings saved to {ENV_PATH.name}")

    print("\nWhat may Claude do on this computer? Anyone who controls your main Telegram account")
    print("controls Claude. Restricted: it can read and edit files in its own folder (or a worker's")
    print("project) and run the assistant's scripts. Full: it runs ANY command without asking.")
    full = yes("full_access", "Give Claude FULL access to this computer?", env.get("CLAUDE_PERMISSIONS") == "full")
    env["CLAUDE_PERMISSIONS"] = "full" if full else "restricted"
    write_env(env)

    if yes("hook", "Install the Stop hook (Claude calls you when it finishes a task)?"):
        install_hook()

    print("\nDone! Start the assistant with:\n")
    print("    python -m assistant\n")
    print("Then call the userbot account from your main account.")
    print("Tip: make sure your main account's privacy settings allow calls from the userbot.\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nAborted. setup.py is interactive; run it in a terminal.")
        sys.exit(1)
