"""The userbot: Telegram client + call handling + local IPC server."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import subprocess
from datetime import datetime

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.types import LinkPreviewOptions
from pytgcalls import PyTgCalls, filters
from pytgcalls.types import ChatUpdate, Direction, StreamEnded, StreamFrames

from . import roster, store
from .call_session import CALL_RATE, CallSession
from .claude_bridge import summarize_for_speech
from .config import Config
from .outages import PROVIDERS, Outage, OutageWatcher
from .outbox import Outbox
from .personas import FRIEND, introduced
from .stt import SpeechToText
from .tts import TextToSpeech, clean_for_speech, truncate
from .watchdog import Watchdog

log = logging.getLogger(__name__)


def make_client(cfg: Config) -> Client:
    cfg.session_dir.mkdir(parents=True, exist_ok=True)
    return Client(
        cfg.session_name,
        api_id=cfg.api_id,
        api_hash=cfg.api_hash,
        workdir=str(cfg.session_dir),
    )


class Assistant:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = make_client(cfg)
        self.calls = PyTgCalls(self.client)
        self.stt = SpeechToText(cfg)
        self.tts = TextToSpeech(cfg)
        self.session: CallSession | None = None
        self.detached: set[CallSession] = set()  # ended calls whose Claude task is still running
        self._restart_requested = False
        self.silence_path = cfg.tmp_dir / "silence.mp3"
        self._idle = asyncio.Event()
        self._idle.set()
        self._ready = asyncio.Event()  # Telegram and the models are up: calls can be made
        self.outbox = Outbox(self._outbox_text, self._outbox_file)
        self._register_handlers()

    # ---------------------------------------------------------------- handlers
    def _register_handlers(self) -> None:
        @self.calls.on_update(filters.chat_update(ChatUpdate.Status.INCOMING_CALL))
        async def on_incoming(_, update: ChatUpdate):
            if update.chat_id != self.cfg.owner_id:
                log.info("Ignoring incoming call from %s (not the owner)", update.chat_id)
                return
            if self.session:
                log.info("Owner is calling while a call is active; ignoring")
                return
            log.info("Incoming call from owner, answering")
            self._start_session(outgoing=False, first_text=self.cfg.greeting_text or None)

        @self.calls.on_update(filters.chat_update(ChatUpdate.Status.LEFT_CALL))
        async def on_left(_, update: ChatUpdate):
            if self.session and update.chat_id == self.session.chat_id:
                log.info("Call ended by the other side")
                await self.session.close(hang_up=False)

        @self.calls.on_update(filters.stream_end(StreamEnded.Type.AUDIO))
        async def on_stream_end(_, update: StreamEnded):
            if self.session and update.chat_id == self.session.chat_id:
                self.session.play_done.set()

        @self.calls.on_update(filters.stream_frame(Direction.INCOMING))
        async def on_frames(_, update: StreamFrames):
            session = self.session
            if session and update.chat_id == session.chat_id:
                for frame in update.frames:
                    session.feed(frame.frame)

    # ---------------------------------------------------------------- sessions
    def _start_session(self, outgoing: bool, first_text: str | None, context: str | None = None,
                       caller: str | None = None, caller_id: str | None = None) -> CallSession:
        # A task from an earlier call may still be running; without a note the new
        # call's Claude would start doing it again.
        notes = []
        if any(s.speaker is None for s in self.detached):
            notes.append("[Note: a task you started in the previous call is still running in the background "
                         "(you may not see it if the context was cleared since). Do not redo it; if asked, say "
                         "it is in progress and that you will call back when it is done.]")
        for project in sorted({s.speaker for s in self.detached if s.speaker}):
            notes.append(f"[Note: the worker of project {project} is still finishing a request the user made "
                         "to it by phone earlier; it will call back when done. Don't start that work again.]")
        session = CallSession(self, self.cfg.owner_id, outgoing, first_text, context,
                              caller=caller, caller_id=caller_id, main_note="\n".join(notes) or None)
        self.session = session
        self._idle.clear()
        session.task = asyncio.create_task(session.run())
        return session

    def on_session_closed(self, session: CallSession) -> None:
        if self.session is session:
            self.session = None
            self._idle.set()

    async def announce(self, text: str, project: str | None = None, worker_id: str | None = None) -> None:
        """Tell the owner something by voice: in the current call, or by calling.

        With `project`, it is that project's worker reporting, in the workers' voice.
        """
        if not self.cfg.announce_enabled or not text.strip():
            return
        if self.cfg.announce_summarize:
            text = await summarize_for_speech(self.cfg, text, worker=project is not None)
        spoken = truncate(clean_for_speech(text), self.cfg.announce_max_chars)
        if self.cfg.announce_prefix and not project:
            spoken = f"{self.cfg.announce_prefix} {spoken}"

        if self.session:
            self.session.announce(spoken, project)
            return
        session = self._start_session(outgoing=True, first_text=spoken, caller=project, caller_id=worker_id)
        await session.task
        if not session.connected:
            # Missed / declined: leave the summary as a regular message instead.
            reason = type(session.connect_error).__name__ if session.connect_error else "no answer"
            log.info("Owner unreachable (%s); sending text instead", reason)
            await self.send_text(f"📞 {introduced(self.cfg, project, spoken)}")

    async def alert_outage(self, outage: Outage) -> None:
        """Power goes off soon: pause Claude's work, call the owner, ask what to do."""
        minutes = max(1, round((outage.start - datetime.now()).total_seconds() / 60))
        start, end = f"{outage.start:%H:%M}", f"{outage.end:%H:%M}"
        text = self.cfg.outage_warning_text.format(minutes=minutes, start=start, end=end)

        # Pause Claude tasks that kept running after a call ended.
        paused = False
        for session in list(self.detached):
            paused |= await session.claude.interrupt()

        def context(task_paused: bool) -> str:
            note = (" Your task in progress was paused because of this; resume it only if they ask."
                    if task_paused else "")
            return (
                f"[Note: you just phoned the user to warn that the power goes off at {start} "
                f"(in about {minutes} min) and should be back around {end}.{note} Help them decide "
                "what to do before then, e.g. save or commit work in progress, shut the computer "
                "down safely, or carry on. Keep it short.]"
            )

        if self.session:  # already on a call: interrupt and say it now
            paused |= await self.session.urgent(text, context(paused or self.session.busy))
            return
        session = self._start_session(outgoing=True, first_text=text, context=context(paused))
        await session.task
        if not session.connected:
            await self.send_text(f"⚡ {introduced(self.cfg, None, text)}")

    async def notify(self, text: str, context: str | None = None) -> None:
        """Tell the owner something by phone (reminders, watchdog events)."""
        if self.session:  # on a call already: say it after the current turn
            if context:
                self.session.context = f"{self.session.context}\n{context}" if self.session.context else context
            self.session.announce(text)
            return
        session = self._start_session(outgoing=True, first_text=text, context=context)
        await session.task
        if not session.connected:
            await self.send_text(f"🔔 {introduced(self.cfg, None, text)}")

    async def pause_detached_workers(self) -> list[str]:
        """Pause requests project workers are still finishing after the owner hung up."""
        return [s.speaker for s in list(self.detached) if s.speaker and await s.claude.interrupt()]

    def _start_outage_watcher(self) -> None:
        provider = self.cfg.outage_provider
        if not provider:
            return
        if provider not in PROVIDERS:
            log.error("Unknown OUTAGE_PROVIDER %r (known: %s)", provider, ", ".join(PROVIDERS))
            return
        if not self.cfg.outage_group:
            log.error("OUTAGE_GROUP is not set; outage warnings are off")
            return
        self.outage_watcher = OutageWatcher(self.cfg, self.alert_outage)
        asyncio.create_task(self.outage_watcher.run())
        log.info("Watching outages (%s, group %s): warning %g min before",
                 provider, self.cfg.outage_group, self.cfg.outage_warn_minutes)

    async def send_text(self, text: str) -> None:
        try:
            await self.client.send_message(self.cfg.owner_peer, text)
        except Exception as e:  # noqa: BLE001
            log.error("Could not send message to the owner: %s", e)

    async def _outbox_text(self, text: str) -> None:
        # Plain text: reports often contain *, _ or <> that must not be parsed as markup.
        await self.client.send_message(self.cfg.owner_peer, text, parse_mode=ParseMode.DISABLED,
                                       link_preview_options=LinkPreviewOptions(is_disabled=True))

    async def _outbox_file(self, path: str, caption: str) -> None:
        await self.client.send_document(self.cfg.owner_peer, path, caption=caption, force_document=True,
                                        parse_mode=ParseMode.DISABLED)

    async def report_after_hangup(self, reply: str, finished_after: float, project: str | None = None,
                                  worker_id: str | None = None) -> None:
        """Claude finished a turn after the owner hung up.

        A reply that arrived within a few seconds was just conversation
        ("bye!"), so a text message is enough. A long one was real work:
        call back and read the result.
        """
        if not reply.strip():
            return
        log.info("Claude finished %.0fs after hang-up", finished_after)
        if finished_after < self.cfg.callback_min_seconds:
            await self.send_text(introduced(self.cfg, project, reply) if project else reply)
        else:
            await self.announce(reply, project, worker_id)

    async def _announce_when_ready(self, text: str, project: str | None, worker_id: str | None) -> None:
        await self._ready.wait()  # a report can arrive while the assistant is still starting
        await self.announce(text, project, worker_id)

    # ---------------------------------------------------------------- IPC
    async def _handle_ipc(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        response: dict = {"ok": False}
        try:
            raw = await asyncio.wait_for(reader.read(1 << 20), timeout=5)
            req = json.loads(raw.decode("utf-8"))
            if not self.cfg.ipc_token or not hmac.compare_digest(str(req.get("token", "")), self.cfg.ipc_token):
                response = {"ok": False, "error": "unauthorized"}
            elif req.get("action") == "ping":
                response = {"ok": True, "in_call": self.session is not None}
            elif req.get("action") == "restart":
                # Exit once no call or Claude task is running; the autostart
                # loop (scripts/run_forever.cmd) starts the new version.
                self._restart_requested = True
                log.info("Restart requested; will restart when idle")
                response = {"ok": True, "in_call": self.session is not None}
            elif req.get("action") == "outbox":  # scripts/notify.py queued something
                self.outbox.wake.set()
                response = {"ok": True}
            elif req.get("action") == "announce":
                asyncio.create_task(self._announce_when_ready(
                    str(req.get("text", "")), req.get("project") or None, req.get("worker_id") or None))
                response = {"ok": True}
            elif req.get("action") == "switch":  # scripts/switch.py: hand the call over
                response = self._switch_request(str(req.get("target", "")))
            else:
                response = {"ok": False, "error": "unknown action"}
        except Exception as e:  # noqa: BLE001
            response = {"ok": False, "error": str(e)}
        writer.write((json.dumps(response) + "\n").encode("utf-8"))
        await writer.drain()
        writer.close()

    def _switch_request(self, target: str) -> dict:
        """`target` is a project name, or empty for the orchestrator."""
        if not self.session:
            return {"ok": False, "error": "there is no call to switch"}
        if target and target != FRIEND:
            project = roster.find_project(target)
            if not project:
                known = ", ".join(p["name"] for p in roster.projects()) or "none"
                return {"ok": False, "error": f"unknown project {target!r}; known: {known}"}
            target = project["name"]
            busy = roster.busy_worker(target)
            if busy:
                return {"ok": False, "error": f"the worker of {target} is busy with a task (id {busy['id']}); "
                                              "pass messages with agents.py tell"}
        self.session.request_switch(target or None)
        return {"ok": True}

    # ---------------------------------------------------------------- startup
    def _make_silence(self) -> None:
        if self.silence_path.exists():
            return
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", f"anullsrc=r={CALL_RATE}:cl=mono", "-t", "1", str(self.silence_path)],
            check=True,
        )

    async def _resolve_owner(self) -> None:
        """Fill OWNER_ID from the username and warm the peer cache for calling."""
        # The id never changes; the username can, so it is only a fallback.
        user = None
        if self.cfg.owner_id:
            try:
                user = await self.client.get_users(self.cfg.owner_id)
            except Exception as e:  # noqa: BLE001 - peer not cached yet
                log.debug("Owner id lookup failed: %s", e)
        if user is None and self.cfg.owner_username:
            user = await self.client.get_users(self.cfg.owner_username)
            if self.cfg.owner_id and user.id != self.cfg.owner_id:
                raise SystemExit(
                    f"@{self.cfg.owner_username} now belongs to id {user.id}, not OWNER_ID {self.cfg.owner_id}. "
                    "Fix OWNER_USERNAME in .env."
                )
        if user is None:
            raise SystemExit("Cannot find the owner account. Set OWNER_USERNAME in .env or re-run setup.py.")
        self.cfg.owner_id = user.id
        log.info("Owner: %s (id %s)", user.first_name, user.id)

    async def run(self, announce_text: str | None = None) -> None:
        """Run as a daemon, or (with `announce_text`) make one call and exit."""
        # Claim the IPC port first: it doubles as the "already running" check,
        # so a second instance quits before loading models or touching Telegram.
        server = None
        try:
            server = await asyncio.start_server(self._handle_ipc, self.cfg.ipc_host, self.cfg.ipc_port)
            log.info("IPC listening on %s:%s", self.cfg.ipc_host, self.cfg.ipc_port)
        except OSError as e:
            if announce_text is None:
                raise SystemExit(f"Port {self.cfg.ipc_port} is busy - is the assistant already running? ({e})")

        self._make_silence()
        log.info("Loading speech recognition model...")
        await asyncio.to_thread(self.stt.load)
        await asyncio.to_thread(self.tts.load)
        await self.calls.start()
        me = await self.client.get_me()
        log.info("Logged in as %s (id %s)", me.first_name, me.id)
        await self._resolve_owner()
        store.replace(store.VOICE_LINES, [])  # no call is open yet
        self._ready.set()

        try:
            if announce_text is not None:
                await self.announce(announce_text)
                await self._idle.wait()
            else:
                self._start_outage_watcher()
                Watchdog(self.cfg, self.notify, self.pause_detached_workers).start()
                asyncio.create_task(self.outbox.run())
                log.info("Ready. Call this account from your main account to talk to Claude.")
                while not (self._restart_requested and not self.session and not self.detached):
                    await asyncio.sleep(3)
                log.info("Restarting...")
        finally:
            if self.session:
                await self.session.close(hang_up=True)
            if server:
                server.close()
            try:
                await self.client.stop()
            except Exception:  # noqa: BLE001
                pass
