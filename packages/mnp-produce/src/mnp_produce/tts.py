"""Stage 2: narration. PRD 7.

Each scene's narration becomes `02_audio/ch_NN/scene_NNNN.mp3`, by the active
provider (`tts.provider`: ElevenLabs, or Kokoro on this machine):

- **Preprocessing** normalises smart quotes and dashes, strips emoji and
  collapses whitespace (`speakable`); the change is logged at DEBUG.
- **Chunking:** narration over 2,400 characters splits on sentence boundaries
  and the parts are concatenated. Scenes at spec length never reach it.
- **Context:** `previous_text` / `next_text` are the neighbouring scenes'
  narration, across chapter boundaries — the narration is continuous though
  the files are not.
- **Validation:** a clip of zero bytes, under 0.4 s, or implying a speaking
  rate outside 90-260 wpm is rejected and made again, up to
  `retry.max_attempts`.
- **Idempotency:** a scene is skipped when its file exists, validates, and was
  made from the scene's current `hashes.audio` (PRD 10.4).
- **Concurrency:** `tts_workers` calls at once (one for a local model); a 429
  pauses the whole pool, not only the call that met it.
- **Quota** (PRD 7.3) is compared with the characters left to speak before the
  first call and re-checked at every chapter boundary; exhaustion stops there,
  resumable. A provider that cannot report it is warned about, not refused.
- **Spend** is booked for every attempt (`CostTracker`), and `--max-cost` is
  checked at chapter boundaries (PRD 10.5).
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    AssetValidationError,
    BudgetExceededError,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
)
from mnp_core.infra.retry import RetryConfig, call_with_retry
from mnp_core.models.bundle import BundleManifest
from mnp_core.models.results import AudioResult, Usage
from mnp_core.models.script import Chapter, Script

from mnp_produce.config import ProduceConfig
from mnp_produce.media.ffmpeg import concat_list, run_ffmpeg
from mnp_produce.media.probe import Tools, probe
from mnp_produce.project import Layout
from mnp_produce.providers.tts.base import TTSProvider
from mnp_produce.state import ChapterState, save_chapter

log = logging.getLogger(__name__)

MAX_CHARS = 2400
MIN_SECONDS = 0.4
WPM_RANGE = (90, 260)
STAGE = "tts"

#: Typographic characters an engine reads badly, by code point, to what it
#: reads well: curly quotes, dashes, the ellipsis, a no-break space.
_QUOTES = str.maketrans(
    {
        0x2018: "'",
        0x2019: "'",
        0x201A: "'",
        0x201B: "'",
        0x201C: '"',
        0x201D: '"',
        0x201E: '"',
        0x2013: "-",
        0x2014: " - ",
        0x2015: " - ",
        0x2026: "...",
        0x00A0: " ",
    }
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")

Progress = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


def speakable(text: str) -> str:
    """Narration as a TTS engine should get it (PRD 7.2)."""
    out = text.translate(_QUOTES)
    out = "".join(ch for ch in out if unicodedata.category(ch) not in ("So", "Cs", "Co", "Cn"))
    out = " ".join(out.split())
    if out != text:
        log.debug("tts preprocessing changed the text: %r -> %r", text, out)
    return out


def chunks(text: str, limit: int = MAX_CHARS) -> list[str]:
    """`text` cut on sentence boundaries into pieces of at most `limit`."""
    if len(text) <= limit:
        return [text]
    out, current = [], ""
    for sentence in _SENTENCE.split(text):
        candidate = f"{current} {sentence}".strip()
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            out.append(current)
        while len(sentence) > limit:
            out.append(sentence[:limit])
            sentence = sentence[limit:]
        current = sentence
    if current:
        out.append(current)
    return out


def check_clip(result: AudioResult, text: str) -> None:
    """Refuse a clip no listener should get (PRD 7.2)."""
    if result.bytes_written <= 0 or not result.path.is_file():
        raise AssetValidationError(f"{result.path.name}: no audio was written")
    if result.duration_s < MIN_SECONDS:
        raise AssetValidationError(
            f"{result.path.name}: {result.duration_s:.2f} s is too short"
        )
    words = len(text.split())
    if words >= 8:
        wpm = words / (result.duration_s / 60)
        if not WPM_RANGE[0] <= wpm <= WPM_RANGE[1]:
            raise AssetValidationError(
                f"{result.path.name}: {wpm:.0f} words a minute is outside {WPM_RANGE[0]}-"
                f"{WPM_RANGE[1]}"
            )


@dataclass
class TTSResult:
    spoken: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)
    chars: int = 0
    warnings: list[str] = field(default_factory=list)


class _Pool:
    """A pause every worker honours: a 429 backs the whole pool off."""

    def __init__(self) -> None:
        self._until = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self._lock:
                left = self._until - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 1.0))

    def back_off(self, seconds: float) -> None:
        with self._lock:
            self._until = max(self._until, time.time() + seconds)


def _neighbours(script: Script) -> dict[str, tuple[str | None, str | None]]:
    scenes = script.scenes
    out = {}
    for i, scene in enumerate(scenes):
        prev = speakable(scenes[i - 1].narration) if i > 0 else None
        nxt = speakable(scenes[i + 1].narration) if i + 1 < len(scenes) else None
        out[scene.scene_id] = (prev, nxt)
    return out


class Narrator:
    """Stage 2 over a run's chapters."""

    def __init__(
        self,
        provider: TTSProvider,
        *,
        tools: Tools,
        layout: Layout,
        script: Script,
        manifest: BundleManifest,
        config: ProduceConfig,
        costs: CostTracker,
        retry: RetryConfig | None = None,
        progress: Progress = _quiet,
    ) -> None:
        self.provider = provider
        self.tools = tools
        self.layout = layout
        self.script = script
        self.manifest = manifest
        self.config = config
        self.costs = costs
        self.retry = retry or RetryConfig(
            max_attempts=config.retry.max_attempts,
            initial_wait_s=config.retry.initial_wait_s,
            max_wait_s=config.retry.max_wait_s,
            jitter_s=config.retry.jitter_s,
        )
        self.progress = progress
        self.pool = _Pool()
        self.context = _neighbours(script)
        self._book = threading.Lock()

    # -- one scene ----------------------------------------------------------------

    def _current(self, chapter: Chapter, scene_id: str, state: ChapterState) -> bool:
        audio = state.scenes[scene_id].audio
        path = self.layout.audio_path(chapter.chapter_id, scene_id)
        return (
            audio.status == "done"
            and audio.source_hash == self.manifest.hashes.audio.get(scene_id)
            and path.is_file()
            and path.stat().st_size > 0
        )

    def _call(self, text: str, out: Path, prev: str | None, nxt: str | None) -> AudioResult:
        def attempt() -> AudioResult:
            self.pool.wait()
            try:
                result = self.provider.synthesize(text, out, prev, nxt)
            except ProviderRateLimit as exc:
                self.pool.back_off(exc.retry_after_s or self.retry.initial_wait_s)
                self._book_failure(exc)
                raise
            except ProviderError as exc:
                self._book_failure(exc)
                raise
            self._book_success(result)
            return result

        return call_with_retry(attempt, self.retry)

    def _book_success(self, result: AudioResult) -> None:
        with self._book:
            self.costs.add(
                Usage(cost_usd=result.cost_usd, model=self.provider.name), stage=STAGE
            )

    def _book_failure(self, exc: ProviderError) -> None:
        with self._book:
            self.costs.add_failure(exc.usage, stage=STAGE)

    def _speak(self, text: str, out: Path, prev: str | None, nxt: str | None) -> AudioResult:
        pieces = chunks(text)
        if len(pieces) == 1:
            return self._call(text, out, prev, nxt)
        parts: list[Path] = []
        results: list[AudioResult] = []
        for n, piece in enumerate(pieces):
            part = out.with_name(f"{out.stem}.{n}{out.suffix}")
            results.append(
                self._call(
                    piece,
                    part,
                    prev if n == 0 else pieces[n - 1],
                    nxt if n == len(pieces) - 1 else pieces[n + 1],
                )
            )
            parts.append(part)
        listing = concat_list(parts, out.with_suffix(".txt"))
        run_ffmpeg(
            self.tools,
            ["-y", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", out],
            what=f"join {out.name}",
        )
        for part in [*parts, listing]:
            part.unlink(missing_ok=True)
        return AudioResult(
            path=out,
            duration_s=probe(self.tools, out).duration_s,
            bytes_written=out.stat().st_size,
            chars_billed=sum(r.chars_billed for r in results),
            cost_usd=sum(r.cost_usd for r in results),
        )

    def scene(self, chapter: Chapter, scene_id: str, state: ChapterState) -> str:
        """Narrate one scene: `spoken`, `skipped`, or `failed`."""
        scene = next(s for s in chapter.scenes if s.scene_id == scene_id)
        if self._current(chapter, scene_id, state):
            return "skipped"
        text = speakable(scene.narration)
        prev, nxt = self.context[scene_id] if self.config.tts.send_context else (None, None)
        out = self.layout.audio_path(chapter.chapter_id, scene_id)
        audio = state.scenes[scene_id].audio
        last: Exception | None = None
        for _ in range(self.config.retry.max_attempts):
            try:
                result = self._speak(text, out, prev, nxt)
                check_clip(result, text)
            except AssetValidationError as exc:
                last = exc
                continue
            except ProviderQuotaExceeded:
                raise
            except ProviderError as exc:
                last = exc
                break
            audio.status = "done"
            audio.path = out.relative_to(self.layout.root).as_posix()
            audio.source_hash = self.manifest.hashes.audio.get(scene_id)
            audio.error = None
            audio.meta = {
                "duration_s": result.duration_s,
                "chars_billed": result.chars_billed,
                "cost_usd": result.cost_usd,
                "provider": self.provider.name,
            }
            return "spoken"
        audio.status = "failed"
        audio.error = str(last)[:500] if last else "failed"
        return "failed"

    # -- chapters ---------------------------------------------------------------------

    def left_to_speak(self, chapters: list[Chapter], states: dict[str, ChapterState]) -> int:
        return sum(
            len(speakable(s.narration))
            for c in chapters
            for s in c.scenes
            if not self._current(c, s.scene_id, states[c.chapter_id])
        )

    def check_quota(self, needed: int, result: TTSResult) -> None:
        if needed <= 0:
            return
        left = self.provider.remaining_quota_chars()
        if left is None:
            if self.provider.name != "kokoro":
                result.warnings.append(
                    f"{self.provider.name} could not report its remaining quota; going ahead"
                )
            return
        if left < needed:
            raise ProviderQuotaExceeded(
                f"{self.provider.name} has {left:,} characters left and this run needs "
                f"{needed:,}: top the plan up, or narrow the run with --chapters"
            )

    def run(
        self,
        chapters: list[Chapter],
        states: dict[str, ChapterState],
        *,
        scenes: set[str] | None = None,
    ) -> TTSResult:
        result = TTSResult()
        self.check_quota(self.left_to_speak(chapters, states), result)
        workers = max(1, min(self.provider.max_workers, self.config.concurrency.tts_workers))
        for index, chapter in enumerate(chapters):
            if index:
                self.check_quota(self.left_to_speak(chapters[index:], states), result)
            if self.costs.exceeded:
                raise BudgetExceededError(
                    f"--max-cost ${self.costs.max_usd:.2f} reached before "
                    f"{chapter.chapter_id}: raise it and resume"
                )
            state = states[chapter.chapter_id]
            wanted = [
                s.scene_id for s in chapter.scenes if scenes is None or s.scene_id in scenes
            ]
            lock = threading.Lock()

            def one(scene_id: str, chapter=chapter, state=state, lock=lock) -> str:
                outcome = self.scene(chapter, scene_id, state)
                with lock:
                    save_chapter(self.layout.chapter_state(chapter.chapter_id), state)
                self.progress(
                    "tts_scene",
                    {
                        "chapter_id": chapter.chapter_id,
                        "scene_id": scene_id,
                        "outcome": outcome,
                    },
                )
                return outcome

            with ThreadPoolExecutor(max_workers=workers) as pool:
                outcomes = list(pool.map(one, wanted))
            for scene_id, outcome in zip(wanted, outcomes, strict=True):
                if outcome == "spoken":
                    result.spoken += 1
                    result.chars += int(
                        state.scenes[scene_id].audio.meta.get("chars_billed", 0)
                    )
                elif outcome == "skipped":
                    result.skipped += 1
                else:
                    result.failed.append(scene_id)
            self.progress("tts_chapter", {"chapter_id": chapter.chapter_id})
        return result


__all__ = ["Narrator", "TTSResult", "check_clip", "chunks", "speakable"]
