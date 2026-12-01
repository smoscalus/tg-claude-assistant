"""One live 1:1 voice call: listen -> transcribe -> Claude -> speak."""

from __future__ import annotations

import asyncio
import collections
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from pytgcalls.exceptions import CallBusy, CallDeclined, NotInCallError, TimedOutAnswer
from pytgcalls.types import CallConfig, MediaStream, RecordStream
from pytgcalls.types.raw import AudioParameters

from . import personas, roster, store
from .claude_bridge import ClaudeSession
from .config import direct_worker_prompt
from .tts import clean_for_speech

if TYPE_CHECKING:
    from .app import Assistant

log = logging.getLogger(__name__)

CALL_RATE = 48000      # PCM rate we request from / send to the call
WHISPER_RATE = 16000
MAX_UTTERANCE_S = 30.0
PREROLL_S = 0.3


def audio_params() -> AudioParameters:
    return AudioParameters(CALL_RATE, 1)


def to_whisper(pcm: np.ndarray) -> np.ndarray:
    """int16 mono 48 kHz -> float32 mono 16 kHz."""
    x = pcm.astype(np.float32) / 32768.0
    x = x[: len(x) - len(x) % 3]
    return x.reshape(-1, 3).mean(axis=1)


@dataclass
class DirectWorker:
    """A project worker the owner is talking to."""

    project: str
    line_id: str            # its reservation in roster.voice_lines()
    worker_id: str | None   # the background worker whose conversation this is
    claude: ClaudeSession
    last: str = ""          # the latest exchange, to brief the orchestrator


class CallSession:
    """Every call starts with the orchestrator, except when a worker calls to
    report: then that worker answers until the owner asks for someone else.

    A "speaker" is None for the orchestrator, or a project name for its worker.
    """

    def __init__(self, app: "Assistant", chat_id: int, outgoing: bool, first_text: str | None,
                 context: str | None = None, caller: str | None = None, caller_id: str | None = None,
                 main_note: str | None = None):
        self.app = app
        self.cfg = app.cfg
        self.chat_id = chat_id
        self.outgoing = outgoing
        self.first_text = first_text  # said right after the introduction
        self.caller = caller          # the project whose worker is calling to report
        self.caller_id = caller_id
        # Background note for whoever answers next, prepended to the owner's next
        # phrase (e.g. "you called to warn about a power outage at 17:30").
        self.context = context
        self.main_note = main_note    # the same, but only for the orchestrator
        self._drop_reply = False  # stop speaking the current reply (urgent message)

        self.queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
        self.play_done = asyncio.Event()
        self.listening = False
        self.closed = False
        self.task: asyncio.Task | None = None
        self.main = ClaudeSession(app.cfg)
        self.worker: DirectWorker | None = None
        self.friend: ClaudeSession | None = None  # the friend's chat, kept for the whole call
        self.on_friend = False                    # the friend is on the line now
        self.pending_switch: str | None = None  # asked for during a turn; "" = the orchestrator
        self.connected = False
        self.busy = False          # a Claude turn is in progress
        self.ended_at = 0.0
        self.connect_error: Exception | None = None

        # VAD state
        self._preroll: collections.deque[np.ndarray] = collections.deque()
        self._preroll_len = 0
        self._chunks: list[np.ndarray] = []
        self._in_speech = False
        self._speech_s = 0.0
        self._silence_s = 0.0
        self._total_s = 0.0

    @property
    def claude(self) -> ClaudeSession:
        """The conversation that answers the owner now."""
        if self.on_friend and self.friend:
            return self.friend
        return self.worker.claude if self.worker else self.main

    @property
    def speaker(self) -> str | None:
        if self.on_friend:
            return personas.FRIEND
        return self.worker.project if self.worker else None

    # ------------------------------------------------------------------ audio in
    def feed(self, data: bytes) -> None:
        """Called for every incoming PCM frame (s16le, mono, 48 kHz)."""
        if not self.listening or self.closed or not data:
            return
        pcm = np.frombuffer(data, dtype=np.int16)
        dur = len(pcm) / CALL_RATE
        rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2))) if len(pcm) else 0.0
        voiced = rms >= self.cfg.vad_threshold

        if not self._in_speech:
            self._preroll.append(pcm)
            self._preroll_len += len(pcm)
            while self._preroll_len > PREROLL_S * CALL_RATE:
                self._preroll_len -= len(self._preroll.popleft())
            if voiced:
                self._in_speech = True
                self._chunks = list(self._preroll)
                self._speech_s = dur
                self._silence_s = 0.0
                self._total_s = self._preroll_len / CALL_RATE
            return

        self._chunks.append(pcm)
        self._total_s += dur
        if voiced:
            self._speech_s += dur
            self._silence_s = 0.0
        else:
            self._silence_s += dur

        if self._silence_s >= self.cfg.vad_end_silence or self._total_s >= MAX_UTTERANCE_S:
            if self._speech_s >= self.cfg.vad_min_speech:
                self.queue.put_nowait(("audio", np.concatenate(self._chunks)))
            self._reset_vad()

    def _reset_vad(self) -> None:
        self._preroll.clear()
        self._preroll_len = 0
        self._chunks = []
        self._in_speech = False
        self._speech_s = self._silence_s = self._total_s = 0.0

    # ----------------------------------------------------------------- audio out
    async def _play_file(self, path: Path, text_len: int) -> None:
        try:
            if self.closed:
                return
            self.play_done.clear()
            await self.app.calls.play(
                self.chat_id,
                MediaStream(path, audio_params(), video_flags=MediaStream.Flags.IGNORE),
            )
            # Safety timeout in case the stream-end event never arrives.
            await asyncio.wait_for(self.play_done.wait(), timeout=30 + text_len * 0.15)
        except asyncio.TimeoutError:
            log.warning("Playback end not reported; continuing")
        finally:
            await asyncio.sleep(0.15)  # let the tail of the audio leave the line
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _synthesize(self, text: str, speaker: str | None):
        return self.app.tts.synthesize(text, worker=speaker not in (None, personas.FRIEND),
                                       friend=speaker == personas.FRIEND)

    async def speak(self, text: str, speaker: str | None = None) -> None:
        """Say `text` in the voice of `speaker`."""
        text = clean_for_speech(text)
        if not text or self.closed:
            return
        log.info("Speaking (%s): %s", speaker or self.cfg.assistant_name, text)
        await self._play_file(await self._synthesize(text, speaker), len(text))

    async def introduce(self, speaker: str | None, text: str) -> None:
        await self.speak(personas.introduced(self.cfg, speaker, text), speaker)

    # ------------------------------------------------------------ who answers
    def _open_worker(self, project: str, worker_id: str | None = None) -> tuple[str, dict | None]:
        """Connect the worker of `project`. Returns ("", None) or (reason, busy worker)."""
        info = roster.find_project(project)
        if not info:
            return "unknown", None
        line_id, reason, busy = roster.claim_line(info["name"], self.cfg.orch_max_workers)
        if not line_id:
            return reason, busy
        saved = next((w for w in roster.workers() if w["id"] == worker_id and w.get("session_id")), None)
        saved = saved or roster.latest_conversation(info["name"])
        saved_id = saved["id"] if saved else None

        def remember(session_id: str) -> None:
            # So that a later `agents.py tell` continues what was said on the phone.
            if saved_id:
                store.update(store.WORKERS, saved_id, session_id=session_id,
                             voice_used=datetime.now().isoformat(timespec="seconds"))

        claude = ClaudeSession(
            self.cfg, workdir=info["path"], worker=True,
            prompt=direct_worker_prompt(info["name"], self.cfg.worker_voice_prompt, self.cfg.assistant_name),
            model=self.cfg.orch_worker_model or self.cfg.claude_model,
            session_id=saved["session_id"] if saved else None, on_session_id=remember,
        )
        self.worker = DirectWorker(info["name"], line_id, saved_id, claude)
        return "", None

    async def _drop_worker(self) -> None:
        """Disconnect the direct worker and free its project."""
        worker, self.worker = self.worker, None
        if worker:
            try:
                await worker.claude.close()
            finally:
                roster.release_line(worker.line_id)

    def _add_main_note(self, note: str) -> None:
        self.main_note = f"{self.main_note}\n{note}" if self.main_note else note

    async def _leave_worker(self) -> None:
        worker = self.worker
        if not worker:
            return
        ident = f" (worker id {worker.worker_id})" if worker.worker_id else ""
        said = f" The last exchange there: {worker.last}" if worker.last else ""
        self._add_main_note(f"[Note: until now the user was talking directly to the worker of project "
                            f"{worker.project}{ident}; you did not hear it.{said}]")
        self.context = None  # it was meant for the worker
        await self._drop_worker()

    def _enter_friend(self) -> None:
        if not self.friend:
            self.friend = ClaudeSession(self.cfg, workdir=str(self.cfg.tmp_dir / "friend"), worker=True, lite=True,
                                        prompt=self.cfg.friend_prompt, model=self.cfg.friend_model)
        self.on_friend = True
        asyncio.create_task(self.friend.start())

    def _leave_friend(self) -> None:
        """Back from the friend: Jarvis learns that the chat happened (the ideas come from the store)."""
        if self.on_friend:
            self.on_friend = False
            self._add_main_note(f"[Note: until now the user was chatting with their friend {self.cfg.friend_name}, "
                                "a separate light assistant; you did not hear it. Don't comment unless asked.]")

    def _take_ideas(self) -> str | None:
        """Ideas the friend formulated for Jarvis, as a note (they are delivered once)."""
        ideas = store.load(store.IDEAS)
        if not ideas:
            return None
        store.replace(store.IDEAS, [])
        lines = "\n".join(f"- {i['text']}" for i in ideas)
        return (f"[Note: your user's friend {self.cfg.friend_name} formulated these ideas for you. Mention them "
                f"briefly, say you noted them, and act only if the user asks:\n{lines}]")

    def _remember_idea(self, reply: str) -> None:
        """Keep the friend's idea when it was asked for ("Идея для Джарвиса: ...")."""
        m = re.search(r"(?:идея|idea) (?:для|for) [^:\-—]{1,25}[:\-—]\s*(.+)", reply, re.I | re.S)
        if m:
            store.add(store.IDEAS, {"text": m[1].strip()[:600]})

    def _refusal(self, project: str, reason: str, busy: dict | None) -> str:
        """Brief the orchestrator on a failed switch; return what it should say."""
        extra = (f" If the user dictates a message for that worker, pass it on with agents.py tell {busy['id']}."
                 if busy else "")
        self._add_main_note(f"[Note: the user wanted to talk to the worker of project {project}, but the phone "
                            f"system could not connect it ({reason}) and told them so.{extra}]")
        return personas.phrase(self.cfg, reason, project)

    async def switch(self, target: str | None) -> None:
        """Hand the call to the worker of project `target`, or back to the orchestrator (None)."""
        log.info("Switching to %s", f"the worker of {target}" if target else self.cfg.assistant_name)
        listening = personas.phrase(self.cfg, "listening")
        if target == personas.FRIEND:
            if not self.on_friend:
                await self._leave_worker()
                self._enter_friend()
            await self.introduce(personas.FRIEND, personas.phrase(self.cfg, "friend_listening"))
            return
        self._leave_friend()
        if target is None:
            await self._leave_worker()
            await self.introduce(None, listening)
            return
        if self.worker and self.worker.project.lower() == target.lower():
            await self.introduce(self.speaker, listening)
            return
        await self._leave_worker()
        reason, busy = self._open_worker(target)
        if not reason:
            asyncio.create_task(self.worker.claude.start())
            await self.introduce(self.speaker, listening)
        elif reason == "unknown":  # removed meanwhile
            await self.introduce(None, listening)
        else:
            await self.introduce(None, self._refusal(target, reason, busy))

    def request_switch(self, target: str | None) -> None:
        """Switch after the current reply (scripts/switch.py)."""
        if self.busy:
            self.pending_switch = target or ""
        else:
            self.queue.put_nowait(("switch", target))

    async def _open_first(self) -> None:
        """Say who is calling or answering, then the reason for the call."""
        if not self.caller:
            await self.introduce(None, self.first_text or "")
            return
        report = self.first_text or ""
        reason, busy = self._open_worker(self.caller, self.caller_id)
        if not reason:
            self.context = "\n".join(filter(None, [
                self.context, "[Note: the phone system has just called the user and read them your latest report.]"]))
            asyncio.create_task(self.worker.claude.start())
            await self.introduce(self.caller, f"{report} {personas.phrase(self.cfg, 'report_hint')}")
            return
        await self.introduce(self.caller, report)
        self._add_main_note(f"[Note: you phoned on behalf of the worker of project {self.caller}, whose report "
                            f"was: \"{report[:600]}\"]")
        # That worker can't take questions: say who will.
        why = (personas.phrase(self.cfg, "listening") if reason == "unknown"
               else self._refusal(self.caller, reason, busy))
        await self.introduce(None, why)

    async def _speak_announcement(self, text: str, speaker: str | None) -> None:
        """An event during the call: the right voice says it, then we say who stays on the line."""
        if speaker == self.speaker:
            await self.speak(text, speaker)
            return
        await self.introduce(speaker, text)
        if speaker and self.on_friend:  # a worker reported: Jarvis hears of it when he is back
            self._add_main_note(f"[Note: during this call the worker of project {speaker} reported: \"{text[:600]}\"]")
        if self.on_friend:
            await self.speak(personas.phrase(self.cfg, "still_friend"), personas.FRIEND)
            return
        if self.speaker:
            await self.speak(personas.phrase(self.cfg, "still_worker", self.speaker), self.speaker)
            return
        self._add_main_note(f"[Note: during this call the worker of project {speaker} reported: \"{text[:600]}\"]")
        await self.speak(personas.phrase(self.cfg, "still_main"))

    async def respond(self, user_text: str) -> None:
        """Stream Claude's reply and speak it sentence by sentence.

        Each sentence is synthesized as soon as it arrives, so the next one is
        usually ready by the time the previous one finishes playing.
        """
        pending: asyncio.Queue[tuple[str, asyncio.Task] | None] = asyncio.Queue()
        reply: list[str] = []
        self._drop_reply = False
        claude, speaker = self.claude, self.speaker  # fixed for the whole turn
        notes = [self.context]
        self.context = None
        if speaker == personas.FRIEND:
            # Notes are for Jarvis; the friend gets nothing but what the user said.
            if notes[0]:
                self._add_main_note(notes[0])
            notes = []
        elif not speaker:
            notes.append(self.main_note)
            self.main_note = None
            notes.append(self._take_ideas())
        prompt = "\n\n".join([*filter(None, notes), user_text])

        async def produce() -> None:
            try:
                async for sentence in claude.stream(prompt):
                    reply.append(sentence)
                    sentence = clean_for_speech(sentence)
                    if sentence and not self.closed and not self._drop_reply:
                        await pending.put((sentence, asyncio.create_task(self._synthesize(sentence, speaker))))
            except asyncio.TimeoutError:
                await self._queue_text(pending, "Sorry, Claude took too long to answer.", speaker)
            except Exception as e:  # noqa: BLE001
                log.exception("Claude failed")
                await self._queue_text(pending, f"Sorry, something went wrong: {e}"[:200], speaker)
            finally:
                await pending.put(None)

        async def consume() -> None:
            while (item := await pending.get()) is not None:
                sentence, synth = item
                if self._drop_reply:
                    synth.cancel()
                    continue
                try:
                    path = await synth
                except Exception as e:  # noqa: BLE001
                    log.error("TTS failed for %r: %s", sentence, e)
                    continue
                log.info("Speaking (%s): %s", speaker or self.cfg.assistant_name, sentence)
                await self._play_file(path, len(sentence))

        self.busy = True
        try:
            await asyncio.gather(produce(), consume())
        finally:
            self.busy = False
        if speaker == personas.FRIEND:
            self._remember_idea(" ".join(reply))
        worker = self.worker if speaker != personas.FRIEND else None
        if worker:
            worker.last = f'user: "{user_text[:200]}", worker: "{" ".join(reply)[-500:]}"'
        if self.closed and speaker == personas.FRIEND:
            self.app.detached.discard(self)
            await self._shutdown()
        elif self.closed:
            # The owner hung up while Claude was working: it kept going, now report back
            # (unless it was paused, e.g. for a power-outage warning).
            self.app.detached.discard(self)
            await self._shutdown()
            if not claude.interrupted:
                await self.app.report_after_hangup(" ".join(reply), time.monotonic() - self.ended_at,
                                                   speaker, worker.worker_id if worker else None)

    async def urgent(self, text: str, context: str | None = None) -> bool:
        """Say something right now: pause Claude's current task and cut its reply short.

        Returns True if a running task was paused.
        """
        paused = False
        if self.busy:
            self._drop_reply = True
            paused = await self.claude.interrupt()
            self.play_done.set()  # stop waiting on the sentence being played
        if context:
            self.context = context
        self.announce(text)
        return paused

    async def _queue_text(self, pending: asyncio.Queue, text: str, speaker: str | None) -> None:
        await pending.put((text, asyncio.create_task(self._synthesize(text, speaker))))

    def announce(self, text: str, speaker: str | None = None) -> None:
        """Queue a message to be spoken during this call (e.g. from the Stop hook)."""
        self.queue.put_nowait(("announce", (text, speaker)))

    # ------------------------------------------------------------------ lifecycle
    async def _connect(self) -> None:
        silence = MediaStream(self.app.silence_path, audio_params(), video_flags=MediaStream.Flags.IGNORE)
        config = CallConfig(timeout=self.cfg.outgoing_ring_timeout if self.outgoing else 30)
        await self.app.calls.play(self.chat_id, silence, config)
        await self.app.calls.record(self.chat_id, RecordStream(True, audio_params()))
        log.info("Call with %s connected (%s)", self.chat_id, "outgoing" if self.outgoing else "incoming")

    async def run(self) -> None:
        try:
            try:
                await self._connect()
            except Exception as e:  # noqa: BLE001 - declined, busy, no answer, ...
                self.connect_error = e
                log.warning("Call with %s not established: %s: %s", self.chat_id, type(e).__name__, e,
                            exc_info=not isinstance(e, (CallDeclined, CallBusy, TimedOutAnswer)))
                return
            self.connected = True
            # Warm Claude up while the greeting / announcement is playing.
            if not self.caller:
                asyncio.create_task(self.main.start())
            await asyncio.sleep(0.5)
            await self._open_first()
            await self._conversation_loop()
        except asyncio.CancelledError:
            pass
        finally:
            await self.close(hang_up=True)

    async def _conversation_loop(self) -> None:
        while not self.closed:
            self._reset_vad()
            self.listening = True
            try:
                kind, payload = await asyncio.wait_for(self.queue.get(), timeout=self.cfg.call_idle_timeout)
            except asyncio.TimeoutError:
                log.info("No speech for %ss, hanging up", self.cfg.call_idle_timeout)
                return
            self.listening = False

            if kind == "announce":
                await self._speak_announcement(*payload)  # type: ignore[misc]
                continue
            if kind == "switch":
                await self.switch(payload)  # type: ignore[arg-type]
                continue

            started = time.monotonic()
            text = await self.app.stt.transcribe(to_whisper(payload))  # type: ignore[arg-type]
            log.info("Heard (%.1fs to transcribe): %r", time.monotonic() - started, text)
            if len(text) < 2:
                continue
            await self.handle_phrase(text)

    async def handle_phrase(self, text: str) -> None:
        """One thing the owner said: a request to switch, or a turn for whoever is on the line."""
        wanted = personas.parse_switch(text, self.cfg.assistant_name,
                                       roster.projects() if self.cfg.orchestrator else [], self.cfg.friend_name)
        if wanted:
            await self.switch(wanted[1])
            return
        await self.respond(text)
        if self.pending_switch is not None and not self.closed:
            target, self.pending_switch = self.pending_switch or None, None
            await self.switch(target)

    async def _shutdown(self) -> None:
        await self._drop_worker()
        await self.main.close()
        if self.friend:
            await self.friend.close()

    async def close(self, hang_up: bool) -> None:
        if self.closed:
            return
        self.closed = True
        self.ended_at = time.monotonic()
        self.listening = False
        self.play_done.set()
        if self.busy and not self.on_friend:
            # Let Claude finish the current task; respond() reports the result.
            log.info("Call ended while Claude is working; it will finish and report back")
            self.app.detached.add(self)
            if self.worker:
                asyncio.create_task(self.main.close())  # idle
        else:
            asyncio.create_task(self._shutdown())
        if hang_up:
            try:
                await self.app.calls.leave_call(self.chat_id)
            except NotInCallError:
                pass
            except Exception as e:  # noqa: BLE001
                log.debug("leave_call: %s", e)
        if self.task and self.task is not asyncio.current_task() and not self.busy:
            self.task.cancel()
        self.app.on_session_closed(self)
        log.info("Call with %s finished", self.chat_id)
