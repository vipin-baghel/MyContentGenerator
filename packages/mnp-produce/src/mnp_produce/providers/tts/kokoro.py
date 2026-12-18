"""Kokoro, on this machine. Free; no key, no network once the model is here.

Kokoro-82M through ONNX Runtime (`kokoro-onnx`, the `[kokoro]` extra): the
PyTorch `kokoro` package needs Python < 3.13 and torch, the ONNX build neither,
and both run the same model. It carries its own espeak-ng for phonemes.

The two model files (about 340 MB) are downloaded once, explicitly, by
`mnp-produce kokoro-download` into `tts.kokoro.model_dir` (empty: the
`kokoro/` folder of the machine's shared local AI folder, `MNP_LOCAL_AI_DIR`,
else the user cache — `default_model_dir`) — never silently in the middle of
a run.

It runs one call at a time (`max_workers = 1`): ONNX Runtime already spreads a
call across every core. It takes no prosodic context, so `prev_text` /
`next_text` are ignored. Each clip is written as MP3 through FFmpeg, so
every provider's audio looks alike to assembly.
"""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.errors import ConfigError, ProviderError
from mnp_core.models.results import AudioResult

from mnp_produce.config import ProduceConfig
from mnp_produce.localdirs import tool_dir
from mnp_produce.media.ffmpeg import run_ffmpeg
from mnp_produce.media.probe import Tools, probe
from mnp_produce.providers.tts.base import register

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL_FILE = "kokoro-v1.0.onnx"
VOICES_FILE = "voices-v1.0.bin"
#: The files, and the least each can weigh: a truncated download is refused.
FILES = {MODEL_FILE: 300_000_000, VOICES_FILE: 25_000_000}


def default_model_dir() -> Path:
    """`<MNP_LOCAL_AI_DIR>/kokoro`, shared by every project; else the user
    cache (`localdirs`)."""
    return tool_dir("kokoro")


def model_dir(config: ProduceConfig) -> Path:
    given = config.tts.kokoro.model_dir.strip()
    return Path(given).expanduser() if given else default_model_dir()


def missing_files(directory: Path) -> list[str]:
    """The model files not present (or truncated) in `directory`."""
    out = []
    for name, least in FILES.items():
        path = directory / name
        if not path.is_file() or path.stat().st_size < least:
            out.append(name)
    return out


def download(directory: Path, *, progress=None) -> list[Path]:
    """Fetch the model files into `directory`; the paths written. Each is
    streamed to a temporary name and renamed when whole."""
    import httpx
    from mnp_core.infra.files import replace

    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, least in FILES.items():
        target = directory / name
        if target.is_file() and target.stat().st_size >= least:
            continue
        fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
        os.close(fd)
        part = Path(tmp)
        try:
            with httpx.stream(
                "GET", f"{RELEASE}/{name}", follow_redirects=True, timeout=60
            ) as r:
                r.raise_for_status()
                total = int(r.headers.get("content-length") or 0)
                done = 0
                with part.open("wb") as out:
                    for chunk in r.iter_bytes(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(name, done, total)
            if part.stat().st_size < least:
                raise ConfigError(f"{name} downloaded short ({part.stat().st_size} bytes)")
            replace(part, target)
            written.append(target)
        finally:
            part.unlink(missing_ok=True)
    return written


@dataclass
class KokoroProvider:
    config: ProduceConfig
    tools: Tools
    name: str = "kokoro"
    takes_context: bool = False
    max_workers: int = 1
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:
            raise ConfigError(
                "Kokoro is not installed: pip install 'mnp-produce[kokoro]'"
            ) from exc
        directory = model_dir(self.config)
        missing = missing_files(directory)
        if missing:
            raise ConfigError(
                f"Kokoro's model files are not in {directory} ({', '.join(missing)}): run "
                "`mnp-produce kokoro-download`"
            )
        self._engine = Kokoro(str(directory / MODEL_FILE), str(directory / VOICES_FILE))
        voice = self.config.tts.kokoro.voice
        if voice not in self.voices():
            raise ConfigError(
                f"Kokoro has no voice {voice!r}; `mnp-produce voices --tts-provider kokoro` "
                "lists them"
            )

    def voices(self) -> list[str]:
        return sorted(self._engine.get_voices())

    def synthesize(
        self, text: str, out_path: Path, prev_text: str | None, next_text: str | None
    ) -> AudioResult:
        del prev_text, next_text
        import soundfile

        k = self.config.tts.kokoro
        try:
            with self._lock:
                samples, rate = self._engine.create(
                    text, voice=k.voice, speed=k.speed, lang=k.lang
                )
        except Exception as exc:  # the engine raises plain exceptions
            raise ProviderError(f"Kokoro could not speak this text: {exc}") from exc
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".wav", dir=out_path.parent)
        os.close(fd)
        wav = Path(tmp)
        try:
            soundfile.write(str(wav), samples, rate)
            run_ffmpeg(
                self.tools,
                [
                    "-y",
                    "-i",
                    wav,
                    "-ar",
                    "44100",
                    "-ac",
                    "1",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "128k",
                    out_path,
                ],
                what=f"encode {out_path.name}",
            )
        finally:
            wav.unlink(missing_ok=True)
        return AudioResult(
            path=out_path,
            duration_s=probe(self.tools, out_path).duration_s,
            bytes_written=out_path.stat().st_size,
            chars_billed=0,
            cost_usd=0.0,
        )

    def remaining_quota_chars(self) -> int | None:
        return None


@register("kokoro")
def _factory(*, config: ProduceConfig, tools: Tools, voice: str | None = None):
    del voice  # --voice-id is ElevenLabs'; Kokoro's voice is tts.kokoro.voice
    return KokoroProvider(config=config, tools=tools)


__all__ = ["KokoroProvider", "default_model_dir", "download", "missing_files", "model_dir"]
