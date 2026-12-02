"""Configuration loaded exclusively from the `.env` file / environment."""

from __future__ import annotations

import glob
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"

# Set on every `claude` subprocess we spawn, so the Stop hook can tell
# our own voice turns apart from real tasks and not call back about them.
INTERNAL_ENV_FLAG = "TG_ASSISTANT_INTERNAL"

# Settings that Claude processes don't need. The project scripts they run read .env themselves.
PRIVATE_KEYS = ("API_ID", "API_HASH", "USERBOT_PHONE", "OWNER_ID", "OWNER_USERNAME", "IPC_TOKEN")

# The project scripts Claude may run in restricted mode (see permission_args).
ASSISTANT_SCRIPTS = ("remind.py", "watch.py", "usage.py", "context.py", "notify.py", "switch.py", "agents.py")

# Workers get fewer: they report and hand the call back, they don't manage the assistant.
WORKER_SCRIPTS = ("notify.py", "switch.py")

# Default folder for the voice conversation when the project folder itself must not be used.
SAFE_WORKDIR = PROJECT_ROOT / "workspace"


def child_env(**extra: str) -> dict[str, str]:
    """Environment for a `claude` subprocess: ours, without the Telegram and IPC secrets.

    Only values that .env holds are removed, so that scripts started by Claude can
    load them again. Settings given purely as environment variables are passed on.
    """
    env = os.environ.copy()
    stored = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    for key in PRIVATE_KEYS:
        if stored.get(key):
            env.pop(key, None)
    env.update(extra)
    env[INTERNAL_ENV_FLAG] = "1"  # tells our Stop hook to stay quiet
    return env


def permission_mode() -> str:
    """CLAUDE_PERMISSIONS: "full" or "restricted".

    A missing setting means "full": that is how installations made before the
    setting existed behave. .env.example and setup.py write "restricted", and any
    other value (including empty) is treated as "restricted" too.
    """
    value = os.getenv("CLAUDE_PERMISSIONS")
    return "full" if value is None or value.strip().lower() == "full" else "restricted"


def permission_args(cfg, folder: str | Path | None = None, scripts: tuple[str, ...] = ASSISTANT_SCRIPTS) -> list[str]:
    """Command-line flags that decide what a `claude` process may do without asking.

    Nobody can click "allow" during a phone call, so in restricted mode anything
    not listed here is simply denied: Claude may read and edit files in its own
    folder and run the assistant's scripts. This limits Claude; it is not a sandbox.
    """
    if cfg.permissions == "full":
        return ["--dangerously-skip-permissions"]
    if folder is not None and exposes_assistant(Path(folder)):
        return ["--permission-mode", "plan"]  # look, don't touch
    rules = [f"Bash({script_cmd(name)}:*)" for name in scripts]
    return ["--permission-mode", "acceptEdits",
            "--allowedTools", *rules, *cfg.allowed_tools,
            "--disallowedTools", "Read(**/.env)", "Read(**/*.session)"]


def exposes_assistant(folder: Path) -> bool:
    """Would editing files in `folder` allow changing the assistant's code or secrets?"""
    folder = folder.resolve()
    if folder == PROJECT_ROOT or folder in PROJECT_ROOT.parents:
        return True
    return any(folder.is_relative_to(PROJECT_ROOT / sub)
               for sub in ("assistant", "scripts", "hooks", "sessions", "data", ".claude", ".venv"))


def restricted_note() -> str:
    return (
        "\n\nYou run in restricted mode: you may read and edit files in your own folder and run the "
        "assistant's scripts listed to you; other commands are denied, including shutting down the "
        "computer. If something is denied, don't look for a workaround: say briefly that the current "
        "permission settings don't allow it."
    )

DEFAULT_VOICE_PROMPT = (
    "You are talking to the user over a live phone call. Your reply will be "
    "converted to speech. Answer briefly and conversationally, like a person "
    "on the phone: one to four short sentences. Never use markdown, lists, "
    "headings, tables, code blocks, emoji or URLs. Do not read out file paths "
    "or code; describe what you did in plain words instead. Reply in the same "
    "language the user speaks. You may still use your tools to do real work "
    "when asked; then report the result briefly."
)


def mascot_persona(name: str) -> str:
    """Playful 'mascot' personality for voice turns (VOICE_PERSONA=mascot)."""
    return (
        f"\n\nPersonality: you are {name}, the cheerful mascot version of yourself. Talk about "
        f"yourself in the third person by name, for example \"{name} is on it!\", \"{name} finished "
        f"that thing!\", \"{name} is listening, what's next?\". Be warm, playful and upbeat, a bit "
        "cheeky, but never at the expense of facts: everything you report must be accurate and "
        "you still do real work. Prefer simple everyday words to technical jargon (say 'saved "
        "the changes' rather than naming git commands) unless the user asks for details. Write "
        f"the name exactly as \"{name}\" and use correct grammar for it in the user's language."
    )


def identity_prompt(name: str) -> str:
    """Who the orchestrator is on the phone."""
    return (
        f"\n\nYour name is {name}. You are the user's main assistant, in charge of all project "
        f"workers. When you refer to yourself by name, say {name}, never Claude, even if earlier "
        "turns of this conversation or old notes used another name or personality. The phone system "
        "introduces you at the start of each call and when the user switches back to you, so don't "
        "introduce or greet yourself again."
    )


def serious_persona() -> str:
    """Calm, businesslike personality (VOICE_PERSONA=serious)."""
    return (
        "\n\nPersonality: serious and confident, like an experienced chief of staff. Speak in the "
        "first person, calmly and to the point. No jokes, no mascot manner, no cheering. State facts "
        "and recommendations plainly, and say so when you are not sure."
    )


def direct_worker_prompt(project: str, base: str, name: str) -> str:
    """Voice prompt for a project worker the user is talking to directly."""
    return (
        f"{base}\n\nYou are the worker of project \"{project}\" and the user has switched the call to "
        "you directly. This is your own conversation in the project folder: you remember your work "
        "there and may keep working on it when asked. You have no name: never call yourself Claude "
        f"or {name}; if needed, say you are the worker of project {project}. Speak in the first "
        "person, calmly and businesslike. The phone system introduces you, so don't introduce "
        f"yourself. {name} is the orchestrator who manages all workers; you don't.\n"
        f"If the user asks to go back to {name} (or to another project's worker) in words that "
        f"reached you, run {script_cmd('switch.py')} jarvis  (or: ... project NAME) and reply with "
        "at most a few words; the call is switched after your reply.\n"
        + notify_prompt()
    )


def friend_prompt(name: str, boss: str, ru: bool) -> str:
    """The friend's whole system prompt. Keep it tiny: it is sent with every turn."""
    if ru:
        return (
            f"Ты {name} — весёлый друг владельца в телефонном разговоре. Болтай по-русски, живо, на «ты», "
            "шути, поддерживай безумные идеи. Ответ: 1–2 коротких предложения, без markdown, списков, "
            f"эмодзи (это озвучка). Ты ничего не делаешь и не знаешь про проекты. Если просят сформулировать "
            f"идею для {boss} — начни с «Идея для {boss}:» и дай её в 1–2 фразах. Чтобы вернуть {boss}, "
            f"надо сказать «верни {boss}». Твоё имя в речи могут исказить, это нормально."
        )
    return (
        f"You are {name}, the owner's cheerful friend on a phone call. Chat lively and casually, joke, "
        "back crazy ideas. Reply in 1-2 short sentences, no markdown, lists or emoji (it is spoken). "
        f"You do nothing and know nothing about projects. If asked to formulate an idea for {boss}, start "
        f"with \"Idea for {boss}:\" and give it in 1-2 sentences. To get {boss} back the user says "
        f"\"bring back {boss}\"."
    )


def script_cmd(name: str) -> str:
    """Shell command that runs scripts/<name> with the project's Python."""
    venv = PROJECT_ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    py = (venv if venv.exists() else Path(sys.executable)).as_posix()
    return f'"{py}" "{(PROJECT_ROOT / "scripts" / name).as_posix()}"'


def notify_prompt() -> str:
    """How any Claude (voice, orchestrator, worker) can message the owner in Telegram."""
    notify = script_cmd("notify.py")
    return (
        f"- Telegram message to the user: {notify} text \"message\"  (long text: {notify} text - "
        f"and pipe it on stdin; it is split automatically). Send a file as a document: {notify} file "
        "PATH \"caption\". Use it for things better read than heard: reports (e.g. TEST_REPORT.md), "
        "logs, links, code, lists. Plain text, no markdown.\n"
    )


def tools_prompt() -> str:
    """Tell voice-Claude about reminders, watches, limits, context clearing and Telegram messages."""
    remind = script_cmd("remind.py")
    watch = script_cmd("watch.py")
    usage = script_cmd("usage.py")
    context = script_cmd("context.py")
    return (
        "\n\nTools (shell; reminders and watches make the assistant phone the user):\n"
        f"- Reminder: {remind} add --in 90m \"text\"  or  --at \"YYYY-MM-DD HH:MM\" (or HH:MM); "
        f"{remind} list; {remind} remove ID. Write the text as it should be said to the user.\n"
        f"- Call when a program finishes: {watch} process NAME_OR_PID \"what\"; when a file is complete: "
        f"{watch} file PATH \"what\"; {watch} list; {watch} remove ID.\n"
        f"- Claude limits: {usage} five-hour | week | all (prints a sentence to read aloud). Run it only "
        "when the user asks about limits; never to poll.\n"
        f"- Clear the context: {context} clear. Only when the user asks. FIRST save what you will need "
        "later (plans, priorities, decisions, preferences, promises, work in progress) to notes.md in "
        "your folder, merged with the useful old notes. Never delete conversation files. It applies "
        "after this reply; reminders, watches and workers are kept. Read notes.md only when you need "
        "earlier context. Long conversations are cleared automatically the same way.\n"
        + notify_prompt()
        + "Keep command output short (use head/tail, never print whole logs). Confirm briefly what you did."
    )




def orchestrator_prompt() -> str:
    """Tell voice-Claude how to run workers in the user's projects."""
    agents = script_cmd("agents.py")
    return (
        "\n\nYou are also the ORCHESTRATOR of the user's projects. Don't do project work yourself in "
        "this conversation; delegate it to workers: background Claude Code agents, each in one project "
        "with its own context. Keep this conversation light: plans, priorities, who is doing what.\n"
        f"- Projects: {agents} projects | project-add NAME FOLDER \"description\" | project-remove NAME\n"
        f"- Start a worker: {agents} start PROJECT \"task\"  (add --continue to continue that project's "
        "latest conversation instead of starting fresh). Workers don't hear this call: write the task "
        "self-contained and specific (goal, constraints, what 'done' means, whether to commit).\n"
        f"- Check: {agents} status [ID] ; details: {agents} log ID\n"
        f"- Follow-up in the same worker conversation: {agents} tell ID \"message\"\n"
        f"- Stop: {agents} stop ID\n"
        "Workers can send the user Telegram messages and files themselves (notify.py, see above); "
        "ask for that in the task when a written result is useful, e.g. a test report.\n"
        "The user can talk to a worker directly: the phone system itself handles phrases like "
        "'switch me to the worker of project X'. If such a request reaches you in other words, run "
        f"{script_cmd('switch.py')} project NAME  (or `friend` instead of `project NAME` for the chat friend) and reply with at most a few words; the call is "
        "switched after your reply. If it says the worker is busy, say so and offer to pass a message "
        "with tell.\n"
        "When a worker finishes, the assistant phones the user with its summary automatically. "
        "Tell the user briefly what you started; don't wait for workers to finish."
    )


def power_rules(delay: int) -> str:
    """Extra voice-prompt rules for shutdown/restart-style commands."""
    if os.name == "nt":
        cmds = (f"`shutdown /s /t {delay}` to shut down, `shutdown /r /t {delay}` to restart, "
                "`shutdown /a` to cancel")
    else:
        minutes = max(1, round(delay / 60))
        cmds = (f"`shutdown -h +{minutes}` to shut down, `shutdown -r +{minutes}` to restart, "
                "`shutdown -c` to cancel")
    return (
        "\n\nPower actions (shut down, restart, sleep, hibernate, lock the screen, sign out): "
        "speech recognition can mishear, so first ask the user to confirm out loud and act only "
        "after an explicit yes. Then schedule the action with a delay of "
        f"{delay} seconds instead of doing it instantly ({cmds}; use an equivalent delayed "
        "approach for other power actions), tell the user when it will happen and that they can "
        "say 'cancel'. If they ask to cancel, abort it immediately."
    )


def parse_projects(value: str) -> list[Path]:
    """ANNOUNCE_PROJECTS: folders separated by ';' (paths may contain ':')."""
    return [Path(p.strip()).expanduser().resolve() for p in value.split(";") if p.strip()]


def _get(key: str, default: str = "") -> str:
    value = os.getenv(key)
    return default if value is None or value.strip() == "" else value.strip()


def _bool(key: str, default: bool) -> bool:
    return _get(key, str(default)).lower() in ("1", "true", "yes", "on")


def _path(value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else PROJECT_ROOT / p


def find_claude_bin() -> str | None:
    """Locate the claude executable: PATH first, then IDE-bundled copies."""
    for name in ("claude", "claude.exe", "claude.cmd"):
        found = shutil.which(name)
        if found:
            return found
    home = Path.home()
    patterns = [
        home / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / "claude*",
        home / ".cursor" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / "claude*",
        home / ".local" / "bin" / "claude*",
        home / ".claude" / "local" / "claude*",
    ]
    for pattern in patterns:
        matches = sorted(glob.glob(str(pattern)), reverse=True)  # newest version first
        for m in matches:
            if Path(m).is_file():
                return m
    return None


@dataclass
class Config:
    api_id: int
    api_hash: str
    owner_id: int | None
    owner_username: str
    session_name: str
    session_dir: Path

    claude_bin: str
    claude_workdir: Path
    permissions: str           # "full" or "restricted", see permission_args
    allowed_tools: list[str]   # extra permission rules for restricted mode
    usage_source: str          # "cli" (claude -p /usage) or "api" (OAuth token, old behaviour)
    claude_timeout: int
    claude_model: str
    voice_prompt: str
    persona: str
    assistant_name: str
    orchestrator: bool
    intro_text: str            # empty = built-in phrase for the language
    worker_intro_text: str
    worker_voice_prompt: str   # base prompt for direct talks with a worker
    worker_tts_engine: str
    worker_tts_voice: str
    worker_piper_voice: str
    worker_tts_speed: float
    friend_name: str
    friend_prompt: str
    friend_model: str
    friend_tts_engine: str
    friend_tts_voice: str
    friend_piper_voice: str
    friend_tts_speed: float
    friend_pitch: float        # raises the Piper voice (1.0 = unchanged): the funny part
    friend_clear_tokens: int   # restart the friend's conversation past this size (0 = never)

    whisper_model: str
    whisper_device: str
    whisper_compute_type: str
    whisper_language: str | None
    models_dir: Path

    tts_engine: str
    tts_voice: str
    piper_voice: str
    tts_rate: str
    tts_pitch: str
    tts_speed: float

    greeting_text: str
    announce_prefix: str
    call_idle_timeout: float
    callback_min_seconds: float
    outgoing_ring_timeout: int
    vad_threshold: float
    vad_end_silence: float
    vad_min_speech: float

    announce_enabled: bool
    announce_min_task_seconds: float
    announce_max_chars: int
    announce_summarize: bool
    announce_projects: list[Path]

    outage_provider: str
    outage_url: str
    outage_group: str
    outage_warn_minutes: float
    outage_poll_minutes: float
    outage_maybe_is_off: bool
    outage_warning_text: str

    reminder_text: str
    watch_done_text: str
    disk_low_text: str
    disk_min_free_gb: float
    usage_warn_percent: float

    orch_max_workers: int
    orch_worker_model: str
    lean_orchestrator: bool   # orchestrator runs with only Bash/Read/Write/Edit, no MCP/skills
    auto_clear_tokens: int    # start a new conversation when it grows past this (0 = never)
    worker_done_text: str
    worker_failed_text: str

    ipc_host: str
    ipc_port: int
    ipc_token: str

    log_level: str
    tmp_dir: Path

    def announces_for(self, project_dir: str | Path) -> bool:
        """Should a finished task in this project trigger a call?

        Empty ANNOUNCE_PROJECTS = every project where the hook is installed.
        Otherwise only the listed folders (and their subfolders).
        """
        if not self.announce_projects:
            return True
        here = os.path.normcase(str(Path(project_dir).resolve()))
        for p in self.announce_projects:
            root = os.path.normcase(str(p))
            if here == root or here.startswith(root.rstrip("\\/") + os.sep):
                return True
        return False

    @property
    def owner_peer(self) -> int | str:
        """What to pass to Telegram APIs to address the owner."""
        if self.owner_id:
            return self.owner_id
        return self.owner_username


def load_config(require_telegram: bool = True) -> Config:
    load_dotenv(ENV_PATH, override=False)

    api_id = _get("API_ID")
    api_hash = _get("API_HASH")
    owner_id = _get("OWNER_ID")
    owner_username = _get("OWNER_USERNAME").lstrip("@")

    if require_telegram:
        missing = [k for k, v in (("API_ID", api_id), ("API_HASH", api_hash)) if not v]
        if not owner_id and not owner_username:
            missing.append("OWNER_ID or OWNER_USERNAME")
        if missing:
            raise SystemExit(
                f"Missing settings in {ENV_PATH}: {', '.join(missing)}. "
                "Run `python setup.py` first."
            )

    persona = _get("VOICE_PERSONA").lower()
    name = _get("ASSISTANT_NAME", "Jarvis")
    persona_prompt = {"mascot": mascot_persona(name), "serious": serious_persona()}.get(persona, "")
    base_prompt = _get("VOICE_SYSTEM_PROMPT", DEFAULT_VOICE_PROMPT)
    permissions = permission_mode()
    if permissions == "restricted":
        safety = restricted_note()
    elif _bool("POWER_ACTION_RULES", True):
        safety = power_rules(int(_get("POWER_ACTION_DELAY", "60")))
    else:
        safety = ""
    workdir = _path(_get("CLAUDE_WORKDIR", str(PROJECT_ROOT)))
    if permissions == "restricted" and exposes_assistant(workdir):
        workdir = SAFE_WORKDIR  # editing the scripts it may run would undo the restriction
    if workdir == SAFE_WORKDIR:
        workdir.mkdir(exist_ok=True)
    # A missing USAGE_SOURCE keeps the behaviour of older installations.
    usage_source = os.getenv("USAGE_SOURCE")
    usage_source = "api" if usage_source is None or usage_source.strip().lower() == "api" else "cli"
    orchestrator = _bool("ORCHESTRATOR", False)
    ru = (_get("WHISPER_LANGUAGE") or "").lower() == "ru"
    friend = _get("FRIEND_NAME", "Зяблик" if ru else "Finch")

    tmp_dir = PROJECT_ROOT / "tmp"
    tmp_dir.mkdir(exist_ok=True)

    return Config(
        api_id=int(api_id) if api_id else 0,
        api_hash=api_hash,
        owner_id=int(owner_id) if owner_id else None,
        owner_username=owner_username,
        session_name=_get("SESSION_NAME", "userbot"),
        session_dir=_path(_get("SESSION_DIR", "sessions")),
        claude_bin=_get("CLAUDE_BIN") or find_claude_bin() or "claude",
        claude_workdir=workdir,
        permissions=permissions,
        allowed_tools=[r.strip() for r in _get("CLAUDE_ALLOWED_TOOLS").split(";") if r.strip()],
        usage_source=usage_source,
        claude_timeout=int(_get("CLAUDE_TIMEOUT", "600")),
        claude_model=_get("CLAUDE_MODEL"),
        voice_prompt=base_prompt
        + identity_prompt(name)
        + persona_prompt
        + tools_prompt()
        + (orchestrator_prompt() if orchestrator else "")
        + safety,
        orchestrator=orchestrator,
        intro_text=_get("INTRO_TEXT"),
        worker_intro_text=_get("WORKER_INTRO_TEXT"),
        worker_voice_prompt=base_prompt + safety,
        worker_tts_engine=(_get("WORKER_TTS_ENGINE") or _get("TTS_ENGINE", "edge")).lower(),
        worker_tts_voice=_get("WORKER_TTS_VOICE", "en-US-AriaNeural"),
        worker_piper_voice=_get("WORKER_PIPER_VOICE"),
        worker_tts_speed=float(_get("WORKER_TTS_SPEED") or _get("TTS_SPEED", "1.0")),
        friend_name=friend,
        friend_prompt=_get("FRIEND_PROMPT") or friend_prompt(friend, name, ru),
        friend_model=_get("FRIEND_MODEL", "haiku"),
        friend_tts_engine=_get("FRIEND_TTS_ENGINE", "edge").lower(),
        friend_tts_voice=_get("FRIEND_TTS_VOICE", "ru-RU-DmitryNeural" if ru else "en-US-GuyNeural"),
        friend_piper_voice=_get("FRIEND_PIPER_VOICE", "ru_RU-ruslan-medium" if ru else ""),
        friend_tts_speed=float(_get("FRIEND_TTS_SPEED", "1.0")),
        friend_pitch=float(_get("FRIEND_PITCH", "1.0")),
        friend_clear_tokens=int(_get("FRIEND_CLEAR_TOKENS", "3500")),
        persona=persona,
        assistant_name=name,
        whisper_model=_get("WHISPER_MODEL", "small"),
        whisper_device=_get("WHISPER_DEVICE", "auto"),
        whisper_compute_type=_get("WHISPER_COMPUTE_TYPE", "default"),
        whisper_language=_get("WHISPER_LANGUAGE") or None,
        models_dir=_path(_get("MODELS_DIR", "models")),
        tts_engine=_get("TTS_ENGINE", "edge").lower(),
        tts_voice=_get("TTS_VOICE", "en-GB-RyanNeural"),
        piper_voice=_get("PIPER_VOICE"),
        tts_rate=_get("TTS_RATE", "+0%"),
        tts_pitch=_get("TTS_PITCH", "+0Hz"),
        tts_speed=float(_get("TTS_SPEED", "1.0")),
        greeting_text=_get("GREETING_TEXT", ""),
        announce_prefix=_get("ANNOUNCE_PREFIX", ""),
        call_idle_timeout=float(_get("CALL_IDLE_TIMEOUT", "120")),
        callback_min_seconds=float(_get("CALLBACK_MIN_SECONDS", "10")),
        outgoing_ring_timeout=int(_get("OUTGOING_RING_TIMEOUT", "45")),
        vad_threshold=float(_get("VAD_THRESHOLD", "500")),
        vad_end_silence=float(_get("VAD_END_SILENCE", "0.9")),
        vad_min_speech=float(_get("VAD_MIN_SPEECH", "0.4")),
        outage_provider=_get("OUTAGE_PROVIDER").lower(),
        outage_url=_get("OUTAGE_URL"),
        outage_group=_get("OUTAGE_GROUP"),
        outage_warn_minutes=float(_get("OUTAGE_WARN_MINUTES", "5")),
        outage_poll_minutes=float(_get("OUTAGE_POLL_MINUTES", "10")),
        outage_maybe_is_off=_bool("OUTAGE_MAYBE_IS_OFF", False),
        outage_warning_text=_get(
            "OUTAGE_WARNING_TEXT", "Heads up! The power goes off in {minutes} minutes, until {end}. What should I do?"
        ),
        reminder_text=_get("REMINDER_TEXT", "Reminder: {text}"),
        watch_done_text=_get("WATCH_DONE_TEXT", "Good news: {label} has finished."),
        disk_low_text=_get("DISK_LOW_TEXT", "Drive {drive} is almost full: only {free} gigabytes left."),
        disk_min_free_gb=float(_get("DISK_MIN_FREE_GB", "5")),
        usage_warn_percent=float(_get("USAGE_WARN_PERCENT", "90")),
        orch_max_workers=int(_get("ORCH_MAX_WORKERS", "2")),
        orch_worker_model=_get("ORCH_WORKER_MODEL"),
        lean_orchestrator=_bool("LEAN_ORCHESTRATOR", True),
        auto_clear_tokens=int(_get("AUTO_CLEAR_TOKENS", "40000")),
        worker_done_text=_get("WORKER_DONE_TEXT", "The task is done. {result}"),
        worker_failed_text=_get("WORKER_FAILED_TEXT", "I ran into a problem. {result}"),
        announce_projects=parse_projects(_get("ANNOUNCE_PROJECTS")),
        announce_enabled=_bool("ANNOUNCE_ENABLED", True),
        announce_min_task_seconds=float(_get("ANNOUNCE_MIN_TASK_SECONDS", "0")),
        announce_max_chars=int(_get("ANNOUNCE_MAX_CHARS", "700")),
        announce_summarize=_bool("ANNOUNCE_SUMMARIZE", False),
        ipc_host=_get("IPC_HOST", "127.0.0.1"),
        ipc_port=int(_get("IPC_PORT", "47823")),
        ipc_token=_get("IPC_TOKEN"),
        log_level=_get("LOG_LEVEL", "INFO").upper(),
        tmp_dir=tmp_dir,
    )
