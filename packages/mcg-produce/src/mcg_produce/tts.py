"""Voice: Kokoro-82M on ONNX Runtime, read in place from C:\\AI\\kokoro. PRD 8.1.

The model files are opened read-only where they are; this project never
downloads, copies or moves them (PRD 2.3). One engine per process, used
from one thread at a time (a lock), since a reel's beats are short and
synthesis runs on the CPU in parallel with the GPU's image work anyway.

Measured on this machine (M0): `am_michael` at speed 0.95 speaks ~148 wpm.
"""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from mcg_core.config import Config, kokoro_dir
from mcg_core.infra.errors import ConfigError, DependencyError, ProviderError
from mcg_core.models.results import AudioResult

MODEL_FILE = "kokoro-v1.0.onnx"
VOICES_FILE = "voices-v1.0.bin"
SAMPLE_RATE = 24000

_SPEECH_REPLACEMENTS = (
    (re.compile(r"&"), " and "),
    (re.compile(r"%"), " percent"),
    (re.compile(r"\s*[—–]\s*"), ", "),
    (re.compile(r"[#*_~`|<>\[\]{}]"), " "),
)


def speech_text(text: str) -> str:
    """What the voice is given: symbols spoken as words, emoji dropped.

    Applied to a copy only. The VO text in piece.json, which the verbatim
    gate checks, is never changed (PRD 8.1).
    """
    out = "".join(ch for ch in text if unicodedata.category(ch) not in ("So", "Sk", "Cs"))
    for pattern, repl in _SPEECH_REPLACEMENTS:
        out = pattern.sub(repl, out)
    return re.sub(r"\s+", " ", out).strip()


def model_problem(directory: Path) -> str | None:
    missing = [n for n in (MODEL_FILE, VOICES_FILE) if not (directory / n).is_file()]
    if missing:
        return (
            f"Kokoro's model files are not in {directory} (missing {', '.join(missing)}); set "
            "paths.kokoro_dir — this project never downloads them"
        )
    return None


@dataclass
class Voice:
    config: Config

    def __post_init__(self) -> None:
        self._engine = None
        self._lock = threading.Lock()

    @property
    def directory(self) -> Path:
        return kokoro_dir(self.config)

    def _load(self):
        if self._engine is not None:
            return self._engine
        problem = model_problem(self.directory)
        if problem:
            raise DependencyError(problem)
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:  # pragma: no cover - a broken install
            raise DependencyError(f"kokoro-onnx is not installed: {exc}") from exc
        self._engine = Kokoro(
            str(self.directory / MODEL_FILE), str(self.directory / VOICES_FILE)
        )
        # kokoro-onnx's phonemizer warns on every line about a word count it
        # then handles; set here because loading the engine resets it.
        logging.getLogger("phonemizer").setLevel(logging.ERROR)
        return self._engine

    def voices(self) -> list[str]:
        with self._lock:
            return sorted(self._load().get_voices())

    def speak(
        self,
        text: str,
        out: Path,
        *,
        voice: str | None = None,
        speed: float | None = None,
        pad: bool = True,
    ) -> AudioResult:
        """Write `text` spoken to `out` (WAV, 24 kHz mono), with the configured
        lead-in and tail silence. Retried once on failure (PRD 8.1)."""
        block = self.config.tts
        voice = voice or block.voice
        speed = block.speed if speed is None else speed
        spoken = speech_text(text)
        if not spoken:
            raise ConfigError(f"nothing to speak in {text!r}")
        last: Exception | None = None
        for _ in range(2):
            try:
                with self._lock:
                    engine = self._load()
                    if voice not in engine.get_voices():
                        raise ConfigError(
                            f"Kokoro has no voice {voice!r}; `mcg-produce voices` lists them"
                        )
                    samples, rate = engine.create(
                        spoken, voice=voice, speed=speed, lang=block.lang
                    )
                break
            except (ConfigError, DependencyError):
                raise
            except Exception as exc:  # onnxruntime raises plain exceptions
                last = exc
        else:
            raise ProviderError(f"Kokoro failed to speak {text[:60]!r}: {last}")
        samples = np.asarray(samples, dtype=np.float32)
        if pad:
            lead = np.zeros(int(rate * block.lead_in_ms / 1000), dtype=np.float32)
            tail = np.zeros(int(rate * block.tail_out_ms / 1000), dtype=np.float32)
            samples = np.concatenate([lead, samples, tail])
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), samples, rate, subtype="PCM_16")
        return AudioResult(
            path=out,
            duration_s=len(samples) / rate,
            bytes_written=out.stat().st_size,
            chars_billed=0,
        )


def wav_duration(path: Path) -> float:
    info = sf.info(str(path))
    return info.frames / info.samplerate
