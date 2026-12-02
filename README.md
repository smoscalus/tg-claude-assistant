# tg-claude-assistant

[Инструкция на русском](README.ru.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

Talk to [Claude Code](https://docs.claude.com/en/docs/claude-code) by **phone**: call a second Telegram account from
your main one and have a voice conversation with Claude. When Claude finishes a task, it **calls you back** and reads
out the result.

```
 your main account ──call──▶  userbot (2nd account)  ──▶ faster-whisper ──▶ claude -p --continue
        ▲                         │                                               │
        └──────── voice ──────────┴────────── edge-tts ◀──────────────────────────┘
```

> **Read this before installing.**
> - This program lets a phone call drive Claude Code on your computer. Whoever controls your main Telegram account
>   controls it. Start with the default **restricted** mode and read [SECURITY.md](SECURITY.md) before choosing full
>   access.
> - It logs in a second Telegram account as a userbot. Telegram watches unofficial clients and can ban accounts.
> - Each person runs their own copy with their own Telegram accounts and their own Claude login. Don't let other
>   people use your Claude subscription through your installation.

## Features

- **Incoming calls.** The userbot answers calls **only from your account (`OWNER_ID`)** and ignores everyone else.
  Your speech is transcribed locally with `faster-whisper` and sent to one `claude -p --continue` process that stays
  open for the whole call, so you keep talking in the same Claude Code conversation. The reply is spoken sentence by
  sentence while Claude is still writing it, using `edge-tts` or local Piper voices. The first words usually come about
  1.5 s after you stop talking. Claude is told to answer
  briefly and conversationally, with no markdown or lists.
- **Outgoing calls.** A Claude Code `Stop` hook calls you when Claude finishes a task and reads a summary. You
  can keep talking afterwards. If you're already on a call, the summary is read in that call. If you don't answer,
  it's sent as a text message instead.
- **Hang up any time.** If you hang up while Claude is working, it finishes the task anyway. If the task took a while,
  it calls you back with the result. A quick reply arrives as a text message instead.
- **Restricted by default.** Claude may edit files in its own folder and run the assistant's scripts; full access to
  the computer is an explicit choice. See [Permissions](#permissions).
- **Power commands (full access only).** Claude is instructed to ask for a spoken "yes" before shutdown, restart or
  sleep, and to run it with a delay (`POWER_ACTION_DELAY`), so you can still say "cancel".
- **Power-outage warnings.** The assistant watches your utility's hourly outage schedule and calls you a few minutes
  before the power goes off. Claude tasks started from a call are paused, so you can decide what to do: save or commit
  work, shut the computer down, or carry on. If you don't answer, you get a text message.
- **Two characters, two voices.** The main assistant (Jarvis) and the project workers sound different, and every call
  starts by saying who is speaking. You can talk to a project's worker directly and come back to Jarvis. See
  [Two voices](#two-voices-jarvis-and-the-project-workers).
- **Voice reminders.** Say "remind me in an hour to call mom", and the assistant phones you at that time.
- **Computer watchdog.** Say "call me when the render finishes" or "...when this download is done", and you get a
  call when it's ready. It also calls when a drive is running out of space.
- **Claude plan limits.** Ask "how much of the five-hour limit is left?" or "...of the weekly limit?" and hear the
  same numbers as `/usage` in Claude Code. At 90% used, the assistant pauses the project workers and calls you.
- **Fresh start on request.** Say "clear the context" or "start with a clean slate", and the next turn begins a new,
  empty conversation, so a long history stops costing tokens.
- **Interactive setup.** `setup.py` fetches `api_id`/`api_hash` from my.telegram.org, logs the userbot in, resolves
  your account and writes `.env` and the hook config for you.
- **No secrets in the code.** Credentials and personal settings come from `.env`, which is git-ignored together with
  session files, model caches, audio, logs and the local hook config.

## Make it yours

The project is meant to be forked: take your own copy and change anything you like (the [MIT license](LICENSE)
allows it). Nothing you do in a fork affects this repository. A fork of a public repository is public; for a private
copy, create an empty private repository and push a clone to it. Your `.env`, sessions, logs and notes are
git-ignored, so they stay out of both.

| To change | Look at |
|---|---|
| Names, voices, phrases, language, models, permissions | `.env` (all options in [`.env.example`](.env.example)) |
| How the orchestrator behaves | [`orchestrator/CLAUDE.md`](orchestrator/CLAUDE.md) |
| Voice prompts and characters | [`assistant/config.py`](assistant/config.py) |
| Switching phrases, a new interface language | [`assistant/personas.py`](assistant/personas.py), `LANG_PRESETS` in [`setup.py`](setup.py) |
| The names Jarvis and Zyablik, which are also written into the code | `assistant/personas.py`, `assistant/worker.py`, `orchestrator/CLAUDE.md` |
| New things Claude can do by voice | add a program to `scripts/` and describe it in `tools_prompt()` |
| Your power utility's outage schedule | `PROVIDERS` in [`assistant/outages.py`](assistant/outages.py) |

[CONTRIBUTING.md](CONTRIBUTING.md) explains how the parts fit together. In the commands below, use your fork's
address.

## Requirements

| What | Notes |
|---|---|
| A computer that stays on | Developed and used on Windows 11. Linux and macOS should work but are not tested. |
| Python | 3.12 is what the lock file is tested with. |
| [FFmpeg](https://ffmpeg.org/) on `PATH` | Windows: `winget install Gyan.FFmpeg`. Debian/Ubuntu: `sudo apt install ffmpeg`. macOS: `brew install ffmpeg`. Open a new terminal afterwards. |
| [Claude Code](https://docs.claude.com/en/docs/claude-code) | Install it and run `claude` once to log in with your own account. |
| Your main Telegram account | The one you call from. |
| A **second** Telegram account | On its own phone number. A userbot is a regular user account; BotFather bots can't take 1:1 calls. |
| `api_id` / `api_hash` | From [my.telegram.org](https://my.telegram.org) for the second account; `setup.py` tries to fetch them. |
| Disk space | About 0.5 GB for Python packages, 0.5 GB for the `small` Whisper model (1.5 GB for `medium`), about 60 MB per Piper voice. With the GPU libraries the packages take about 2.4 GB. |

## Installation

Windows (PowerShell):

```powershell
git clone https://github.com/smoscalus/tg-claude-assistant.git
cd tg-claude-assistant
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.lock.txt
```

Linux / macOS:

```bash
git clone https://github.com/smoscalus/tg-claude-assistant.git
cd tg-claude-assistant
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.lock.txt` pins every package as used on Windows with Python 3.12. `requirements.txt` pins only the
direct dependencies and is the one to use elsewhere. For an NVIDIA GPU add `pip install -r requirements-gpu.txt`.

## Setup

```bash
python setup.py
```

The wizard asks for:

1. **The userbot's phone number.** Telegram sends a code *to the userbot account* (as a Telegram message) to log into
   my.telegram.org, and the wizard reads your `api_id`/`api_hash` there. It creates an app if needed. If that fails
   (it sometimes does on VPNs or fresh accounts), paste them manually from https://my.telegram.org → *API development
   tools*.
2. **The Telegram login code** (a second code) and your 2FA password, if you have one, to create the userbot session.
3. **Your main account**, as `@username` (recommended) or numeric id.
4. **The language**, which sets the voice, recognition language and phrases. It also asks for the Whisper model size
   and the path to `claude`.
5. Whether Claude gets **full access** to the computer. The default is no (see [Permissions](#permissions)).
6. Whether to install the **Stop hook** into `.claude/settings.local.json`.

Everything is saved to `.env`. See [`.env.example`](.env.example) for all options (VAD sensitivity, timeouts, voice,
Whisper device, etc.). You can also copy it to `.env` and fill it in by hand, but the userbot session still has to
be created by `setup.py`.

> Make sure your main account's *Privacy → Calls* settings allow calls from the userbot (e.g. add it to contacts).

## Running

```bash
python -m assistant
```

The first start downloads the speech models, which takes a few minutes. Keep it running. Call the userbot from your main account: it answers, greets you, and you talk. Pause about a second
after you finish speaking and Claude answers. Hang up any time. The bot also hangs up after `CALL_IDLE_TIMEOUT`
seconds of silence.

Manual test of an outgoing call:

```bash
python -m assistant --announce "Hello from your assistant"
```

### Start automatically (Windows)

```bash
python scripts/autostart.py install     # start at login, hidden, auto-restart on crash
python scripts/autostart.py status
python scripts/autostart.py restart     # load new code once the current call is over
python scripts/autostart.py uninstall   # remove and stop
```

This adds a launcher to your Startup folder, so no admin rights are needed. It runs
[`scripts/run_forever.cmd`](scripts/run_forever.cmd) in the background, which restarts the assistant 15 s after it
exits. Output goes to `logs/service.log`. If another copy is already running (e.g. in a terminal), the background copy
waits and takes over when that copy stops.

## Permissions

`CLAUDE_PERMISSIONS` in `.env` decides what Claude may do. There is nobody to click "allow" during a phone call, so
whatever is not allowed in advance is denied.

| | `restricted` (default for new installations) | `full` |
|---|---|---|
| Voice conversation | reads and edits files in its own folder, runs the assistant's scripts | any command, without asking |
| Project workers | read and edit files in their project; can't run tests, builds or git commits unless you allow them | any command, without asking |
| Shut down / restart by voice | not possible | after a spoken "yes" (an instruction to Claude, not a technical lock) |

- Allow more with `CLAUDE_ALLOWED_TOOLS`, rules in Claude Code's syntax separated by `;`, for example
  `Bash(git status:*);Bash(npm test:*)`.
- Claude Code may still run commands it considers read-only (such as `whoami`), and rules in your own Claude Code
  settings files apply too. Restricted mode is a limit, **not a sandbox**.
- In restricted mode the assistant's own folder can't be the voice folder (`workspace/` is used instead) or a worker
  project, and only you can add or remove projects (`scripts/agents.py project-add` in a terminal), not Claude.
- Installations whose `.env` has no `CLAUDE_PERMISSIONS` line (made before the setting existed) keep full access and
  log a warning. Add the line to confirm or change that.

## The Stop hook

`setup.py` writes `.claude/settings.local.json` (git-ignored, contains absolute paths).
[`.claude/settings.example.json`](.claude/settings.example.json) is the template if you want to configure it by
hand:

```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command",
      "command": "\"/path/to/.venv/bin/python\" \"/path/to/hooks/stop_call.py\"", "timeout": 30 }] }]
  }
}
```

**Choosing which projects call you:** install the hook once for all projects, then switch calls on per project:

```bash
python scripts/projects.py add                 # this folder (or: add D:\code\my-app)
python scripts/projects.py remove D:\code\old
python scripts/projects.py list
```

`add` installs the hook in `~/.claude/settings.json` the first time. A backup of that file is saved next to it, and
the project-only copy is removed so the hook doesn't fire twice. Projects that aren't on the list stay silent. An empty
list means every project.

How it behaves:

- The hook returns immediately. It passes the final message to the running assistant over localhost (authenticated
  with `IPC_TOKEN`). If the assistant isn't running, it starts a one-shot caller in the background.
- Turns that came from your voice calls don't trigger callbacks. The assistant marks its own `claude` processes with
  `TG_ASSISTANT_INTERNAL=1`.
- Set `ANNOUNCE_MIN_TASK_SECONDS` to be called only about longer tasks, and `ANNOUNCE_SUMMARIZE=true` to have Claude
  (haiku) condense the report for speech.
- The hook only fires for Claude sessions in **this** directory. To get calls from any project, put the same hook in
  `~/.claude/settings.json`.

## Configuration notes

| Setting | Notes |
|---|---|
| `CLAUDE_WORKDIR` | Directory whose most recent Claude conversation is continued. `.env.example` sets `workspace` (a git-ignored folder, created on first start); if empty, the project folder. |
| `CLAUDE_PERMISSIONS` / `CLAUDE_ALLOWED_TOOLS` | See [Permissions](#permissions). |
| `AUTO_CLEAR_TOKENS` | When the voice conversation grows past this many tokens (default 40000), Claude saves `notes.md` and starts a new one. `0` = never. |
| `LEAN_ORCHESTRATOR` | `true` (default): the voice conversation gets only the Bash, Read, Write and Edit tools, no connectors or skills, to save tokens. |
| `USAGE_SOURCE` | See [Claude plan limits](#claude-plan-limits). |
| Piper voice licences | Each voice has its own licence, see [License](#license). |
| `WHISPER_MODEL` | `small` is a good CPU default. Use `medium`/`large-v3`/`turbo` on a GPU. |
| `WHISPER_DEVICE` | `auto` tries CUDA, then falls back to CPU. For CUDA run `pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"`; the DLLs are picked up automatically on Windows. |
| `WHISPER_COMPUTE_TYPE` | On GTX 10xx/16xx (no tensor cores) use `int8_float32`: about 5x faster than the `float16` default there. |
| `TTS_ENGINE` | `edge` uses online Microsoft voices: best quality, about 1 s per phrase, and the service sometimes rate-limits. `piper` uses local voices: about 0.15 s per phrase and works offline. If `PIPER_VOICE` is set, Piper also takes over automatically when edge-tts fails. |
| `TTS_VOICE` / `PIPER_VOICE` | Voice for each engine: run `edge-tts --list-voices`, or see [Piper voices](https://huggingface.co/rhasspy/piper-voices). Piper voices download on first use. |
| `VOICE_PERSONA` / `ASSISTANT_NAME` | `ASSISTANT_NAME` (default `Jarvis`) is the main assistant's name. `serious` makes it calm and businesslike; `mascot` makes it a playful mascot that talks about itself by name ("Jarvis finished it! What's next?"). Task reports are retold in the same style when `ANNOUNCE_SUMMARIZE=true`. |
| `INTRO_TEXT` / `WORKER_INTRO_TEXT` | How the assistant and a worker introduce themselves, with `{name}` and `{project}`. Empty uses the built-in Russian or English phrase. |
| `WORKER_TTS_ENGINE` / `WORKER_TTS_VOICE` / `WORKER_PIPER_VOICE` / `WORKER_TTS_SPEED` | The workers' engine (empty = `TTS_ENGINE`), their voice for each engine, and its speed (empty = `TTS_SPEED`). |
| `CALLBACK_MIN_SECONDS` | Hang up mid-task: a result that comes within this many seconds is sent as a text message, a later one gets a callback. |
| `POWER_ACTION_RULES` / `POWER_ACTION_DELAY` | Voice confirmation and a delay for shutdown, restart and sleep. Set `POWER_ACTION_RULES=false` to turn the rules off. |
| `CLAUDE_MODEL` | Model for voice turns, e.g. `sonnet` for faster replies. Empty uses the Claude Code default. |
| `VAD_THRESHOLD` | Raise it if background noise triggers replies, lower it if you aren't heard. |

## Two voices: Jarvis and the project workers

There are two kinds of speakers:

| Who | Introduces itself as | Voice |
|---|---|---|
| The main assistant, who runs all the workers (`ASSISTANT_NAME`) | "This is Jarvis." | `TTS_VOICE` / `PIPER_VOICE` |
| A project worker (no name) | "This is the worker of project *shop*." | `WORKER_TTS_VOICE` / `WORKER_PIPER_VOICE` |

A Russian setup: a clear online voice for the assistant and a local one for the workers.

```ini
ASSISTANT_NAME=Джарвис
VOICE_PERSONA=serious
INTRO_TEXT=Говорит {name}.
WORKER_INTRO_TEXT=Говорит работник проекта {project}.

TTS_ENGINE=edge
TTS_VOICE=fr-FR-RemyMultilingualNeural   # low male multilingual voice, speaks Russian (setup.py's choice)
PIPER_VOICE=ru_RU-denis-medium           # used if the online service fails
TTS_SPEED=1.15

WORKER_TTS_ENGINE=piper                  # empty = TTS_ENGINE
WORKER_PIPER_VOICE=ru_RU-dmitri-medium
WORKER_TTS_SPEED=0.85
```

The native Russian online voice, `ru-RU-DmitryNeural`, is also very clear, but the service may stop answering for it
from some networks. Then you only hear the Piper fallback, so test it first. Keep `PIPER_VOICE` different from
`WORKER_PIPER_VOICE`, or the two sound the same while the online service is down.

**The friend (Zyablik).** A third, very cheap character for chatting and crazy ideas. Say "connect me to Zyablik"
(«свяжи меня с Зябликом», «переключи на Зяблика»; misheard spellings like "за блик" or "яблика" work too) and
"bring back Jarvis" («верни Джарвиса»). He runs on Haiku with no tools, no settings, no MCP, no memory files and
no history of Jarvis: about 0.9k tokens of fixed context per turn instead of about 11k, and one-to-two sentence
answers. His chat restarts small (keeping only the last three exchanges) once it passes `FRIEND_CLEAR_TOKENS`,
and ends with the call. His voice is set by the `FRIEND_*` settings below. Ask "formulate an idea for Jarvis" («сформулируй идею для Джарвиса») and he states it in a sentence
or two; it is saved and Jarvis gets it as a note in his next turn, even if you hang up in between.

| Setting | Meaning |
|---|---|
| `FRIEND_NAME` | His name (default Зяблик / Finch). |
| `FRIEND_MODEL` | `haiku` by default. |
| `FRIEND_PROMPT` | Replace his system prompt (keep it tiny). |
| `FRIEND_TTS_ENGINE` / `FRIEND_TTS_VOICE` / `FRIEND_PIPER_VOICE` / `FRIEND_TTS_SPEED` / `FRIEND_PITCH` | His voice. Default: edge-tts (`ru-RU-DmitryNeural` in Russian, `en-US-GuyNeural` otherwise) at normal speed and pitch; in Russian the offline fallback is Piper `ru_RU-ruslan-medium`. `FRIEND_PITCH` above 1 raises the Piper voice. |
| `FRIEND_CLEAR_TOKENS` | Restart his chat past this size (default 3500, 0 = never). |

**Who calls.** Reminders, watches, low disk space, plan limits, power outages and Stop-hook reports come from Jarvis.
A finished worker's report comes from that worker, in the workers' voice. When you call, Jarvis answers. Every call
begins with the introduction.

**Talking to a worker directly** (orchestrator mode). Say "switch me to the worker of project *shop*" (in Russian,
«переключи меня на работника проекта shop»), and "back to Jarvis" («верни Джарвиса»). The assistant recognises these
phrases itself, so switching is instant and costs no tokens. If you word it differently, Claude runs
`scripts/switch.py` and the call switches after its reply.

- The worker's conversation is the saved one in the project folder: that of its latest worker, or else the folder's
  most recent Claude conversation. A later `agents.py tell` continues with what you said on the phone.
- It uses `ORCH_WORKER_MODEL`, or `CLAUDE_MODEL` if that is empty.
- A worker that is busy with a task doesn't get a second, parallel conversation. Jarvis says so, and you can dictate a
  message that Jarvis passes on with `tell`.
- A direct conversation counts towards `ORCH_MAX_WORKERS`, and no background worker can start in that project while
  it lasts.
- **Who answers next:** after a worker's report call, that worker stays on the line until you ask for Jarvis. It says
  so. If it can't (it is busy again, or all slots are taken), Jarvis says that he takes over. Every new call you make
  starts with Jarvis.
- If someone else has news during a call (a reminder, another worker's report), they introduce themselves in their own
  voice, and then you hear who is still on the line. That doesn't switch the conversation.

## Power-outage warnings

Set `OUTAGE_PROVIDER` and `OUTAGE_GROUP` in `.env`:

```ini
OUTAGE_PROVIDER=oblenergo_cv   # the only built-in provider: https://oblenergo.cv.ua/shutdowns/
OUTAGE_GROUP=1                 # your group number on that schedule
OUTAGE_WARN_MINUTES=5
```

The schedule is re-read every `OUTAGE_POLL_MINUTES`, and changes appear in the log. Times are your computer's local
time.

- `OUTAGE_WARN_MINUTES` before an outage, the assistant pauses any Claude task started from a call. This uses Claude
  Code's interrupt, which keeps the conversation, so "carry on" resumes it.
- It then calls you and plays `OUTAGE_WARNING_TEXT`. If you're already on a call, it cuts in straight away.
- Claude knows why it called, so "save everything" or "shut the computer down" just works. Power actions still need
  your spoken "yes" and run with a delay.

The pause only covers work started through the assistant. A Claude session you're running yourself in an IDE or
terminal is a separate process and is not paused.

**Other utilities:** a provider is a single function that turns the page's HTML into a list of outages. See
`parse_oblenergo_cv` in [`assistant/outages.py`](assistant/outages.py) and add yours to `PROVIDERS`. PRs welcome.

## Reminders and watchdog

Just ask during a call. Claude knows these commands and runs them itself. You can also use them directly:

```bash
python scripts/remind.py add --in 90m "call mom"        # or --at 21:00 / --at "2026-12-01 09:30"
python scripts/remind.py list | remove ID
python scripts/watch.py process blender "the render"     # call when the process exits (name or PID)
python scripts/watch.py file D:/Downloads/movie.mkv "the movie"   # call when the download is complete
python scripts/watch.py list | remove ID
```

Reminders and watches are stored in `data/` (git-ignored), so they survive restarts. A reminder that came due while
the computer was off is delivered as soon as the assistant starts again. If you don't pick up, the reminder arrives as
a Telegram message. Low disk space is checked every 5 minutes (`DISK_MIN_FREE_GB`).

## Claude plan limits

The same numbers as `/usage` in Claude Code: the 5-hour window and the weekly limit, how much is used and left, and
when each resets. Ask during a call, or run:

```bash
python scripts/usage.py five-hour
python scripts/usage.py week
python scripts/usage.py all
```

The text is in Russian when `WHISPER_LANGUAGE=ru`, otherwise in English. The watchdog checks the limits every
5 minutes, every 2 minutes within 25 points of the threshold, and every minute within 10 points.
When either one reaches `USAGE_WARN_PERCENT` (default `90`, i.e. 10% left; `0` turns it off), the assistant acts by
itself, without a model call:

1. It pauses every running project worker, including one still finishing a phone request after you hung up.
   A worker you are talking to on the current call, and Jarvis's own tasks, are not paused.
2. It calls you: which limit is nearly used up, how much is left, when it resets and what was paused. While some limit
   is left, you can ask for something else, such as shutting down the computer.

This happens once per limit window. Nothing resumes by itself: ask Jarvis to continue, or run
`python scripts/agents.py tell ID "continue"`, and the worker goes on in the same conversation.

`USAGE_SOURCE` chooses where the numbers come from. It needs Claude Code logged in with a Claude subscription.

- `cli` (default for new installations): the assistant runs `claude -p /usage`, a local command with no model call,
  and reads its output. Answers are cached for a minute in `data/usage_cache.json`.
- `api` (what installations without the setting keep): the assistant reads Claude Code's OAuth token from
  `~/.claude/.credentials.json` (the keychain on a Mac) and asks the usage endpoint, falling back to the command.
  Anthropic's [terms](https://code.claude.com/docs/en/legal-and-compliance) don't allow third-party tools to use that
  token, so prefer `cli`.

## Telegram messages and files from scripts

Anything that's better read than heard (a test report, a log, a link) can be sent to you in Telegram. Voice Claude, the
orchestrator and workers know this command. You can use it from your own scripts too:

```bash
python scripts/notify.py text "Tests passed: 42/42"
python scripts/notify.py text - < long_log.txt                 # from stdin; long text is split into several messages
python scripts/notify.py file TEST_REPORT.md "Test report"      # sent as a document
python scripts/notify.py list | remove ID
```

The Telegram session belongs to the running assistant, so the script only queues the message in `data/outbox.json`
(files are copied to `data/outbox/`), and the assistant sends it within seconds. If the assistant isn't running, the
message is sent when it starts.

## Orchestrator mode

The Claude you talk to can act as a dispatcher. It keeps a light conversation about your projects and priorities,
and hands the actual work to **workers**: background Claude Code agents, one per project, each with its own context.

```ini
ORCHESTRATOR=true
CLAUDE_WORKDIR=orchestrator   # its own folder and conversation (see orchestrator/CLAUDE.md)
```

Register your projects under short names you can say out loud (with the command below; in full mode also by voice:
"add the project *shop* in D:/code/shop"), then just talk: "in *shop*, fix the checkout bug", "how is *shop* going?", "tell it to also update the docs",
"stop it". When a worker finishes, the assistant calls you with its summary.

Under the hood, Claude uses [`scripts/agents.py`](scripts/agents.py). You can run it yourself too:

```bash
python scripts/agents.py project-add shop D:/code/shop "online shop"
python scripts/agents.py start shop "fix the checkout bug"
python scripts/agents.py start shop --continue "..."   # continue that project's latest conversation
python scripts/agents.py status | log ID | tell ID "..." | stop ID
```

- Workers get a self-contained task from the orchestrator. They don't hear the call.
- Only registered projects can be used. At most one worker runs per project, and at most `ORCH_MAX_WORKERS` in total.
- `tell` on a running worker queues the message until its current step ends. On a finished worker, it continues the
  same conversation.
- Logs are in `data/workers/`. The orchestrator keeps its own notes in `orchestrator/notes.md`, which is git-ignored.
- What workers may do follows [Permissions](#permissions). In restricted mode they can't run tests or commit unless
  you add rules to `CLAUDE_ALLOWED_TOOLS`.

## Where the conversation lives

Voice turns use `claude --continue`, so they join the **most recent Claude Code conversation in `CLAUDE_WORKDIR`**.
Usually that's the one you last had open in your IDE or terminal. The transcript is a JSONL file in
`~/.claude/projects/<folder-name-with-dashes>/<session-id>.jsonl`. To open it, run `claude --continue` (or
`claude --resume` to pick from a list) in that folder. In the IDE extension, choose it from past conversations; reopen
it to see turns added during a call. `logs/assistant.log` also keeps a readable log of every call.

To keep calls separate from your IDE work, point `CLAUDE_WORKDIR` at a different folder.

## Clearing the context

The voice conversation grows with every call, and each turn sends its whole history again. Say "clear the context" or
"start with a clean slate". Claude first saves what matters to `notes.md` in `CLAUDE_WORKDIR`
(`orchestrator/notes.md` in orchestrator mode), then runs:

```bash
python scripts/context.py clear     # also: status, cancel (before it is applied)
```

- The assistant applies it after the current reply. The next turn, in this call or a later one, starts a new
  conversation **without** `--continue`. After that, `--continue` follows the new conversation.
- If you hang up right away, the request stays in `data/context.json` until the new conversation has completed its
  first turn, even across restarts.
- If a task from an earlier call is still running in the old conversation, the new one is resumed by its id
  (`--resume`), so `--continue` can't jump back to the old one. This lasts until the first turn after that task ends.
- Nothing is deleted. Old transcripts stay (open one with `claude --resume`), and so do `notes.md`, `CLAUDE.md`,
  Claude Code's own memory, reminders, watches, projects and workers.

## Security and privacy

Read [SECURITY.md](SECURITY.md). In short:

- A file in `sessions/` is a full login to the userbot account. Never share or commit it, or `.env`.
- Only calls from `OWNER_ID` are answered; protect that account with two-step verification.
- What leaves your computer: your words (transcribed locally) and the files Claude reads go to Anthropic; the text
  to be spoken goes to Microsoft's online voice service unless `TTS_ENGINE` (and the worker and friend engines) is
  `piper`; the call and messages go through Telegram.
- `logs/assistant.log` keeps a readable transcript of every call. It is not rotated; delete it when you like.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `Missing settings in .env` or `Session ... not found` | Run `python setup.py`. |
| `Port 47823 is busy` | The assistant is already running (perhaps through autostart). |
| The userbot can't call you | Telegram *Privacy → Calls* of your main account must allow it; add the userbot to your contacts. |
| `claude` is not found | Set `CLAUDE_BIN` in `.env` to the full path of the executable. |
| Error about `ffmpeg` | Install FFmpeg and open a new terminal. |
| Claude says it isn't allowed to do something | Restricted mode; see [Permissions](#permissions). |
| The voice changes or sounds robotic | The online voice service failed and Piper took over for a few minutes. |
| It reacts to noise, or doesn't hear you | Adjust `VAD_THRESHOLD`. |

Logs: `logs/assistant.log`, `logs/service.log` (autostart), `logs/hook.log`.

## Updating and removing

Update: `git pull`, `pip install -r requirements.lock.txt` (or `requirements.txt`), then
`python scripts/autostart.py restart` or restart the program.

Remove: `python scripts/autostart.py uninstall`, `python scripts/projects.py hook-uninstall` (if you used
`projects.py add`), end the userbot's session in Telegram (*Settings → Devices*), then delete the folder.
`projects.py` keeps a backup of your global Claude settings in `~/.claude/settings.json.bak-tg-claude-assistant`.

## Project layout

```
assistant/
  app.py            Telegram client, call routing, IPC server
  call_session.py   one live call: VAD → STT → Claude → TTS
  claude_bridge.py  claude -p --continue wrapper
  context.py        "clear the context" state
  personas.py       who is speaking, introductions, "switch me to ..." phrases
  roster.py         projects, workers and direct phone conversations
  stt.py / tts.py   faster-whisper / edge-tts or Piper, two voices
  config.py         settings from .env, permissions, prompts
hooks/stop_call.py  Claude Code Stop hook
scripts/            what Claude (and you) run: reminders, watches, workers, messages, limits
setup.py            interactive setup wizard
tests/              pytest suite, see CONTRIBUTING.md
```

## Tech

[Kurigram](https://github.com/KurimuzonAkuma/pyrogram) (maintained Pyrogram fork) ·
[py-tgcalls](https://github.com/pytgcalls/pytgcalls) ·
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) ·
[edge-tts](https://github.com/rany2/edge-tts)

## License

The code in this repository is [MIT](LICENSE). It installs third-party software under other licenses, among them:

- [piper-tts](https://github.com/OHF-Voice/piper1-gpl): **GPL-3.0-or-later**. It is loaded into the program, so if you
  redistribute a bundle (installer, executable, container image) that includes it, the GPL's terms apply to that
  bundle.
- Kurigram, py-tgcalls, ntgcalls, edge-tts, TgCrypto: LGPL.
- Piper voices are downloaded on first use and have their own dataset licenses: `ru_RU-denis` and `ru_RU-dmitri` are
  CC0; `ru_RU-ruslan` and `en_US-ryan` are CC BY-NC-SA (non-commercial). Check the model card of any other voice.
- edge-tts uses a Microsoft online service unofficially; it can stop working at any time.

Using this also means following [Telegram's API terms](https://core.telegram.org/api/terms) and
[Anthropic's terms](https://code.claude.com/docs/en/legal-and-compliance).
