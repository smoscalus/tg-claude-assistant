"""One live 1:1 voice call: listen -> transcribe -> Claude -> speak."""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from pytgcalls.exceptions import CallBusy, CallDeclined, NotInCallError, TimedOutAnswer
from pytgcalls.types import CallConfig, MediaStream, RecordStream
from pytgcalls.types.raw import AudioParameters

from .claude_bridge import ClaudeSession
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


class CallSession:
    def __init__(self, app: "Assistant", chat_id: int, outgoing: bool, first_text: str | None,
                 context: str | None = None):
        self.app = app
        self.cfg = app.cfg
        self.chat_id = chat_id
        self.outgoing = outgoing
        self.first_text = first_text
        # Background note for Claude, prepended to the owner's next phrase
        # (e.g. "you called to warn about a power outage at 17:30").
        self.context = context
        self._drop_reply = False  # stop speaking the current reply (urgent message)

        self.queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
        self.play_done = asyncio.Event()
        self.listening = False
        self.closed = False
        self.task: asyncio.Task | None = None
        self.claude = ClaudeSession(app.cfg)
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

    async def speak(self, text: str) -> None:
        text = clean_for_speech(text)
        if not text or self.closed:
            return
        log.info("Speaking: %s", text)
        await self._play_file(await self.app.tts.synthesize(text), len(text))

    async def respond(self, user_text: str) -> None:
        """Stream Claude's reply and speak it sentence by sentence.

        Each sentence is synthesized as soon as it arrives, so the next one is
        usually ready by the time the previous one finishes playing.
        """
        pending: asyncio.Queue[tuple[str, asyncio.Task] | None] = asyncio.Queue()
        reply: list[str] = []
        self._drop_reply = False
        prompt = user_text
        if self.context:
            prompt, self.context = f"{self.context}\n\n{user_text}", None

        async def produce() -> None:
            try:
                async for sentence in self.claude.stream(prompt):
                    reply.append(sentence)
                    sentence = clean_for_speech(sentence)
                    if sentence and not self.closed and not self._drop_reply:
                        await pending.put((sentence, asyncio.create_task(self.app.tts.synthesize(sentence))))
            except asyncio.TimeoutError:
                await self._queue_text(pending, "Sorry, Claude took too long to answer.")
            except Exception as e:  # noqa: BLE001
                log.exception("Claude failed")
                await self._queue_text(pending, f"Sorry, something went wrong: {e}"[:200])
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
                log.info("Speaking: %s", sentence)
                await self._play_file(path, len(sentence))

        self.busy = True
        try:
            await asyncio.gather(produce(), consume())
        finally:
            self.busy = False
        if self.closed:
            # The owner hung up while Claude was working: it kept going, now report back
            # (unless it was paused, e.g. for a power-outage warning).
            self.app.detached.discard(self)
            await self.claude.close()
            if not self.claude.interrupted:
                await self.app.report_after_hangup(" ".join(reply), time.monotonic() - self.ended_at)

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
        self.queue.put_nowait(("announce", text))
        return paused

    async def _queue_text(self, pending: asyncio.Queue, text: str) -> None:
        await pending.put((text, asyncio.create_task(self.app.tts.synthesize(text))))

    def announce(self, text: str) -> None:
        """Queue a message to be spoken during this call (e.g. from the Stop hook)."""
        self.queue.put_nowait(("announce", text))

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
            asyncio.create_task(self.claude.start())
            await asyncio.sleep(0.5)
            if self.first_text:
                await self.speak(self.first_text)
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
                await self.speak(str(payload))
                continue

            started = time.monotonic()
            text = await self.app.stt.transcribe(to_whisper(payload))  # type: ignore[arg-type]
            log.info("Heard (%.1fs to transcribe): %r", time.monotonic() - started, text)
            if len(text) < 2:
                continue
            await self.respond(text)

    async def close(self, hang_up: bool) -> None:
        if self.closed:
            return
        self.closed = True
        self.ended_at = time.monotonic()
        self.listening = False
        self.play_done.set()
        if self.busy:
            # Let Claude finish the current task; respond() reports the result.
            log.info("Call ended while Claude is working; it will finish and report back")
            self.app.detached.add(self)
        else:
            asyncio.create_task(self.claude.close())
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
