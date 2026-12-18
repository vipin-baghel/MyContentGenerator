"""AI motion clips: a few scenes' stills animated. Between the scene images
(3b) and assembly (4). Off unless `motion.enabled` (`--motion`).

**Which scenes** (`motion_scenes`, the one rule `estimate` prices by too):
for each chapter, in order, its climax scenes (`select: climax`) and its
first scene (`opener`), at most `per_chapter`, then at most `max_clips` over
the whole story, in story order — chosen over the whole story whatever
chapters a run covers, so the same scenes always move. A scene whose image
is held across several scenes (`image.scenes_per_image`) does not move: its
move continues into the next scene.

**Each clip** is drawn from the scene's finished image, prompted with the
scene's image prompt and `motion.prompt_suffix`, seeded by the scene's seed.
It is kept under `03_images/ch_NN/scene_NNNN_motion.mp4` with the image's
source hash and the motion settings' (`config_hashes()["motion"]`), so a
redrawn image or another model makes it again and nothing else does. A clip
that fails, or that does not decode as at least half a second of video, is
a warning: the scene falls back to its still under Ken Burns, and the run
goes on. Failed calls are booked as every paid call is (PRD 10.5).

Assembly plays the clip at the start of its scene and continues on the
clip's last frame under a Ken Burns push (`media.clips.render_motion_clip`).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BAD_RESPONSE_ATTEMPTS,
    AssetValidationError,
    DependencyError,
    ProviderBadResponse,
    ProviderError,
)
from mnp_core.infra.retry import RetryConfig, call_with_retry
from mnp_core.models.results import Usage
from mnp_core.models.script import Chapter, Scene, Script

from mnp_produce.config import ProduceConfig, config_hashes
from mnp_produce.media.probe import Tools, probe
from mnp_produce.plan import image_groups
from mnp_produce.project import Layout
from mnp_produce.seeds import scene_seed
from mnp_produce.state import ChapterState, save_chapter

STAGE = "motion"
#: The shortest clip that counts as one.
MIN_CLIP_S = 0.5

Progress = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


def _key(*parts: object) -> str:
    text = json.dumps(parts, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def motion_scenes(script: Script, config: ProduceConfig) -> dict[str, list[Scene]]:
    """Chapter id -> the scenes that move, in order. Empty when off."""
    block = config.motion
    chosen: dict[str, list[Scene]] = {}
    if not block.enabled or block.per_chapter == 0:
        return chosen
    total = 0
    for chapter in script.chapters:
        alone = {
            group.lead.scene_id
            for group in image_groups(chapter, config.image.scenes_per_image)
            if len(group.scenes) == 1
        }
        picked: list[Scene] = []
        for n, scene in enumerate(chapter.scenes):
            wanted = ("climax" in block.select and scene.emphasis == "climax") or (
                "opener" in block.select and n == 0
            )
            if wanted and scene.scene_id in alone:
                picked.append(scene)
        picked = picked[: block.per_chapter]
        if block.max_clips:
            picked = picked[: max(0, block.max_clips - total)]
        total += len(picked)
        if picked:
            chosen[chapter.chapter_id] = picked
    return chosen


def motion_prompt(scene: Scene, config: ProduceConfig) -> str:
    parts = [scene.image_prompt, config.motion.prompt_suffix]
    return ", ".join(p.strip() for p in parts if p and p.strip())


@dataclass
class MotionStageResult:
    made: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Animator:
    """The motion stage over a run."""

    def __init__(
        self,
        provider,
        *,
        tools: Tools,
        layout: Layout,
        script: Script,
        config: ProduceConfig,
        costs: CostTracker,
        progress: Progress = _quiet,
    ) -> None:
        self.provider = provider
        self.tools = tools
        self.layout = layout
        self.script = script
        self.config = config
        self.costs = costs
        self.progress = progress
        self.chosen = motion_scenes(script, config)
        self.motion_hash = config_hashes(config)["motion"]
        self.retry = RetryConfig(
            max_attempts=config.retry.max_attempts,
            initial_wait_s=config.retry.initial_wait_s,
            max_wait_s=config.retry.max_wait_s,
            jitter_s=config.retry.jitter_s,
        )
        self._lock = threading.Lock()

    def in_scope(self, chapters: list[Chapter]) -> int:
        return sum(len(self.chosen.get(c.chapter_id, [])) for c in chapters)

    def _call(self, still, prompt: str, seed: int, out):
        bad = 0

        def attempt():
            nonlocal bad
            try:
                result = self.provider.animate(still, prompt, seed, out)
            except ProviderError as exc:
                with self._lock:
                    self.costs.add_failure(exc.usage, stage=STAGE)
                if isinstance(exc, ProviderBadResponse):
                    bad += 1
                    if bad >= BAD_RESPONSE_ATTEMPTS:
                        raise ProviderError(str(exc), usage=exc.usage) from exc
                raise
            with self._lock:
                self.costs.add(Usage(cost_usd=result.cost_usd, model=result.model), stage=STAGE)
            return result

        return call_with_retry(attempt, self.retry)

    def _seconds(self, out) -> float:
        """How long the clip runs; one that does not read as video is refused."""
        try:
            seconds = probe(self.tools, out).duration_s
        except DependencyError as exc:  # ffprobe could not read it
            raise AssetValidationError(f"{out.name} does not decode as video") from exc
        if seconds < MIN_CLIP_S:
            raise AssetValidationError(f"{out.name}: {seconds:.2f} s is not a motion clip")
        return seconds

    def animate_chapter(
        self,
        chapter: Chapter,
        state: ChapterState,
        result: MotionStageResult,
        *,
        scenes: set[str] | None = None,
    ) -> None:
        todo = [
            s
            for s in self.chosen.get(chapter.chapter_id, [])
            if scenes is None or s.scene_id in scenes
        ]

        def one(scene: Scene) -> None:
            assets = state.scenes[scene.scene_id]
            image = assets.image
            still = self.layout.root / image.path if image.path else None
            if image.status != "done" or still is None or not still.is_file():
                with self._lock:
                    result.warnings.append(
                        f"{scene.scene_id}: no finished image, so it does not move"
                    )
                return
            source = _key(image.source_hash, self.motion_hash)
            out = self.layout.motion_path(chapter.chapter_id, scene.scene_id)
            if (
                assets.motion.status == "done"
                and assets.motion.source_hash == source
                and (out.is_file())
            ):
                with self._lock:
                    result.skipped += 1
                return
            seed = scene_seed(
                self.script.bundle_id, scene.scene_id, self.config.image.seed_salt
            )
            try:
                made = self._call(still, motion_prompt(scene, self.config), seed, out)
                seconds = self._seconds(out)
            except (ProviderError, AssetValidationError) as exc:
                out.unlink(missing_ok=True)
                with self._lock:
                    assets.motion.status = "failed"
                    assets.motion.error = str(exc)[:500]
                    result.failed.append(scene.scene_id)
                    result.warnings.append(
                        f"{scene.scene_id}: no motion clip ({exc}); its still moves instead"
                    )
                return
            with self._lock:
                assets.motion.status = "done"
                assets.motion.source_hash = source
                assets.motion.path = out.relative_to(self.layout.root).as_posix()
                assets.motion.error = None
                assets.motion.meta = {
                    "duration_s": seconds,
                    "model": made.model,
                    "cost_usd": made.cost_usd,
                    "seed": seed,
                }
                result.made += 1
                save_chapter(self.layout.chapter_state(chapter.chapter_id), state)
            self.progress(
                "motion_clip", {"chapter_id": chapter.chapter_id, "scene_id": scene.scene_id}
            )

        with ThreadPoolExecutor(max_workers=self.config.concurrency.image_workers) as pool:
            list(pool.map(one, todo))
        save_chapter(self.layout.chapter_state(chapter.chapter_id), state)


__all__ = ["Animator", "MotionStageResult", "motion_prompt", "motion_scenes"]
