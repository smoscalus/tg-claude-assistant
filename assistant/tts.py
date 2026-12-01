"""Text-to-speech: edge-tts (online) or Piper (local), with automatic fallback."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import threading
import time
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

import edge_tts

from .config import Config

log = logging.getLogger(__name__)


def clean_for_speech(text: str) -> str:
    """Strip markdown and other things that sound bad when read aloud."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)          # code blocks
    text = re.sub(r"`([^`]*)`", r"\1", text)                    # inline code
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)           # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)        # links -> label
    text = re.sub(r"https?://\S+", " ", text)                   # bare URLs
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)   # headings
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)        # bullets
    text = re.sub(r"^\s*\d+[.)]\s+", "", text, flags=re.M)      # numbered lists
    text = re.sub(r"^\s*\|.*\|\s*$", " ", text, flags=re.M)     # table rows
    text = re.sub(r"[*_~]{1,3}([^*_~]+)[*_~]{1,3}", r"\1", text)  # emphasis
    text = re.sub(r"[#*_>|`]", " ", text)
    text = re.sub(r"\s*\n+\s*", ". ", text)
    text = re.sub(r"\.(\s*\.)+", ".", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"[\s:;,—–-]+$", "", text.strip())
    return text if not text or text[-1] in ".!?…" else text + "."


def truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > max_chars // 2 else cut.rsplit(" ", 1)[0] + "...").strip()


@dataclass(frozen=True)
class Voice:
    """The voice settings of one speaker."""

    engine: str  # "edge" or "piper"
    edge: str
    piper: str
    speed: float


class PiperTTS:
    """Local neural TTS (https://github.com/OHF-Voice/piper1-gpl). Fast, offline."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._voices: dict = {}  # name -> loaded PiperVoice
        self._load_lock = threading.Lock()

    @staticmethod
    def installed() -> bool:
        try:
            import piper  # noqa: F401
        except ImportError:
            return False
        return True

    def _model_path(self, name: str) -> Path:
        if name.endswith(".onnx") and Path(name).is_file():
            return Path(name)
        voice_dir = self.cfg.models_dir / "piper"
        path = voice_dir / f"{name}.onnx"
        if not path.exists():
            log.info("Downloading Piper voice %s...", name)
            voice_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [sys.executable, "-m", "piper.download_voices", "--download-dir", str(voice_dir), name],
                check=True,
            )
        return path

    def load(self, name: str):
        with self._load_lock:
            if name not in self._voices:
                from piper import PiperVoice

                self._voices[name] = PiperVoice.load(str(self._model_path(name)))
                log.info("Piper voice %s loaded", name)
            return self._voices[name]

    def _synthesize(self, text: str, voice: Voice, out: Path) -> None:
        from piper import SynthesisConfig

        model = self.load(voice.piper)
        config = SynthesisConfig(length_scale=1.0 / max(voice.speed, 0.1))
        with wave.open(str(out), "wb") as w:
            model.synthesize_wav(text, w, syn_config=config)

    async def synthesize(self, text: str, voice: Voice) -> Path:
        out = self.cfg.tmp_dir / f"tts_{uuid.uuid4().hex}.wav"
        await asyncio.to_thread(self._synthesize, text, voice, out)
        return out


class TextToSpeech:
    """edge-tts (online, best quality) or Piper (local), with automatic fallback.

    There are two voices: the orchestrator's and the project workers'. If
    edge-tts fails and a Piper voice is configured, Piper is used straight away
    and for the next few minutes, instead of waiting on a struggling online
    service for every phrase.
    """

    EDGE_ATTEMPTS = 2
    EDGE_TIMEOUT = 6.0             # for a short phrase ...
    EDGE_TIMEOUT_PER_CHAR = 0.04   # ... plus this: a long report takes ~15 s to arrive
    FALLBACK_COOLDOWN = 300.0

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.piper = PiperTTS(cfg)
        # The edge-tts service tends to drop parallel connections from one IP,
        # so synthesize one phrase at a time (still ahead of playback).
        self._sem = asyncio.Semaphore(1)
        self._edge_down_until = 0.0

    def voice(self, worker: bool = False) -> Voice:
        cfg = self.cfg
        if worker:
            return Voice(cfg.worker_tts_engine, cfg.worker_tts_voice, cfg.worker_piper_voice or cfg.piper_voice,
                         cfg.worker_tts_speed)
        return Voice(cfg.tts_engine, cfg.tts_voice, cfg.piper_voice, cfg.tts_speed)

    def load(self) -> None:
        """Preload the local voices so the first phrase isn't delayed."""
        if not self.piper.installed():
            return
        for worker in (False, True):
            name = self.voice(worker).piper
            if not name:
                continue
            try:
                self.piper.load(name)
            except Exception as e:  # noqa: BLE001
                if not worker:
                    raise
                log.error("Could not load the workers' voice %s (%s); using the main voice", name, e)
                self.cfg.worker_piper_voice = ""

    async def synthesize(self, text: str, worker: bool = False) -> Path:
        voice = self.voice(worker)
        has_piper = bool(voice.piper) and self.piper.installed()
        async with self._sem:
            use_piper = voice.engine == "piper" or time.monotonic() < self._edge_down_until
            if use_piper and has_piper:
                return await self.piper.synthesize(text, voice)
            try:
                return await self._edge(text, voice, attempts=self.EDGE_ATTEMPTS if has_piper else 4)
            except Exception as e:  # noqa: BLE001
                if not has_piper:
                    raise
                log.warning("edge-tts unavailable (%s); using Piper for the next %d min",
                            type(e).__name__, self.FALLBACK_COOLDOWN // 60)
                self._edge_down_until = time.monotonic() + self.FALLBACK_COOLDOWN
                return await self.piper.synthesize(text, voice)

    async def _edge(self, text: str, voice: Voice, attempts: int) -> Path:
        out = self.cfg.tmp_dir / f"tts_{uuid.uuid4().hex}.mp3"
        for attempt in range(attempts):
            try:
                rate = self.cfg.tts_rate
                if rate in ("", "+0%") and voice.speed != 1.0:
                    rate = f"{round((voice.speed - 1) * 100):+d}%"
                communicate = edge_tts.Communicate(text, voice.edge, rate=rate, pitch=self.cfg.tts_pitch)
                timeout = self.EDGE_TIMEOUT + len(text) * self.EDGE_TIMEOUT_PER_CHAR
                await asyncio.wait_for(communicate.save(str(out)), timeout=timeout)
                return out
            except Exception as e:  # noqa: BLE001 - the service occasionally drops connections
                out.unlink(missing_ok=True)
                if attempt == attempts - 1:
                    raise
                log.debug("edge-tts attempt %d failed: %s", attempt + 1, type(e).__name__)
                await asyncio.sleep(0.5 * 2**attempt)
        raise RuntimeError("unreachable")
