"""Production state: `run.json` and `06_state/ch_NN.json`. PRD 5.4, 10.4.

Split, to avoid write amplification: at 960 scenes, rewriting one file after
every scene writes megabytes hundreds of times. `run.json` holds the run —
the consumed bundle, the config hashes, stage and chapter statuses, spend,
errors — and is rewritten at each chapter transition; each chapter's file
holds every scene's assets, each with **the bundle hash it was produced
from**, which is what §10.4's invalidation compares, and is rewritten after
each scene. Both are written atomically (`mnp_core.infra.files.write_text`).

Neither program reads the other's state.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from mnp_core.infra.errors import ConfigError
from mnp_core.infra.files import write_text
from mnp_core.models.script import Script
from pydantic import BaseModel, ConfigDict, Field

STATE_VERSION = 1

AssetStatus = Literal["pending", "done", "failed", "placeholder"]
StageStatus = Literal["pending", "running", "done", "failed", "skipped"]
STAGES = ("tts", "characters", "images", "motion", "assembly")


def _now() -> datetime:
    return datetime.now(UTC)


class _State(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Asset(_State):
    """One produced file and what it was produced from."""

    status: AssetStatus = "pending"
    #: The bundle hash (or config-derived key) this asset was made from: the
    #: scene's `hashes.audio` for audio, `hashes.images` for an image,
    #: `hashes.scenes` for a clip. Compared on resume (PRD 10.4).
    source_hash: str | None = None
    #: Relative to the project root.
    path: str | None = None
    #: What making it reported: duration, characters billed, seed, score, cost.
    meta: dict = Field(default_factory=dict)
    error: str | None = None


class SceneState(_State):
    audio: Asset = Field(default_factory=Asset)
    image: Asset = Field(default_factory=Asset)
    #: An AI motion clip of the scene's image, when the scene was chosen to move.
    motion: Asset = Field(default_factory=Asset)
    clip: Asset = Field(default_factory=Asset)


class ChapterState(_State):
    version: int = STATE_VERSION
    chapter_id: str
    #: Scene id -> its assets, in the chapter's order.
    scenes: dict[str, SceneState] = Field(default_factory=dict)
    #: The pre-loudness chapter render, and the published (post-loudness) one.
    render: Asset = Field(default_factory=Asset)
    published: Asset = Field(default_factory=Asset)
    updated_at: datetime = Field(default_factory=_now)


class RunState(_State):
    version: int = STATE_VERSION
    project: str
    bundle_id: str
    #: The bundle as given on the command line.
    bundle_path: str
    #: The consumed manifest's seal, and its verdict when consumed.
    source_manifest_hash: str | None = None
    source_verdict: str = "pass"
    config_hashes: dict[str, str] = Field(default_factory=dict)
    stages: dict[str, StageStatus] = Field(
        default_factory=lambda: dict.fromkeys(STAGES, "pending")
    )
    chapters: dict[str, StageStatus] = Field(default_factory=dict)
    #: `CostTracker.record()`.
    spend: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


def _write(path: Path, model: BaseModel) -> None:
    write_text(path, model.model_dump_json(indent=2) + "\n")


def save_run(path: Path, state: RunState) -> None:
    state.updated_at = _now()
    _write(path, state)


def load_run(path: Path) -> RunState:
    try:
        return RunState.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"{path} does not exist: not a production project") from exc
    except ValueError as exc:
        raise ConfigError(f"{path} could not be read as production state: {exc}") from exc


def save_chapter(path: Path, state: ChapterState) -> None:
    state.updated_at = _now()
    _write(path, state)


def load_chapter(path: Path, chapter_id: str) -> ChapterState:
    """A chapter's state, or a fresh one when none was written yet."""
    if not path.is_file():
        return ChapterState(chapter_id=chapter_id)
    try:
        return ChapterState.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConfigError(f"{path} could not be read as chapter state: {exc}") from exc


def fresh_chapters(script: Script) -> dict[str, ChapterState]:
    """A pending state for every chapter and scene of `script`."""
    return {
        chapter.chapter_id: ChapterState(
            chapter_id=chapter.chapter_id,
            scenes={scene.scene_id: SceneState() for scene in chapter.scenes},
        )
        for chapter in script.chapters
    }


__all__ = [
    "STAGES",
    "Asset",
    "ChapterState",
    "RunState",
    "SceneState",
    "fresh_chapters",
    "load_chapter",
    "load_run",
    "save_chapter",
    "save_run",
]
