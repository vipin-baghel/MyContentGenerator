"""One production run: Stages 2-4 over a project. PRD 4.1, 5.4, 10.3-10.5.

    narration (2) -> reference sheets (3a) -> scene images (3b) -> assembly (4)

The project is created, or continued with `--resume`. A continued project
must hold the same story (`bundle_id`): a different story needs a new
project. Work already done is skipped by each stage when what it was made
from is unchanged — the bundle's per-artifact hashes and the config hashes
of PRD 10.4 — and a config change that would remake finished work needs
`--force`, so a stray flag cannot quietly redo hours of it.

Failures are scoped per chapter (PRD 10.3): a failed scene is marked and
the chapter goes on; a chapter with more than 20% of its scenes failed is
not assembled; more than 25% of the chapters failing aborts the run as
systemic. A reference sheet that cannot be made stops Stage 3 unless
`--allow-missing-refs`.

Spend is booked for every attempt in one `CostTracker`, and `--max-cost`
stops the run at a chapter boundary (PRD 10.5).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ConfigError, RenderError

from mnp_produce import __version__
from mnp_produce.assembly import assemble_chapter, publish
from mnp_produce.bundle_reader import Bundle
from mnp_produce.config import ProduceConfig, config_hashes, resolved_yaml
from mnp_produce.estimate import sheet_count
from mnp_produce.images import Illustrator
from mnp_produce.media.probe import Tools
from mnp_produce.motion import Animator, MotionStageResult, motion_scenes
from mnp_produce.plan import image_groups, select_chapters, select_scenes
from mnp_produce.project import Layout, create_project, holds_project
from mnp_produce.providers.image.base import get_image_provider
from mnp_produce.providers.readiness import voice_id as resolve_voice
from mnp_produce.providers.tts.base import get_tts_provider
from mnp_produce.providers.video.fal import get_motion_provider
from mnp_produce.state import (
    ChapterState,
    RunState,
    fresh_chapters,
    load_chapter,
    load_run,
    save_run,
)
from mnp_produce.tts import Narrator

#: A chapter with more failed scenes than this share is not assembled.
CHAPTER_FAIL_SHARE = 0.20
#: More failed chapters than this share aborts the run.
RUN_FAIL_SHARE = 0.25

#: What a change in each config group remakes (PRD 10.4), for `--force`'s refusal.
INVALIDATES = {
    "tts": ("tts", "all audio and every clip"),
    "image": ("images", "every sheet, every scene image and every clip"),
    "conditioning": ("images", "every reference-conditioned scene image and its clip"),
    "clips": ("assembly", "every clip and chapter render (no spend)"),
    "audio": ("assembly", "the loudness pass"),
    "motion": ("motion", "every motion clip and its scene's clip"),
}

Progress = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


@dataclass
class RunOptions:
    stages: tuple[str, ...]
    chapters: str | None = None
    scenes: str | None = None
    resume: bool = False
    force: bool = False
    voice: str | None = None
    allow_missing_refs: bool = False
    review_characters: bool = False
    loudnorm: bool = True


@dataclass
class RunSummary:
    project: Path
    stopped_for_review: bool = False
    narrated: int = 0
    images: int = 0
    sheets: int = 0
    motion_clips: int = 0
    rendered: list[str] = field(default_factory=list)
    failed_chapters: list[str] = field(default_factory=list)
    published: int = 0
    final: Path | None = None
    warnings: list[str] = field(default_factory=list)
    spend: dict = field(default_factory=dict)
    #: Images asked of the operator and not supplied yet (the `manual`
    #: provider), and where they are listed; the run stops before assembly.
    waiting_for_images: int = 0
    requests: Path | None = None


class Reporter:
    """The run's events, in the vocabulary a supervising program reads (the
    one mnp-story's `--log-json` speaks, PRD 12.4): every event as it is,
    and for each unit of work a `progress` record — the stage, what it is on,
    `done` of `in_scope`, and the spend so far — plus a `heartbeat` at least
    every `HEARTBEAT_S` while nothing else is said (NFR18): one FFmpeg pass
    over a four-hour file is minutes of silence otherwise."""

    #: Which event counts a unit of which stage.
    UNITS: ClassVar[dict[str, str]] = {
        "tts_scene": "tts",
        "sheet": "characters",
        "image": "images",
        "motion_clip": "motion",
        "clip": "assembly",
        "chapter_published": "publish",
    }
    HEARTBEAT_S = 60.0

    def __init__(self, emit: Progress, costs: CostTracker) -> None:
        self.emit = emit
        self.costs = costs
        self.in_scope: dict[str, int] = {}
        self.done: dict[str, int] = {}
        self.stage = "run"
        self.detail = ""
        self.started = time.monotonic()
        self.stage_started = self.started
        self.last = self.started
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._beater = threading.Thread(target=self._beat, daemon=True)

    def start(self) -> None:
        self._beater.start()

    def stop(self) -> None:
        self._stop.set()

    def _beat(self) -> None:
        while not self._stop.wait(5.0):
            with self._lock:
                quiet = time.monotonic() - self.last
                if quiet < self.HEARTBEAT_S:
                    continue
                self.last = time.monotonic()
                fields = {
                    "stage": self.stage,
                    "detail": self.detail,
                    "stage_s": round(self.last - self.stage_started),
                    "elapsed_s": round(self.last - self.started),
                    "spent_usd": round(self.costs.total_usd, 4),
                }
            self.emit("heartbeat", fields)

    def __call__(self, event: str, fields: dict) -> None:
        with self._lock:
            self.last = time.monotonic()
            progress = None
            if event == "stage" and fields.get("status") == "running":
                self.stage = str(fields["stage"])
                self.stage_started = self.last
                self.detail = "started"
                progress = {"stage": self.stage, "detail": "started"}
            elif event in self.UNITS:
                stage = self.UNITS[event]
                if stage != self.stage:
                    self.stage, self.stage_started = stage, self.last
                self.done[stage] = self.done.get(stage, 0) + 1
                where = " ".join(
                    str(fields[k])
                    for k in ("chapter_id", "scene_id", "character_id")
                    if k in fields
                )
                self.detail = where
                progress = {"stage": stage, "detail": where}
            elif event in ("chapter_rendered", "merged", "loudness_measured"):
                self.detail = {
                    "chapter_rendered": f"rendered {fields.get('chapter_id', '')}",
                    "merged": "merged the chapters",
                    "loudness_measured": "measured the story's loudness",
                }[event]
                progress = {"stage": self.stage, "detail": self.detail}
            if progress is not None:
                stage = progress["stage"]
                if stage in self.done:
                    progress["done"] = self.done[stage]
                if stage in self.in_scope:
                    progress["in_scope"] = self.in_scope[stage]
                progress["spent_usd"] = round(self.costs.total_usd, 4)
                progress["calls"] = self.costs.calls
        self.emit(event, fields)
        if progress is not None:
            self.emit("progress", progress)


def _restore_spend(costs: CostTracker, prior: dict) -> None:
    """Fold a resumed project's earlier spend into this run's tracker, so
    `--max-cost` counts it: without this the second half of a production
    could spend the whole budget again."""
    costs.total_usd += float(prior.get("total_usd", 0.0))
    costs.assumed_usd += float(prior.get("assumed_usd", 0.0))
    for name in ("calls", "failed_calls", "unknown_cost_calls"):
        setattr(costs, name, getattr(costs, name) + int(prior.get(name, 0)))
    for stage, usd in (prior.get("by_stage") or {}).items():
        costs.by_stage[stage] += float(usd)


class ProductionRun:
    def __init__(
        self,
        bundle: Bundle,
        config: ProduceConfig,
        layout: Layout,
        tools: Tools,
        options: RunOptions,
        *,
        progress: Progress = _quiet,
    ) -> None:
        self.bundle = bundle
        self.config = config
        self.layout = layout
        self.tools = tools
        self.options = options
        self.progress = progress
        voice = resolve_voice(options.voice) if config.tts.provider == "elevenlabs" else ""
        self.hashes = config_hashes(config, voice_id=voice)
        self.costs = CostTracker(max_usd=config.cost.max_usd)
        self.run_state: RunState | None = None
        self.states: dict[str, ChapterState] = {}

    # -- the project ---------------------------------------------------------------------

    def open(self) -> None:
        layout, bundle = self.layout, self.bundle
        existing = holds_project(layout.root)
        if existing:
            state = load_run(layout.run_json)
            if state.bundle_id != bundle.bundle_id:
                raise ConfigError(
                    f"{layout.root} produces {state.bundle_id}, not {bundle.bundle_id}: a "
                    "different story needs a new project"
                )
            self._check_config(state)
        create_project(
            layout,
            bundle,
            resolved_yaml(self.config),
            resume=self.options.resume,
            force=self.options.force,
        )
        if existing:
            state = load_run(layout.run_json)
            _restore_spend(self.costs, state.spend)
            state.config_hashes = self.hashes
            state.source_manifest_hash = bundle.manifest.manifest_hash
            state.source_verdict = bundle.verdict
        else:
            state = RunState(
                project=layout.root.name,
                bundle_id=bundle.bundle_id,
                bundle_path=str(bundle.path),
                source_manifest_hash=bundle.manifest.manifest_hash,
                source_verdict=bundle.verdict,
                config_hashes=self.hashes,
            )
        state.chapters = {
            c.chapter_id: state.chapters.get(c.chapter_id, "pending")
            for c in bundle.script.chapters
        }
        self.run_state = state
        fresh = fresh_chapters(bundle.script)
        for chapter in bundle.script.chapters:
            loaded = load_chapter(layout.chapter_state(chapter.chapter_id), chapter.chapter_id)
            # Scenes added since keep a fresh entry; scenes removed are dropped.
            for scene_id, scene_state in fresh[chapter.chapter_id].scenes.items():
                loaded.scenes.setdefault(scene_id, scene_state)
            for scene_id in list(loaded.scenes):
                if scene_id not in fresh[chapter.chapter_id].scenes:
                    del loaded.scenes[scene_id]
            self.states[chapter.chapter_id] = loaded
        self._save()

    def _check_config(self, state: RunState) -> None:
        changed = [
            group
            for group, digest in self.hashes.items()
            if state.config_hashes.get(group) not in (None, digest)
        ]
        done = {k for k, v in state.stages.items() if v == "done"}
        stale = [g for g in changed if INVALIDATES[g][0] in done]
        if stale and not self.options.force:
            lines = "; ".join(
                f"{g} settings changed: remakes {INVALIDATES[g][1]}" for g in stale
            )
            raise ConfigError(f"{lines}. Pass --force to proceed through it")

    def _save(self) -> None:
        assert self.run_state is not None
        self.run_state.spend = self.costs.record()
        save_run(self.layout.run_json, self.run_state)

    def _stage(self, name: str, status: str) -> None:
        assert self.run_state is not None
        self.run_state.stages[name] = status  # type: ignore[assignment]
        self._save()
        self.progress("stage", {"stage": name, "status": status})

    # -- the run -------------------------------------------------------------------------

    def execute(self) -> RunSummary:
        if self.run_state is None:
            self.open()
        assert self.run_state is not None
        script, opts = self.bundle.script, self.options
        summary = RunSummary(project=self.layout.root)
        chapters = select_chapters(script, opts.chapters)
        scenes = select_scenes(script, opts.scenes)
        reporter = Reporter(self.progress, self.costs)
        wanted = [
            s for c in chapters for s in c.scenes if scenes is None or s.scene_id in scenes
        ]
        reporter.in_scope = {
            "tts": len(wanted),
            "images": sum(
                len(image_groups(c, self.config.image.scenes_per_image)) for c in chapters
            ),
            "characters": sheet_count(script, self.config),
            "motion": sum(
                len(motion_scenes(script, self.config).get(c.chapter_id, [])) for c in chapters
            ),
            "assembly": sum(len(c.scenes) for c in chapters),
            "publish": len(script.chapters),
        }
        self.progress = reporter
        reporter.start()
        try:
            return self._execute(script, opts, summary, chapters, scenes)
        finally:
            reporter.stop()

    def _illustrate(self, illustrator, opts, summary, chapters, scenes) -> bool:
        """Stage 3: sheets, then scenes. True when it stopped — for review, or
        waiting for images the operator makes (`manual`)."""
        from mnp_produce.images import ImagesResult

        images = ImagesResult()
        self._stage("characters", "running")
        illustrator.draw_sheets(images)
        summary.sheets = images.sheets
        self._stage("characters", "pending" if images.pending else "done")
        if images.pending and (opts.review_characters or "images" not in opts.stages):
            return self._wait_for_images(images, summary)
        if opts.review_characters:
            summary.stopped_for_review = True
            summary.warnings += images.warnings
            summary.spend = self.costs.record()
            self.progress("run.finish", {"stopped_for_review": True})
            return True
        if "images" in opts.stages:
            self._stage("images", "running")
            for chapter in chapters:
                illustrator.draw_chapter(
                    chapter, self.states[chapter.chapter_id], images, scenes=scenes
                )
                self._save()
            summary.images = images.drawn
            if images.failed:
                summary.warnings.append(f"{len(images.failed)} scene image(s) failed")
            if images.pending:
                return self._wait_for_images(images, summary)
            self._stage("images", "done" if not images.failed else "failed")
        summary.warnings += images.warnings
        self._clear_requests()
        return False

    def _wait_for_images(self, images, summary) -> bool:
        """Write every request and stop: nothing after the images can be made
        without them, and nothing has been spent on them."""
        from mnp_produce.providers.image.manual import write_requests

        path = write_requests(self.layout.images, images.pending)
        self._stage("images", "pending")
        summary.images = images.drawn
        summary.waiting_for_images = len(images.pending)
        summary.requests = path
        summary.warnings += images.warnings
        summary.warnings.append(
            f"waiting for {len(images.pending)} image(s): make them as {path} lists, save "
            "them in its folder, and run the production again"
        )
        self.run_state.warnings = summary.warnings[-200:]
        self._save()
        summary.spend = self.costs.record()
        self.progress(
            "run.finish",
            {
                "waiting_for_images": len(images.pending),
                "requests": str(path),
                "spent_usd": round(self.costs.total_usd, 4),
            },
        )
        return True

    def _clear_requests(self) -> None:
        """Every image is in: the last list of requests no longer applies."""
        from mnp_produce.providers.image.manual import INBOX, REQUESTS_JSON, REQUESTS_MD

        for name in (REQUESTS_MD, REQUESTS_JSON):
            (self.layout.images / INBOX / name).unlink(missing_ok=True)

    def _execute(self, script, opts, summary, chapters, scenes) -> RunSummary:
        assert self.run_state is not None
        self.progress(
            "run.start",
            {
                "project": str(self.layout.root),
                "bundle_id": script.bundle_id,
                "stages": list(opts.stages),
                "chapters": [c.chapter_id for c in chapters],
                "version": __version__,
            },
        )

        if "tts" in opts.stages:
            self._stage("tts", "running")
            provider = get_tts_provider(
                self.config.tts.provider, config=self.config, tools=self.tools, voice=opts.voice
            )
            narrator = Narrator(
                provider,
                tools=self.tools,
                layout=self.layout,
                script=script,
                manifest=self.bundle.manifest,
                config=self.config,
                costs=self.costs,
                progress=self.progress,
            )
            result = narrator.run(chapters, self.states, scenes=scenes)
            summary.narrated = result.spoken
            summary.warnings += result.warnings
            if result.failed:
                summary.warnings.append(f"{len(result.failed)} scene(s) could not be narrated")
            self._stage("tts", "done" if not result.failed else "failed")

        if "characters" in opts.stages or "images" in opts.stages:
            illustrator = Illustrator(
                get_image_provider(self.config.image.provider, config=self.config),
                layout=self.layout,
                script=script,
                manifest=self.bundle.manifest,
                config=self.config,
                costs=self.costs,
                allow_missing_refs=opts.allow_missing_refs,
                progress=self.progress,
            )
            try:
                if self._illustrate(illustrator, opts, summary, chapters, scenes):
                    return summary
            finally:
                # A server the provider started (a managed ComfyUI) stops here.
                close = getattr(illustrator.provider, "close", None)
                if close is not None:
                    close()

        if "motion" in opts.stages and self.config.motion.enabled:
            animator = Animator(
                get_motion_provider(self.config),
                tools=self.tools,
                layout=self.layout,
                script=script,
                config=self.config,
                costs=self.costs,
                progress=self.progress,
            )
            moved = MotionStageResult()
            self._stage("motion", "running")
            for chapter in chapters:
                animator.animate_chapter(
                    chapter, self.states[chapter.chapter_id], moved, scenes=scenes
                )
                self._save()
            summary.motion_clips = moved.made
            summary.warnings += moved.warnings
            self._stage("motion", "done" if not moved.failed else "failed")
        elif "motion" in opts.stages:
            # Off: recorded, not announced — a supervisor shows the pass only
            # on a run that makes it.
            self.run_state.stages["motion"] = "skipped"
            self._save()

        if "assembly" in opts.stages:
            self._stage("assembly", "running")
            for chapter in chapters:
                state = self.states[chapter.chapter_id]
                failed = sum(1 for s in state.scenes.values() if s.audio.status == "failed")
                if failed > CHAPTER_FAIL_SHARE * len(state.scenes):
                    self.run_state.chapters[chapter.chapter_id] = "failed"
                    summary.failed_chapters.append(chapter.chapter_id)
                    summary.warnings.append(
                        f"{chapter.chapter_id}: {failed} of {len(state.scenes)} scenes failed, "
                        "so it is not assembled"
                    )
                else:
                    try:
                        if assemble_chapter(
                            self.tools,
                            self.layout,
                            script,
                            self.bundle.manifest,
                            chapter,
                            state,
                            self.config,
                            progress=self.progress,
                            warnings=summary.warnings,
                        ):
                            summary.rendered.append(chapter.chapter_id)
                        self.run_state.chapters[chapter.chapter_id] = "done"
                    except RenderError as exc:
                        self.run_state.chapters[chapter.chapter_id] = "failed"
                        self.run_state.errors.append(f"{chapter.chapter_id}: {exc}"[:2000])
                        summary.failed_chapters.append(chapter.chapter_id)
                self._save()
                if len(summary.failed_chapters) > RUN_FAIL_SHARE * len(script.chapters):
                    self._stage("assembly", "failed")
                    raise RenderError(
                        f"{len(summary.failed_chapters)} of {len(script.chapters)} chapters "
                        "failed: stopped as systemic. The project resumes with --resume."
                    )
            published = publish(
                self.tools,
                self.layout,
                script,
                self.states,
                self.config,
                loudnorm=opts.loudnorm,
                progress=self.progress,
                manifest=self.bundle.manifest,
            )
            summary.published = len(published.published)
            summary.final = published.final
            summary.warnings += published.warnings
            whole = summary.published == len(script.chapters)
            self._stage(
                "assembly", "done" if whole and not summary.failed_chapters else "pending"
            )

        self.run_state.warnings = summary.warnings[-200:]
        self._save()
        summary.spend = self.costs.record()
        self.progress(
            "run.finish",
            {
                "final": str(summary.final) if summary.final else None,
                "published": summary.published,
                "failed_chapters": summary.failed_chapters,
                "spent_usd": round(self.costs.total_usd, 4),
            },
        )
        return summary


__all__ = ["ProductionRun", "RunOptions", "RunSummary"]
