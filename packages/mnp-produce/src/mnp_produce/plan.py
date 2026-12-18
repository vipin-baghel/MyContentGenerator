"""What a run works on: chapter and scene selection, and image groups.
PRD 8.7, 11.3.

`--chapters 1-3,7` and `--scenes 0004-0010,0097a` narrow a run. Chapters are
named by their position (1-based) or their id; scenes by id, ranges taken in
script order between two ids that exist.

`image.scenes_per_image > 1` holds one image across up to N consecutive
scenes, the Ken Burns move continuing across the span. Only adjacent scenes
of one chapter sharing the same `characters_in_scene` and the same
`beat_index` may share; a beat change always forces a new image (PRD 8.7).
"""

from __future__ import annotations

from dataclasses import dataclass

from mnp_core.infra.errors import ConfigError
from mnp_core.models.script import Chapter, Scene, Script


def select_chapters(script: Script, spec: str | None) -> list[Chapter]:
    """The chapters `spec` names, in script order; all of them for None."""
    chapters = list(script.chapters)
    if not spec or not spec.strip():
        return chapters
    by_id = {c.chapter_id: i for i, c in enumerate(chapters)}
    wanted: set[int] = set()
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        ends = []
        for end in (lo, hi) if sep else (lo,):
            end = end.strip()
            if end in by_id:
                ends.append(by_id[end])
            elif end.isdigit() and 1 <= int(end) <= len(chapters):
                ends.append(int(end) - 1)
            else:
                raise ConfigError(
                    f"--chapters {spec!r}: {end!r} is neither a chapter number "
                    f"(1-{len(chapters)}) nor a chapter id"
                )
        a, b = ends[0], ends[-1]
        if b < a:
            raise ConfigError(f"--chapters {spec!r}: {part!r} runs backwards")
        wanted.update(range(a, b + 1))
    return [c for i, c in enumerate(chapters) if i in wanted]


def select_scenes(script: Script, spec: str | None) -> set[str] | None:
    """The scene ids `spec` names; None (every scene) for no spec."""
    if not spec or not spec.strip():
        return None
    order = [s.scene_id for s in script.scenes]
    index = {sid: i for i, sid in enumerate(order)}
    wanted: set[str] = set()
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        ends = [lo.strip(), hi.strip()] if sep else [lo.strip()]
        for end in ends:
            if end not in index:
                raise ConfigError(f"--scenes {spec!r}: no scene {end!r} in this bundle")
        a, b = index[ends[0]], index[ends[-1]]
        if b < a:
            raise ConfigError(f"--scenes {spec!r}: {part!r} runs backwards")
        wanted.update(order[a : b + 1])
    return wanted


@dataclass(frozen=True)
class ImageGroup:
    """Consecutive scenes drawn from one image: its first scene names it."""

    chapter_id: str
    scenes: tuple[Scene, ...]

    @property
    def lead(self) -> Scene:
        return self.scenes[0]


def image_groups(chapter: Chapter, scenes_per_image: int) -> list[ImageGroup]:
    groups: list[list[Scene]] = []
    for scene in chapter.scenes:
        last = groups[-1] if groups else None
        if (
            last is not None
            and len(last) < scenes_per_image
            and last[-1].characters_in_scene == scene.characters_in_scene
            and last[-1].beat_index == scene.beat_index
        ):
            last.append(scene)
        else:
            groups.append([scene])
    return [ImageGroup(chapter.chapter_id, tuple(g)) for g in groups]


__all__ = ["ImageGroup", "image_groups", "select_chapters", "select_scenes"]
