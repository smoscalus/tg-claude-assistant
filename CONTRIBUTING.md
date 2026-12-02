# Developer notes

## Setup

```bash
python -m venv .venv          # then activate it
pip install -r requirements.lock.txt -r requirements-dev.txt    # Windows, Python 3.12
python -m pytest
```

Tests need no Telegram account, no Claude login and no network. `tests/conftest.py` hides your `.env`, points
`data/` at a temporary folder and keeps them from talking to a running assistant. The Piper pitch test is skipped
unless the Russian voice has already been downloaded.

## Working on a machine where the assistant is running

The running copy executes its own folder, and its scripts and workers load code from disk at any moment. Develop in
a second folder instead of switching branches there:

```bash
git worktree add -b my-change ../tg-claude-assistant-dev
```

A second folder has no `.env` or session. Don't copy the session to run both at once. If you give it an `.env`,
use another `IPC_PORT`.

## How it fits together

- `python -m assistant` (`assistant/app.py`) owns the Telegram session, the models and the local IPC port.
- A call is a `CallSession` (`call_session.py`): voice activity detection, Whisper, a `ClaudeSession`
  (`claude_bridge.py`, one `claude -p` process in stream-json mode), then TTS sentence by sentence.
- Claude acts through the programs in `scripts/`. They exchange state through JSON files in `data/` (`store.py`)
  and notify the assistant over IPC (`ipc.py`).
- Workers are separate processes (`assistant/worker.py`).

## Rules

- Anything that starts `claude` with tools must use `permission_args()` and `child_env()` from `config.py`.
- A new script that Claude should run in restricted mode goes into `ASSISTANT_SCRIPTS`. It must not let Claude
  execute arbitrary commands or change the assistant's own files.
- A new setting goes into `config.py`, `.env.example` and the README. If its safe value differs from how existing
  installations behave, a missing line keeps the old behaviour and the template gets the safe value (see
  `CLAUDE_PERMISSIONS` and `setup.load_settings`).
- Prompts are sent with every turn: keep them short (a test limits their size).
- No personal data, tokens, phone numbers or machine-specific paths in the repository.
- Add a new power-outage source as a parser in `assistant/outages.py` and register it in `PROVIDERS`.
