"""Stage 4: assembly and chapter rendering. PRD 9.

Per chapter (4a, 4b): every scene's clip — its image under the Ken Burns move,
its narration padded by the lead-in and tail-out, frame-aligned — rendered
`concurrency.render_workers` at a time; a title card; the chapter render in
`05_work/ch_NN.mp4`. Across the story (4c, 4d): the loudness measured over
every chapter's audio together and the same correction applied to each,
published to `04_output/chapters/`. Then (4e) the merge into
`04_output/final_video.mp4`, the captions, chapter markers, metadata and
transcript, and every output verified (PRD 9.7).

What it renders from is the chapter states the earlier stages wrote: each
scene's audio (with its measured `duration_s`) and image. A scene whose audio
is missing is dropped, its caption with it; a missing image takes the
previous scene's, zoomed deeper, or a dark card for a chapter's first scene
(PRD 10.3). Both are recorded as placeholders.

Work is skipped when what it was made from is unchanged: a clip whose scene
hash and clip settings match what it was rendered from, a chapter render
whose clips all match. That is the part of PRD 10.4 this stage owns.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.errors import RenderError
from mnp_core.infra.files import write_text
from mnp_core.models.bundle import BundleManifest
from mnp_core.models.script import Chapter, Script

from mnp_produce.ancillary import write_characters, write_thumbnail
from mnp_produce.captions import Cue, scene_cues, srt
from mnp_produce.config import ProduceConfig, config_hashes
from mnp_produce.media.audio import apply_loudness, burn_subtitles, measure_story
from mnp_produce.media.chapter import render_chapter, scene_starts
from mnp_produce.media.clips import ClipPlan, clip_frames, render_clip
from mnp_produce.media.ffmpeg import concat_list, run_ffmpeg
from mnp_produce.media.kenburns import Move, move_for
from mnp_produce.media.probe import Tools, probe
from mnp_produce.media.titlecard import busiest, draw_card, render_card
from mnp_produce.outputs import Published, write_outputs
from mnp_produce.plan import image_groups
from mnp_produce.project import Layout, slug
from mnp_produce.seeds import scene_seed
from mnp_produce.state import ChapterState, save_chapter
from mnp_produce.verify import require, verify_file

#: How much deeper a scene drawn from the previous scene's image zooms (PRD 10.3).
PLACEHOLDER_ZOOM = 1.12

Progress = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


@dataclass
class AssemblyResult:
    rendered: list[str] = field(default_factory=list)
    published: list[Published] = field(default_factory=list)
    final: Path | None = None
    warnings: list[str] = field(default_factory=list)


def _key(*parts: object) -> str:
    text = json.dumps(parts, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dark_card(path: Path, width: int, height: int) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (12, 12, 18)).save(path, "JPEG", quality=92)
    return path


@dataclass(frozen=True)
class _Planned:
    plan: ClipPlan
    #: The bundle hash and settings the clip is made from (what a resume compares).
    source: str


def plan_chapter(
    layout: Layout,
    script: Script,
    manifest: BundleManifest,
    chapter: Chapter,
    state: ChapterState,
    config: ProduceConfig,
    warnings: list[str],
) -> list[_Planned]:
    """The clips of one chapter, in order, from its states."""
    clip_hash = config_hashes(config)["clips"]
    fps = config.video.fps
    planned: list[_Planned] = []
    previous_image: Path | None = None
    group_of: dict[str, tuple[int, int, int]] = {}
    for group in image_groups(chapter, config.image.scenes_per_image):
        frames = []
        for scene in group.scenes:
            audio = state.scenes[scene.scene_id].audio
            frames.append(clip_frames(float(audio.meta.get("duration_s", 0.0)), config))
        total = sum(frames)
        at = 0
        for scene, n in zip(group.scenes, frames, strict=True):
            group_of[scene.scene_id] = (at, total, n)
            at += n
    position = 0
    for scene in chapter.scenes:
        assets = state.scenes[scene.scene_id]
        audio_path = layout.root / assets.audio.path if assets.audio.path else None
        if assets.audio.status != "done" or audio_path is None or not audio_path.is_file():
            warnings.append(f"{scene.scene_id}: no narration, so the scene is dropped")
            continue
        position += 1
        image_path = layout.root / assets.image.path if assets.image.path else None
        seed = scene_seed(script.bundle_id, scene.scene_id, config.image.seed_salt)
        move = move_for(position, seed, climax=scene.emphasis == "climax", config=config)
        placeholder = ""
        if (
            assets.image.status not in ("done", "placeholder")
            or image_path is None
            or (not image_path.is_file())
        ):
            if previous_image is not None:
                image_path = previous_image
                deeper = min(1.6, max(move.zoom_start, move.zoom_end) * PLACEHOLDER_ZOOM)
                move = Move(1.0, deeper, move.dx, move.dy)
                placeholder = "previous image"
            else:
                image_path = _dark_card(
                    layout.work / chapter.chapter_id / f"card_{scene.scene_id}.jpg",
                    config.image.width,
                    config.image.height,
                )
                placeholder = "dark card"
            warnings.append(f"{scene.scene_id}: no image; drawn from the {placeholder}")
        previous_image = image_path
        audio_s = float(assets.audio.meta.get("duration_s", 0.0))
        offset, total, frames = group_of[scene.scene_id]
        if placeholder:
            offset, total, frames = 0, None, clip_frames(audio_s, config)
        # A motion clip opens a scene drawn from its own image, alone in its
        # image group (a held move continues into the next scene).
        motion_path = layout.root / assets.motion.path if assets.motion.path else None
        motion = (
            motion_path
            if (
                not placeholder
                and assets.motion.status == "done"
                and motion_path is not None
                and motion_path.is_file()
                and total in (None, frames)
            )
            else None
        )
        plan = ClipPlan(
            scene_id=scene.scene_id,
            image=image_path,
            audio=audio_path,
            audio_s=audio_s,
            move=move,
            frames=frames,
            offset=offset,
            total=total,
            motion=motion,
        )
        source = _key(
            manifest.hashes.scenes.get(scene.scene_id),
            clip_hash,
            position,
            assets.audio.source_hash,
            assets.image.source_hash,
            placeholder,
            frames,
            offset,
            total,
            fps,
            # Only a scene that moves keys on its clip: every other key is as
            # it was before motion clips existed, so no render is redone.
            *([assets.motion.source_hash] if motion is not None else []),
        )
        planned.append(_Planned(plan, source))
    return planned


def _render_clips(
    tools: Tools,
    layout: Layout,
    chapter: Chapter,
    state: ChapterState,
    planned: list[_Planned],
    config: ProduceConfig,
    progress: Progress,
) -> None:
    def one(item: _Planned) -> tuple[str, float]:
        scene_id = item.plan.scene_id
        out = layout.clip_path(chapter.chapter_id, scene_id)
        clip = state.scenes[scene_id].clip
        if clip.status == "done" and clip.source_hash == item.source and out.is_file():
            return scene_id, float(clip.meta["duration_s"])
        seconds = render_clip(
            tools,
            item.plan,
            out,
            config=config,
            log=layout.logs / "ffmpeg" / f"{chapter.chapter_id}_scene_{scene_id}.log",
        )
        progress("clip", {"chapter_id": chapter.chapter_id, "scene_id": scene_id})
        return scene_id, seconds

    with ThreadPoolExecutor(max_workers=config.concurrency.render_workers) as pool:
        done = list(pool.map(one, planned))
    for (scene_id, seconds), item in zip(done, planned, strict=True):
        clip = state.scenes[scene_id].clip
        clip.status = "done"
        clip.source_hash = item.source
        clip.path = (
            layout.clip_path(chapter.chapter_id, scene_id).relative_to(layout.root).as_posix()
        )
        clip.meta = {"duration_s": seconds}


def assemble_chapter(
    tools: Tools,
    layout: Layout,
    script: Script,
    manifest: BundleManifest,
    chapter: Chapter,
    state: ChapterState,
    config: ProduceConfig,
    *,
    progress: Progress = _quiet,
    warnings: list[str] | None = None,
) -> bool:
    """4a and 4b for one chapter. True when it was rendered, False when its
    render was current already."""
    warnings = warnings if warnings is not None else []
    planned = plan_chapter(layout, script, manifest, chapter, state, config, warnings)
    if not planned:
        raise RenderError(f"{chapter.chapter_id}: no scene has narration, so nothing to render")
    number = script.chapters.index(chapter) + 1
    source = _key(
        [p.source for p in planned],
        chapter.title,
        number,
        config.chapters.title_cards,
        config.chapters.title_card_s,
        config.transitions.model_dump(mode="json"),
    )
    render_path = layout.chapter_render(chapter.chapter_id)
    if (
        state.render.status == "done"
        and state.render.source_hash == source
        and (render_path.is_file())
    ):
        return False
    _render_clips(tools, layout, chapter, state, planned, config, progress)
    save_chapter(layout.chapter_state(chapter.chapter_id), state)

    card_s = 0.0
    card = None
    work = layout.work / chapter.chapter_id
    if config.chapters.title_cards:
        still = busiest([p.plan.image for p in planned])
        png = draw_card(
            still,
            number,
            chapter.title,
            work / "title.png",
            width=config.video.width,
            height=config.video.height,
        )
        card = work / "title.mp4"
        card_s = render_card(
            tools,
            png,
            card,
            config=config,
            log=layout.logs / "ffmpeg" / f"{chapter.chapter_id}_title.log",
        )
    clips = [layout.clip_path(chapter.chapter_id, p.plan.scene_id) for p in planned]
    clip_s = [float(state.scenes[p.plan.scene_id].clip.meta["duration_s"]) for p in planned]
    crossfade = config.transitions.duration_s if config.transitions.type == "crossfade" else 0.0
    render_chapter(
        tools,
        card,
        clips,
        clip_s,
        render_path,
        work=work,
        config=config,
        log=layout.logs / "ffmpeg" / f"{chapter.chapter_id}_render.log",
    )
    starts = scene_starts(clip_s, card_s=card_s, crossfade_s=crossfade if len(clips) > 1 else 0)
    seconds = probe(tools, render_path).duration_s
    state.render.status = "done"
    state.render.source_hash = source
    state.render.path = render_path.relative_to(layout.root).as_posix()
    state.render.meta = {
        "duration_s": seconds,
        "card_s": card_s,
        "scene_starts": {p.plan.scene_id: at for p, at in zip(planned, starts, strict=True)},
    }
    if config.chapters.cleanup_scene_clips:
        for clip in clips:
            clip.unlink(missing_ok=True)
        for p in planned:
            state.scenes[p.plan.scene_id].clip.status = "pending"
    save_chapter(layout.chapter_state(chapter.chapter_id), state)
    progress("chapter_rendered", {"chapter_id": chapter.chapter_id, "duration_s": seconds})
    return True


def chapter_cues(chapter: Chapter, state: ChapterState, config: ProduceConfig) -> list[Cue]:
    """A chapter's captions, zero-based, from its render's recorded timeline."""
    starts = state.render.meta.get("scene_starts", {})
    lead = config.tts.lead_in_ms / 1000
    cues: list[Cue] = []
    for scene in chapter.scenes:
        if scene.scene_id not in starts:
            continue
        audio_s = float(state.scenes[scene.scene_id].audio.meta.get("duration_s", 0.0))
        cues += scene_cues(scene.narration, float(starts[scene.scene_id]) + lead, audio_s)
    return cues


def publish(
    tools: Tools,
    layout: Layout,
    script: Script,
    states: dict[str, ChapterState],
    config: ProduceConfig,
    *,
    loudnorm: bool = True,
    progress: Progress = _quiet,
    manifest: BundleManifest | None = None,
) -> AssemblyResult:
    """4c-4e and the ancillary outputs, once every chapter is rendered."""
    result = AssemblyResult()
    missing = [
        c.chapter_id for c in script.chapters if states[c.chapter_id].render.status != "done"
    ]
    if missing:
        result.warnings.append(
            f"{len(missing)} chapter(s) not rendered yet ({', '.join(missing)}): loudness, "
            "publishing and the merge wait for every chapter"
        )
        return result
    renders = [layout.root / states[c.chapter_id].render.path for c in script.chapters]
    measured = None
    if loudnorm:
        measured = measure_story(tools, renders, layout.work, config=config)
        progress("loudness_measured", measured.as_dict())
    all_cues: list[tuple[float, list[Cue]]] = []
    for n, (chapter, render) in enumerate(zip(script.chapters, renders, strict=True), start=1):
        state = states[chapter.chapter_id]
        out = layout.chapters_out / f"{chapter.chapter_id}_{slug(chapter.title)}.mp4"
        # The captions first: --burn-subs draws them into the picture.
        cues = chapter_cues(chapter, state, config)
        captions = layout.output / "captions" / f"{chapter.chapter_id}.srt"
        captions.parent.mkdir(parents=True, exist_ok=True)
        write_text(captions, srt(cues))
        burn = captions if config.chapters.burn_subs and cues else None
        if measured is not None:
            apply_loudness(
                tools,
                render,
                out,
                measured,
                config=config,
                log=layout.logs / "ffmpeg" / f"{chapter.chapter_id}_loudness.log",
                subtitles=burn,
            )
        elif burn is not None:
            burn_subtitles(
                tools,
                render,
                out,
                burn,
                config=config,
                log=layout.logs / "ffmpeg" / f"{chapter.chapter_id}_subtitles.log",
            )
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(render.read_bytes())
        expected = float(state.render.meta["duration_s"])
        require(verify_file(tools, out, expected_s=expected, config=config, loudnorm=loudnorm))
        seconds = probe(tools, out).duration_s
        state.published.status = "done"
        state.published.path = out.relative_to(layout.root).as_posix()
        state.published.meta = {"duration_s": seconds}
        save_chapter(layout.chapter_state(chapter.chapter_id), state)
        result.published.append(Published(chapter.chapter_id, n, chapter.title, out, seconds))
        all_cues.append((sum(p.seconds for p in result.published[:-1]), cues))
        progress("chapter_published", {"chapter_id": chapter.chapter_id})

    merged: list[Cue] = []
    for offset, cues in all_cues:
        merged += [Cue(c.start + offset, c.end + offset, c.text) for c in cues]
    write_text(layout.output / "captions.srt", srt(merged))
    write_outputs(script, result.published, layout.output)
    write_characters(layout, script, manifest)
    if write_thumbnail(layout, script, states) is None:
        result.warnings.append("no scene has an image, so there is no thumbnail.jpg")

    if config.chapters.merge:
        listing = concat_list(
            [p.path for p in result.published], layout.work / "final_merge.txt"
        )
        final = layout.output / "final_video.mp4"
        run_ffmpeg(
            tools,
            [
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                listing,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                final,
            ],
            log=layout.logs / "ffmpeg" / "final_merge.log",
            what="merge",
        )
        total = sum(p.seconds for p in result.published)
        require(
            verify_file(
                tools, final, expected_s=total, config=config, merged=True, loudnorm=loudnorm
            )
        )
        result.final = final
        progress("merged", {"path": str(final), "duration_s": total})
    return result


__all__ = ["AssemblyResult", "assemble_chapter", "chapter_cues", "plan_chapter", "publish"]
