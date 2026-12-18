"""A production project: one directory per production of a bundle. PRD 5.2, 5.3.

    projects/<bundle_id>_run<N>_<timestamp>/
      run.json                  production state (state.py)
      config.resolved.yaml      the effective config (it holds no secret)
      source_bundle.json        a copy of the consumed bundle.json
      01_script/script.json     a verbatim copy of the consumed contract
      02_audio/ch_NN/scene_NNNN.mp3
      03_images/_characters/<character_id>/<variant>_<view>.jpg
      03_images/ch_NN/scene_NNNN.jpg  (and scene_NNNN_motion.mp4, a motion clip)
      04_output/                the deliverables
      05_work/                  intermediates, pruned per chapter
      06_state/ch_NN.json       per-scene asset status (state.py)
      logs/                     run.log, ffmpeg/

One bundle may be produced many times — another voice, another image
provider — each into its own project. The bundle itself is read-only here.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mnp_core.infra.errors import ConfigError
from mnp_core.infra.files import write_text

from mnp_produce.bundle_reader import Bundle

_SLUG = re.compile(r"[^a-z0-9]+")


def slug(text: str, max_len: int = 40) -> str:
    """A lowercase, filesystem-safe slug of `text`, at most `max_len` long."""
    out = _SLUG.sub("_", text.lower()).strip("_")
    return (out[:max_len].rstrip("_") or "untitled") if max_len else out


def default_project_dir(
    root: Path, bundle_id: str, *, timestamp: bool = True, now: datetime | None = None
) -> Path:
    """`<root>/<bundle_id>_run<N>[_<timestamp>]`, N the next unused run index
    for that bundle under `root` (PRD 5.3)."""
    pattern = re.compile(rf"^{re.escape(bundle_id)}_run(\d+)(?:_|$)")
    taken = []
    if root.is_dir():
        for child in root.iterdir():
            match = pattern.match(child.name)
            if match:
                taken.append(int(match.group(1)))
    n = max(taken, default=0) + 1
    name = f"{bundle_id}_run{n}"
    if timestamp:
        name += "_" + (now or datetime.now()).strftime("%Y%m%d_%H%M")
    return root / name


@dataclass(frozen=True)
class Layout:
    """Where everything in a project lives."""

    root: Path

    @property
    def run_json(self) -> Path:
        return self.root / "run.json"

    @property
    def config_resolved(self) -> Path:
        return self.root / "config.resolved.yaml"

    @property
    def source_bundle(self) -> Path:
        return self.root / "source_bundle.json"

    @property
    def script(self) -> Path:
        return self.root / "01_script" / "script.json"

    @property
    def audio(self) -> Path:
        return self.root / "02_audio"

    @property
    def images(self) -> Path:
        return self.root / "03_images"

    @property
    def characters(self) -> Path:
        return self.images / "_characters"

    @property
    def output(self) -> Path:
        return self.root / "04_output"

    @property
    def chapters_out(self) -> Path:
        return self.output / "chapters"

    @property
    def work(self) -> Path:
        return self.root / "05_work"

    @property
    def state(self) -> Path:
        return self.root / "06_state"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def audio_path(self, chapter_id: str, scene_id: str) -> Path:
        return self.audio / chapter_id / f"scene_{scene_id}.mp3"

    def image_path(self, chapter_id: str, scene_id: str) -> Path:
        return self.images / chapter_id / f"scene_{scene_id}.jpg"

    def motion_path(self, chapter_id: str, scene_id: str) -> Path:
        return self.images / chapter_id / f"scene_{scene_id}_motion.mp4"

    def sheet_path(self, character_id: str, variant_id: str, view: str) -> Path:
        return self.characters / character_id / f"{variant_id}_{view}.jpg"

    def clip_path(self, chapter_id: str, scene_id: str) -> Path:
        return self.work / chapter_id / f"scene_{scene_id}.mp4"

    def chapter_render(self, chapter_id: str) -> Path:
        """The pre-loudness chapter render (PRD 9.3)."""
        return self.work / f"{chapter_id}.mp4"

    def chapter_state(self, chapter_id: str) -> Path:
        return self.state / f"{chapter_id}.json"

    def directories(self) -> list[Path]:
        return [
            self.script.parent,
            self.audio,
            self.characters,
            self.chapters_out,
            self.work,
            self.state,
            self.logs / "ffmpeg",
        ]


def holds_project(path: Path) -> bool:
    return (path / "run.json").is_file()


def create_project(
    layout: Layout, bundle: Bundle, resolved_config: str, *, resume: bool, force: bool
) -> None:
    """Make the project's directories and copy in what it consumes.

    An existing project is refused unless `--resume` (continue it) or
    `--force` (proceed through it) — PRD 5.3 — and a directory holding
    anything that is not a project is refused either way: production never
    writes into a folder it did not make."""
    root = layout.root
    if root.exists() and not root.is_dir():
        raise ConfigError(f"{root} exists and is not a directory")
    if root.is_dir() and any(root.iterdir()):
        if not holds_project(root):
            raise ConfigError(
                f"{root} is not empty and holds no production (no run.json): choose "
                "another --output"
            )
        if not (resume or force):
            raise ConfigError(
                f"{root} already holds a production: pass --resume to continue it, or "
                "--force to proceed through what a change invalidates"
            )
    for directory in layout.directories():
        directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle.path / "script.json", layout.script)
    shutil.copyfile(bundle.path / "bundle.json", layout.source_bundle)
    write_text(layout.config_resolved, resolved_config)


__all__ = ["Layout", "create_project", "default_project_dir", "holds_project", "slug"]
