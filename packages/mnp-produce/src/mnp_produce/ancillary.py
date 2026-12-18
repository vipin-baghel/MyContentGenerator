"""`thumbnail.jpg` and `characters.md`, beside the video. PRD 9.6.

**The thumbnail** is 1280x720, cut from the sharpest scene image showing the
protagonist — the highest variance of the Laplacian, the usual measure of
focus and detail — since leading with a soft or off-model protagonist is the
worst available choice. PRD 9.6 also wants each candidate to have scored at
or above `qa.min_similarity` in consistency QA; QA is not built, so every
image of the protagonist is a candidate, and `characters.md` says so. With
no image of the protagonist (a story whose protagonist is never drawn), the
sharpest scene image of all is used.

**The cast sheet** lists every character the bundle carries: name, tier and
role, identity cue, the scenes it appears in, and each look with its
appearance text and reference sheets (linked relative to `04_output/`, only
when drawn), then the consistency figures — none until QA exists, said so —
and the line PRD 6.2.1 requires: the story is AI-generated and was not
adapted from a source work, with the originality audit's own verdict.
"""

from __future__ import annotations

import io
from pathlib import Path

from mnp_core.infra.files import write_bytes, write_text
from mnp_core.models.bundle import BundleManifest
from mnp_core.models.script import Character, Script
from PIL import Image, ImageFilter, ImageOps, ImageStat

from mnp_produce.project import Layout
from mnp_produce.state import ChapterState

THUMBNAIL = (1280, 720)
#: The width an image is scored at: enough for detail, cheap at 720 images.
SCORE_WIDTH = 512
LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)
PROVENANCE = (
    "This story is AI-generated: a language model wrote it from a one-line premise. It "
    "was not adapted from any source work."
)


def protagonist(script: Script) -> Character | None:
    """The character whose role is protagonist, else the first principal."""
    for character in script.characters:
        if character.role == "protagonist":
            return character
    return next((c for c in script.characters if c.tier == "principal"), None)


def sharpness(path: Path) -> float:
    """The variance of the image's Laplacian, at `SCORE_WIDTH`."""
    with Image.open(path) as opened:
        grey = opened.convert("L")
    grey.thumbnail((SCORE_WIDTH, SCORE_WIDTH * 4))
    return ImageStat.Stat(grey.filter(LAPLACIAN)).var[0]


def _images(
    layout: Layout, script: Script, states: dict[str, ChapterState], character_id: str | None
) -> list[tuple[str, Path]]:
    found = []
    for chapter in script.chapters:
        state = states.get(chapter.chapter_id)
        if state is None:
            continue
        for scene in chapter.scenes:
            if character_id is not None and character_id not in scene.characters_in_scene:
                continue
            image = (
                state.scenes[scene.scene_id].image if scene.scene_id in state.scenes else None
            )
            if image is None or image.status != "done" or not image.path:
                continue
            path = layout.root / image.path
            if path.is_file():
                found.append((scene.scene_id, path))
    return found


def write_thumbnail(
    layout: Layout, script: Script, states: dict[str, ChapterState]
) -> tuple[Path, str] | None:
    """Write `thumbnail.jpg`; `(its path, the scene it was cut from)`, or None
    when no scene has an image."""
    lead = protagonist(script)
    candidates = _images(layout, script, states, lead.character_id if lead else None)
    if not candidates:
        candidates = _images(layout, script, states, None)
    if not candidates:
        return None
    scene_id, best = max(candidates, key=lambda item: sharpness(item[1]))
    with Image.open(best) as opened:
        picture = ImageOps.fit(opened.convert("RGB"), THUMBNAIL, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=92)
    out = layout.output / "thumbnail.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_bytes(out, buffer.getvalue())
    return out, scene_id


def characters_md(
    layout: Layout,
    script: Script,
    manifest: BundleManifest | None,
    *,
    qa_ran: bool = False,
) -> str:
    appearances: dict[str, int] = {}
    for scene in script.scenes:
        for cid in scene.characters_in_scene:
            appearances[cid] = appearances.get(cid, 0) + 1
    originality = manifest.gates.originality if manifest is not None else "not_checked"
    lines = [
        f"# {script.title} — cast",
        "",
        f"> {PROVENANCE} Originality audit: `{originality}`.",
        "",
    ]
    lead = protagonist(script)
    for character in script.characters:
        role = f", {character.role}" if character.role else ""
        star = (
            " — the protagonist" if lead and lead.character_id == character.character_id else ""
        )
        lines += [
            f"## {character.name}{star}",
            "",
            f"`{character.character_id}` · {character.tier}{role} · in "
            f"{appearances.get(character.character_id, 0)} scene(s)",
            "",
            f"Identity cue: {character.identity_cue}",
            "",
        ]
        looks = [(v.variant_id, v.from_chapter, v.appearance) for v in character.variants] or [
            (
                "v1",
                script.chapters[0].chapter_id if script.chapters else "ch_01",
                character.appearance,
            )
        ]
        for variant_id, from_chapter, appearance in looks:
            lines += [f"### {variant_id}, from {from_chapter}", "", appearance, ""]
            sheets = []
            for view in ("bust", "body"):
                path = layout.sheet_path(character.character_id, variant_id, view)
                if path.is_file():
                    rel = Path("..") / path.relative_to(layout.root)
                    sheets.append(f"![{character.name} {variant_id} {view}]({rel.as_posix()})")
            if sheets:
                lines += [" ".join(sheets), ""]
    lines += [
        "## Consistency",
        "",
        "Measured by consistency QA."
        if qa_ran
        else "Not measured: consistency QA (PRD 8.6) is not built yet, so no image was "
        "scored against its reference sheet, and the thumbnail was chosen by sharpness alone.",
        "",
    ]
    return "\n".join(lines)


def write_characters(layout: Layout, script: Script, manifest: BundleManifest | None) -> Path:
    out = layout.output / "characters.md"
    write_text(out, characters_md(layout, script, manifest))
    return out


__all__ = [
    "PROVENANCE",
    "characters_md",
    "protagonist",
    "sharpness",
    "write_characters",
    "write_thumbnail",
]
