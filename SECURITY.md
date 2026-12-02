# Security

## What you are trusting

A phone call from `OWNER_ID` is turned into instructions for Claude Code on your computer.

- **Your main Telegram account is the key.** Anyone who gets it (stolen unlocked phone, hijacked session, SIM swap)
  can give those instructions. Turn on two-step verification and review *Settings → Devices*. There is no spoken
  password.
- **Full mode (`CLAUDE_PERMISSIONS=full`) is unrestricted code execution** under your user, for the voice
  conversation and for every worker. Speech recognition can mishear. Text Claude reads (web pages, repositories,
  logs) can contain instructions meant to mislead it. "Ask before shutting down" is only a prompt.
- **Restricted mode is not a sandbox.** It relies on Claude Code's permission system. Claude Code may run commands it
  considers read-only, your own Claude Code settings may allow more, and anything you add to `CLAUDE_ALLOWED_TOOLS`
  (a test runner, a package manager) can usually run arbitrary code.
- For real isolation run the assistant under a separate user account or in a virtual machine.

## Secrets

- `sessions/*.session` is a full login to the userbot account. `.env` holds `API_HASH` and `IPC_TOKEN`. Both are
  git-ignored. Neither is encrypted.
- Telegram settings and the IPC token are removed from the environment of `claude` processes.
- If a session leaks, end it in Telegram (*Settings → Devices*) and run `setup.py` again.

## Network and data

- The local control port listens on `127.0.0.1` only and requires `IPC_TOKEN`. Keep `IPC_HOST` at that value.
- Transcripts of calls are in `logs/`, worker output in `data/workers/`.
- Text to be spoken is sent to Microsoft's voice service unless all voices use Piper.

## Reporting a problem

Please don't put exploit details or secrets in a public issue. Use GitHub's private vulnerability reporting
(*Security* tab) if it is enabled; otherwise open an issue that only asks for a private contact.
