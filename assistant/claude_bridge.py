"""Bridge to Claude Code.

During a call we keep ONE `claude -p --continue` process alive in stream-json
mode and feed it each spoken turn. That avoids paying the CLI start-up cost
(several seconds) on every phrase, and lets us speak the reply sentence by
sentence while Claude is still writing it. After "clear the context"
(see context.py) the next process starts a new conversation instead.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import re
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from . import context
from .config import ASSISTANT_SCRIPTS, WORKER_SCRIPTS, Config, child_env, permission_args

log = logging.getLogger(__name__)

# End of a sentence: punctuation followed by whitespace.
_SENTENCE_END = re.compile(r"[.!?…]+[\"»)]*\s+")
_MIN_SENTENCE = 15  # don't send tiny fragments ("Да.") to TTS on their own


COMPACT_PROMPT = (
    "[System, not the user] The conversation is getting long. Update notes.md in your folder with everything "
    "you will need later (plans, priorities, decisions, preferences, promises, what workers are doing), "
    "merged with the useful old notes, compact, under about 4000 characters. Then run the context clear "
    "command. Reply with just OK."
)


def _env(lite: bool = False) -> dict[str, str]:
    if lite:  # no memory files, no CLAUDE.md, no thinking: nothing but the prompt and the chat
        return child_env(CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", CLAUDE_CODE_DISABLE_CLAUDE_MDS="1",
                         MAX_THINKING_TOKENS="0")
    return child_env()


class ClaudeSession:
    """A persistent Claude Code conversation for the duration of one call."""

    # Sessions with a running process; after a hang-up there can be more than one.
    _live: set[ClaudeSession] = set()

    def __init__(self, cfg: Config, *, workdir: str | None = None, prompt: str | None = None,
                 model: str | None = None, worker: bool = False, session_id: str | None = None,
                 on_session_id: Callable[[str], None] | None = None, lite: bool = False):
        """By default: the orchestrator's conversation. With `worker=True`: a direct
        conversation with a project worker, resumed by `session_id` (or the latest
        one in `workdir`), which "clear the context" doesn't touch."""
        self.cfg = cfg
        self.lite = lite  # the friend: no tools, no settings, own throwaway folder (see _lite_args)
        self.recent: collections.deque[tuple[str, str]] = collections.deque(maxlen=3)  # lite: last exchanges
        self.workdir = workdir or str(cfg.claude_workdir)
        self.prompt = cfg.voice_prompt if prompt is None else prompt
        self.model = cfg.claude_model if model is None else model
        self.worker = worker
        self.session_id = session_id
        self.on_session_id = on_session_id
        self.proc: asyncio.subprocess.Process | None = None
        self._stderr: collections.deque[str] = collections.deque(maxlen=50)
        self._no_conversation = False  # there is nothing to --continue or --resume
        self._clear_id: str | None = None  # clear request in force when the process started
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._interrupts = 0
        self.interrupted = False  # the last turn was paused by interrupt()
        self._fresh = True  # lite: the process has no memory of the chat yet
        self._asked = ""
        self.context_tokens = 0  # size of the conversation at the last model call
        self._compacting = False

    def _lite_args(self) -> list[str]:
        """The cheapest possible conversation: ~0.9k tokens of fixed context instead of ~11k."""
        return ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--system-prompt", self.prompt, "--model", self.model,
                "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
                "--no-session-persistence"]

    def _args(self) -> list[str]:
        if self.lite:
            return self._lite_args()
        args = [
            "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            *(permission_args(self.cfg, self.workdir, WORKER_SCRIPTS) if self.worker
              else permission_args(self.cfg, scripts=ASSISTANT_SCRIPTS)),
            "--append-system-prompt", self.prompt,
        ]
        if self.model:
            args += ["--model", self.model]
        if not self.worker and self.cfg.lean_orchestrator:
            # The orchestrator only needs the shell and the notes file. Without the other tools,
            # MCP connectors and skills the fixed part of every request shrinks from ~27k to ~9k tokens.
            args += ["--tools", "Bash,Read,Write,Edit", "--strict-mcp-config", "--disable-slash-commands"]
        if self.worker:
            if self._no_conversation:
                return args
            return args + (["--resume", self.session_id] if self.session_id else ["--continue"])
        state = context.get()
        self._clear_id = state["id"] if state else None
        if self._no_conversation:
            pass
        elif not state:
            args.append("--continue")
        elif state.get("session_id"):
            args += ["--resume", state["session_id"]]
        # else: a clear was requested, so start a new conversation
        return args

    def _outdated(self) -> bool:
        """Was a clear requested after this process started?"""
        if self.worker or self.lite:
            return False
        state = context.get()
        return state is not None and state["id"] != self._clear_id

    def _after_turn(self, session_id: str | None) -> bool:
        """Record clear progress. True if this process must not take more turns."""
        self._no_conversation = False
        if self.lite:
            return False
        if self.worker:
            if session_id:
                self.session_id = session_id
                if self.on_session_id:
                    self.on_session_id(session_id)
            return False
        state = context.get()
        if not state:
            return False
        if state["id"] != self._clear_id:
            return True  # asked to clear during this turn
        if session_id:
            old_alive = any(
                s is not self and not s.worker and s._clear_id != self._clear_id
                and s.proc and s.proc.returncode is None
                for s in self._live
            )
            context.started(state["id"], session_id, keep_pin=old_alive)
        return False

    async def start(self) -> None:
        async with self._start_lock:
            await self._start()

    async def _start(self) -> None:
        if self.proc and self.proc.returncode is None:
            return
        self._stderr.clear()
        if self.lite:
            Path(self.workdir).mkdir(parents=True, exist_ok=True)
        self.proc = await asyncio.create_subprocess_exec(
            self.cfg.claude_bin,
            *self._args(),
            cwd=self.workdir,
            env=_env(self.lite),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,  # stream-json lines can be large (tool results)
        )
        self._live.add(self)
        asyncio.create_task(self._drain_stderr(self.proc))
        log.debug("Claude process started (pid %s, clear request %s)", self.proc.pid, self._clear_id)

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        async for line in proc.stderr:
            self._stderr.append(line.decode("utf-8", "replace").rstrip())

    async def interrupt(self) -> bool:
        """Pause: stop the current turn at once, keeping the conversation.

        The in-flight stream() then finishes with what was said so far, and
        the next message (e.g. "continue") picks up from there.
        """
        proc = self.proc
        if not proc or proc.returncode is not None or not proc.stdin:
            return False
        self._interrupts += 1
        request = {"type": "control_request", "request_id": f"interrupt-{self._interrupts}",
                   "request": {"subtype": "interrupt"}}
        try:
            proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False
        self.interrupted = True
        log.info("Claude's current task paused")
        return True

    async def close(self) -> None:
        proc, self.proc = self.proc, None
        if not proc or proc.returncode is not None:
            self._live.discard(self)
            return
        try:
            proc.stdin.close()  # type: ignore[union-attr]
            await asyncio.wait_for(proc.wait(), timeout=10)
        except (asyncio.TimeoutError, OSError):
            proc.kill()
            await proc.wait()
        if self.proc is None:
            self._live.discard(self)

    async def stream(self, text: str) -> AsyncIterator[str]:
        """Send one user turn; yield the reply sentence by sentence."""
        async with self._lock:
            self._asked = text
            for attempt in range(2):
                if self.proc and self._outdated():
                    await self.close()  # cleared while idle, e.g. from a terminal
                await self.start()
                assert self.proc and self.proc.stdin and self.proc.stdout
                self.interrupted = False
                if self.lite and self._fresh and self.recent:
                    title, he, you = (("Недавний разговор", "он", "ты") if self.cfg.whisper_language == "ru"
                                      else ("Recent chat", "user", "you"))
                    text = (f"[{title}: " + " | ".join(f"{he}: {u} / {you}: {a}" for u, a in self.recent)
                            + "]\n" + text)
                self._fresh = False
                log.info("-> Claude: %s", text)
                message = {"type": "user", "message": {"role": "user", "content": text}}
                try:
                    self.proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                    await self.proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass  # the process died; handled below

                started, buf, spoken = time.monotonic(), "", []
                deadline = started + self.cfg.claude_timeout
                finished = False
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        await self.close()
                        raise asyncio.TimeoutError()
                    line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=remaining)
                    if not line:
                        break  # process exited
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type")
                    if kind == "stream_event":
                        ev = event.get("event", {})
                        if ev.get("type") == "message_start":
                            u = ev.get("message", {}).get("usage") or {}
                            self.context_tokens = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                                                   + u.get("cache_creation_input_tokens", 0))
                        if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                            buf += ev["delta"].get("text", "")
                            while (cut := self._sentence_cut(buf)) is not None:
                                sentence, buf = buf[:cut].strip(), buf[cut:]
                                if not spoken:
                                    log.info("First words after %.1fs", time.monotonic() - started)
                                spoken.append(sentence)
                                yield sentence
                        elif ev.get("type") == "content_block_stop" and buf.strip():
                            # A text block ended (e.g. before a tool call): say it now.
                            spoken.append(buf.strip())
                            yield buf.strip()
                            buf = ""
                    elif kind == "result":
                        if buf.strip():
                            spoken.append(buf.strip())
                            yield buf.strip()
                        if self.interrupted:
                            log.info("Claude's turn ended by the pause")
                        elif event.get("is_error"):
                            log.error("Claude reported an error: %s", event.get("result"))
                        log.info("<- Claude (%.1fs): %s", time.monotonic() - started, " ".join(spoken))
                        if self._after_turn(event.get("session_id")):
                            log.info("Context cleared: the next turn starts a new conversation")
                            await self.close()
                        finished = True
                        break
                if finished:
                    if self.lite:
                        await self._lite_housekeeping(" ".join(spoken))
                    else:
                        self._maybe_compact()
                    return

                # The process ended without a result.
                await self.proc.wait()
                err = "\n".join(self._stderr)
                self.proc = None
                if attempt == 0 and not spoken and "no conversation" in err.lower():
                    log.info("No conversation to continue yet; starting a new one")
                    self._no_conversation = True
                    self.session_id = None
                    continue
                if attempt == 0 and not spoken:
                    log.warning("Claude process exited (%s); restarting", err[-300:] or "no output")
                    continue
                raise RuntimeError(err[-300:] or "Claude exited unexpectedly")

    async def _lite_housekeeping(self, reply: str) -> None:
        """Remember the last exchanges; when the chat grows, drop the process so it starts small again."""
        self.recent.append((self._asked[:150], reply[:200]))
        limit = self.cfg.friend_clear_tokens
        if limit > 0 and self.context_tokens > limit:
            log.info("Friend's chat is %d tokens: starting over with the last exchanges", self.context_tokens)
            await self.close()
            self._fresh = True

    def _maybe_compact(self) -> None:
        """A long conversation makes every later turn dearer: past the limit, save notes and start over."""
        limit = self.cfg.auto_clear_tokens
        if (self.worker or self._compacting or limit <= 0 or self.context_tokens < limit
                or context.get() is not None):
            return
        self._compacting = True
        log.info("Conversation is %d tokens: saving notes and starting a new one", self.context_tokens)

        async def run() -> None:
            try:
                async for _ in self.stream(COMPACT_PROMPT):
                    pass  # silent: nothing of this is spoken
            except Exception as e:  # noqa: BLE001
                log.warning("Automatic context clear failed: %s", e)
            finally:
                self._compacting = False

        asyncio.create_task(run())

    @staticmethod
    def _sentence_cut(buf: str) -> int | None:
        for m in _SENTENCE_END.finditer(buf):
            if m.end() >= _MIN_SENTENCE:
                return m.end()
        return None


async def summarize_for_speech(cfg: Config, text: str, worker: bool = False) -> str:
    """Condense a task report for reading aloud.

    Runs in a throwaway directory without --continue so it never becomes the
    "most recent conversation" of the real working directory.
    """
    style = ""
    name = cfg.assistant_name
    if worker:
        style = (" Speak in the first person as the project worker who did the task: calm and businesslike, "
                 "without giving yourself a name and without greeting or introducing yourself.")
    elif cfg.persona == "mascot":
        style = (
            f" Speak as {name}, a cheerful mascot: talk about yourself in the third person "
            f"by name (e.g. \"{name} finished ...!\"), playful and warm, simple everyday words "
            "instead of jargon, but keep every fact accurate. You may end with a short question "
            "about what to do next."
        )
    elif cfg.persona == "serious":
        style = (f" Speak as {name}: calm, confident and businesslike, no jokes, without greeting "
                 "or introducing yourself.")
    prompt = (
        "Rewrite the following report of a finished coding task as a short "
        "spoken summary of two or three sentences, in the same language as "
        "the report. Plain text only, no markdown, no paths, no code." + style + "\n\n" + text
    )
    with tempfile.TemporaryDirectory(prefix="tgca_") as tmp:
        proc = await asyncio.create_subprocess_exec(
            cfg.claude_bin, "-p", "--model", "haiku", "--output-format", "text",
            cwd=tmp, env=_env(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=120)
        except asyncio.TimeoutError:
            proc.kill()
            return text
    result = out.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not result:
        log.warning("Summarization failed (%s), reading the original text", err.decode("utf-8", "replace")[-200:])
        return text
    return result
