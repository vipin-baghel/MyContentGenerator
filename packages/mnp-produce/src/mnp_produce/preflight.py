"""Everything checked before production spends anything. PRD 2.1, 3.5, 11.3.

`validate` reports every check; `run` (and its `--dry-run`) refuses on the
first fatal one, with that check's own error and exit code — a bundle
problem is a `BundleError` (12), a missing FFmpeg a `DependencyError` (3),
too little disk a `DiskSpaceError` (8), anything about settings or providers
a `ConfigError` (2). Every check runs, so one invocation names every problem.
Nothing here makes a network call.
"""

from __future__ import annotations

import importlib.util
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.errors import (
    BundleError,
    ConfigError,
    DependencyError,
    DiskSpaceError,
    MnpError,
)

from mnp_produce.bundle_reader import Bundle, read_bundle
from mnp_produce.config import ProduceConfig
from mnp_produce.estimate import Estimate, estimate
from mnp_produce.media.probe import Tools, find_tools
from mnp_produce.providers.readiness import MAX_REFERENCES, image_readiness, tts_readiness

#: What each image provider can condition one scene on (the one table).
MAX_REFERENCE_IMAGES = MAX_REFERENCES


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    #: The error a run refuses with when this check fails; None for a warning.
    error: MnpError | None = None

    @property
    def fatal(self) -> bool:
        return not self.ok and self.error is not None

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "ok": self.ok,
            "fatal": self.fatal,
            "detail": self.detail,
            "error": type(self.error).__name__ if self.fatal else None,
        }


@dataclass
class Preflight:
    checks: list[Check] = field(default_factory=list)
    bundle: Bundle | None = None
    tools: Tools | None = None
    estimate: Estimate | None = None

    def add(self, name: str, ok: bool, detail: str, error: MnpError | None = None) -> None:
        self.checks.append(Check(name, ok, detail, None if ok else error))

    @property
    def fatal(self) -> list[Check]:
        return [c for c in self.checks if c.fatal]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and not c.fatal]

    def raise_first(self) -> None:
        for check in self.checks:
            if check.fatal:
                assert check.error is not None
                raise check.error


def _free_bytes(where: Path) -> int:
    probe = where
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def run_preflight(
    story: Path,
    config: ProduceConfig,
    *,
    stages: tuple[str, ...],
    project_dir: Path,
    voice: str | None = None,
    keep_work: bool = False,
) -> Preflight:
    """Every check for producing `story` into `project_dir` under `config`,
    for the `stages` this run will do."""
    found = Preflight()

    try:
        bundle = read_bundle(story)
    except BundleError as exc:
        found.add("bundle", False, str(exc), exc)
        bundle = None
    else:
        found.bundle = bundle
        found.add(
            "bundle",
            True,
            f"{bundle.bundle_id}: contract valid, stamp current, verdict {bundle.verdict}",
        )
        if bundle.verdict == "pass_with_warnings":
            found.add(
                "verdict",
                False,
                "pass_with_warnings: production goes ahead; the story's warnings are in "
                "its validation report",
            )

    if "assembly" in stages:
        try:
            found.tools = find_tools()
        except DependencyError as exc:
            found.add("ffmpeg", False, str(exc), exc)
        else:
            found.add("ffmpeg", True, found.tools.version)

    if "tts" in stages:
        tts = tts_readiness(config.tts.provider, voice=voice, config=config)
        found.add(
            "tts",
            tts.ready,
            f"{tts.label}: {tts.detail}",
            ConfigError(f"TTS provider {tts.name}: {tts.detail}"),
        )

    image_stage = "images" in stages or "characters" in stages
    if image_stage:
        image = image_readiness(config.image.provider, config=config)
        found.add(
            "image provider",
            image.ready,
            f"{image.label}: {image.detail}",
            ConfigError(f"image provider {image.name}: {image.detail}"),
        )
        refs = MAX_REFERENCE_IMAGES.get(config.image.provider, 0)
        wants = config.characters.conditioning.max_refs_per_scene
        conditioned = (
            config.characters.enabled and config.characters.reference_mode == "ip_adapter"
        )
        if conditioned and image.ready and refs == 0:
            found.add(
                "references",
                False,
                f"{config.image.provider} takes no reference images, which reference_mode "
                "ip_adapter needs; use --reference-mode seed_lock or prompt_only",
                ConfigError(f"{config.image.provider} cannot condition on reference images"),
            )
        elif conditioned and image.ready and wants > refs:
            # A warning, not a refusal: the most prominent characters' sheets
            # are used, as max_refs_per_scene itself cuts (images.references).
            found.add(
                "references",
                False,
                f"characters.conditioning.max_refs_per_scene is {wants}, but "
                f"{config.image.provider} conditions a scene on at most {refs}: the "
                f"{'most prominent character' if refs == 1 else f'{refs} most prominent'} "
                "of each scene is referenced, the rest drawn from the prompt",
            )
        if config.characters.enabled and config.characters.qa.enabled:
            have_qa = importlib.util.find_spec("open_clip") is not None
            if not have_qa:
                # A missing optional dependency never fails a run (PRD 3.5).
                found.add(
                    "consistency QA",
                    False,
                    "the [qa] extra is not installed, so consistency QA is off for this "
                    "run: pip install 'mnp-produce[qa]'",
                )

    if "motion" in stages and config.motion.enabled:
        motion = image_readiness("fal")
        found.add(
            "motion",
            motion.ready,
            f"motion clips through {config.motion.endpoint}: {motion.detail}",
            ConfigError(f"motion clips: {motion.detail}"),
        )

    if bundle is not None:
        tolerance = bundle.duration_tolerance
        found.estimate = estimate(
            bundle.script, config, tolerance=tolerance, keep_work=keep_work
        )
        projection = found.estimate.duration
        if projection is not None:
            advice = "" if projection.within else "; " + projection.advice()
            found.add(
                "duration",
                projection.within,
                f"projected {projection.final_s / 60:.1f} min against the target "
                f"{projection.target_s / 60:.1f} min ({projection.delta:+.1%}, tolerance "
                f"±{projection.tolerance:.0%}){advice}",
            )
        need = found.estimate.disk_needed
        free = _free_bytes(project_dir)
        gb = 1024**3
        found.add(
            "disk",
            free >= need,
            f"{free / gb:.1f} GB free where the project goes; this run needs about "
            f"{need / gb:.1f} GB with headroom",
            DiskSpaceError(
                f"{need / gb:.1f} GB needed at {project_dir}, {free / gb:.1f} GB free"
            ),
        )
    return found


__all__ = ["Check", "Preflight", "run_preflight"]
