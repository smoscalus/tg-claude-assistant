"""Speech-to-text with faster-whisper."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import numpy as np

from .config import Config

log = logging.getLogger(__name__)


def _register_cuda_dlls() -> None:
    """Make pip-installed NVIDIA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12) loadable.

    On Linux they are found via RPATH; on Windows their DLL folders must be
    added to the search path explicitly.
    """
    if os.name != "nt":
        return
    try:
        import nvidia  # namespace package from the nvidia-* wheels
    except ImportError:
        return
    for root in getattr(nvidia, "__path__", []):
        for bin_dir in Path(root).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


class SpeechToText:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        _register_cuda_dlls()
        from faster_whisper import WhisperModel

        self.cfg.models_dir.mkdir(parents=True, exist_ok=True)
        devices = ["cuda", "cpu"] if self.cfg.whisper_device == "auto" else [self.cfg.whisper_device]
        last_error: Exception | None = None
        for device in devices:
            compute = self.cfg.whisper_compute_type
            if compute == "default":
                compute = "float16" if device == "cuda" else "int8"
            try:
                model = WhisperModel(
                    self.cfg.whisper_model,
                    device=device,
                    compute_type=compute,
                    download_root=str(self.cfg.models_dir),
                )
                # Run a tiny inference so missing CUDA libraries fail here, not mid-call.
                list(model.transcribe(np.zeros(16000, dtype=np.float32), beam_size=1)[0])
                self._model = model
                log.info("Whisper '%s' loaded on %s (%s)", self.cfg.whisper_model, device, compute)
                return
            except Exception as e:  # noqa: BLE001 - fall back to the next device
                last_error = e
                log.warning("Whisper on %s unavailable: %s", device, e)
        raise RuntimeError(f"Could not load Whisper model: {last_error}")

    def _transcribe(self, audio: np.ndarray) -> str:
        self.load()
        segments, _info = self._model.transcribe(
            audio,
            language=self.cfg.whisper_language,
            beam_size=5,
            vad_filter=True,
        )
        return " ".join(s.text.strip() for s in segments).strip()

    async def transcribe(self, audio: np.ndarray) -> str:
        """`audio` is float32 mono 16 kHz in [-1, 1]."""
        return await asyncio.to_thread(self._transcribe, audio)
