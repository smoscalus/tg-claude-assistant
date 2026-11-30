"""Text-to-speech: edge-tts (online) or Piper (local), with automatic fallback."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import time
import uuid
import wave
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


class PiperTTS:
    """Local neural TTS (https://github.com/OHF-Voice/piper1-gpl). Fast, offline."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._voice = None

    @property
    def available(self) -> bool:
        if not self.cfg.piper_voice:
            return False
        try:
            import piper  # noqa: F401
        except ImportError:
            return False
        return True

    def _model_path(self) -> Path:
        name = self.cfg.piper_voice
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

    def load(self) -> None:
        if self._voice is None:
            from piper import PiperVoice

            self._voice = PiperVoice.load(str(self._model_path()))
            log.info("Piper voice %s loaded", self.cfg.piper_voice)

    def _synthesize(self, text: str, out: Path) -> None:
        from piper import SynthesisConfig

        self.load()
        config = SynthesisConfig(length_scale=1.0 / max(self.cfg.tts_speed, 0.1))
        with wave.open(str(out), "wb") as w:
            self._voice.synthesize_wav(text, w, syn_config=config)

    async def synthesize(self, text: str) -> Path:
        out = self.cfg.tmp_dir / f"tts_{uuid.uuid4().hex}.wav"
        await asyncio.to_thread(self._synthesize, text, out)
        return out


class TextToSpeech:
    """edge-tts (online, best quality) or Piper (local), with automatic fallback.

    If edge-tts fails and a Piper voice is configured, Piper is used straight
    away and for the next few minutes, instead of waiting on a struggling
    online service for every phrase.
    """

    EDGE_ATTEMPTS = 2
    EDGE_TIMEOUT = 6.0
    FALLBACK_COOLDOWN = 300.0

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.piper = PiperTTS(cfg)
        # The edge-tts service tends to drop parallel connections from one IP,
        # so synthesize one phrase at a time (still ahead of playback).
        self._sem = asyncio.Semaphore(1)
        self._edge_down_until = 0.0

    def load(self) -> None:
        """Preload the local voice so the first phrase isn't delayed."""
        if self.piper.available:
            self.piper.load()

    async def synthesize(self, text: str) -> Path:
        async with self._sem:
            use_piper = self.cfg.tts_engine == "piper" or time.monotonic() < self._edge_down_until
            if use_piper and self.piper.available:
                return await self.piper.synthesize(text)
            try:
                return await self._edge(text, attempts=self.EDGE_ATTEMPTS if self.piper.available else 4)
            except Exception as e:  # noqa: BLE001
                if not self.piper.available:
                    raise
                log.warning("edge-tts unavailable (%s); using Piper for the next %d min",
                            type(e).__name__, self.FALLBACK_COOLDOWN // 60)
                self._edge_down_until = time.monotonic() + self.FALLBACK_COOLDOWN
                return await self.piper.synthesize(text)

    async def _edge(self, text: str, attempts: int) -> Path:
        out = self.cfg.tmp_dir / f"tts_{uuid.uuid4().hex}.mp3"
        for attempt in range(attempts):
            try:
                rate = self.cfg.tts_rate
                if rate in ("", "+0%") and self.cfg.tts_speed != 1.0:
                    rate = f"{round((self.cfg.tts_speed - 1) * 100):+d}%"
                communicate = edge_tts.Communicate(text, self.cfg.tts_voice, rate=rate, pitch=self.cfg.tts_pitch)
                await asyncio.wait_for(communicate.save(str(out)), timeout=self.EDGE_TIMEOUT)
                return out
            except Exception as e:  # noqa: BLE001 - the service occasionally drops connections
                out.unlink(missing_ok=True)
                if attempt == attempts - 1:
                    raise
                log.debug("edge-tts attempt %d failed: %s", attempt + 1, type(e).__name__)
                await asyncio.sleep(0.5 * 2**attempt)
        raise RuntimeError("unreachable")
