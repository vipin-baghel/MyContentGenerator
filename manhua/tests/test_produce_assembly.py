"""Stage 4, assembly (PRD 9): the Ken Burns move, clip timing, title cards,
chapter renders with and without crossfades, the story-wide loudness pass,
publishing, the merge, captions, markers and verification.

The arithmetic is tested without FFmpeg. The `media` tests render a real
miniature production — 640x360 at 12 fps, a second of tone a scene — so they
run in seconds; they skip where FFmpeg is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.conftest import make_script
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.errors import ConfigError, RenderError
from mnp_core.models.results import ImageSpec, ReferenceImage
from mnp_produce.assembly import assemble_chapter, chapter_cues, plan_chapter, publish
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.captions import MAX_CUE_CHARS, scene_cues, srt
from mnp_produce.config import load_config
from mnp_produce.media.chapter import scene_starts
from mnp_produce.media.clips import clip_frames
from mnp_produce.media.ffmpeg import concat_list
from mnp_produce.media.kenburns import frames_for, move_for, video_filter
from mnp_produce.media.probe import find_tools, probe
from mnp_produce.outputs import Published, chapter_markers, timestamp
from mnp_produce.project import Layout
from mnp_produce.providers.image.base import check_references, get_image_provider
from mnp_produce.state import fresh_chapters

SMALL = """
video: {width: 640, height: 360, fps: 12, preset: ultrafast, crf: 30}
kenburns: {supersample_width: 1920}
chapters: {title_card_s: 1.0}
concurrency: {render_workers: 4}
"""


def small_config(tmp_path: Path, extra: str = ""):
    path = tmp_path / "small.yaml"
    path.write_text(SMALL + extra, encoding="utf-8")
    return load_config(path)


# -- arithmetic, no FFmpeg -----------------------------------------------------------------


class TestKenBurns:
    def test_alternate_zooms_odd_scenes_in_and_even_out(self) -> None:
        cfg = load_config()
        first, second = (
            move_for(1, 7, climax=False, config=cfg),
            move_for(2, 7, climax=False, config=cfg),
        )
        assert (first.zoom_start, first.zoom_end) == (1.0, cfg.kenburns.zoom_end)
        assert (second.zoom_start, second.zoom_end) == (cfg.kenburns.zoom_end, 1.0)

    def test_a_climax_goes_deeper_and_never_past_the_cap(self) -> None:
        cfg = load_config()
        assert move_for(1, 7, climax=True, config=cfg).zoom_end == pytest.approx(1.18 * 1.25)

    def test_the_drift_comes_from_the_seed(self) -> None:
        cfg = load_config()
        a, b = (
            move_for(1, 11, climax=False, config=cfg),
            move_for(1, 12, climax=False, config=cfg),
        )
        assert (a.dx, a.dy) != (b.dx, b.dy)
        assert move_for(1, 11, climax=False, config=cfg) == a, "reproducible"
        assert (a.dx**2 + a.dy**2) ** 0.5 <= cfg.kenburns.drift_px + 1e-9

    def test_the_filter_supersamples_crops_and_zooms(self) -> None:
        cfg = load_config()
        chain = video_filter(move_for(1, 3, climax=False, config=cfg), frames=426, config=cfg)
        assert chain.startswith("scale=5760:3240:force_original_aspect_ratio=increase")
        assert "crop=5760:3240" in chain
        assert "zoompan=" in chain and "d=426" in chain and "s=1920x1080" in chain
        held = video_filter(
            move_for(1, 3, climax=False, config=cfg),
            frames=100,
            config=cfg,
            offset=100,
            total=300,
        )
        assert "(on+100)/299" in held, "a held image continues one move"

    def test_frames_round_up(self) -> None:
        assert frames_for(14.2, 30) == 426
        assert frames_for(1.0001, 30) == 31
        assert frames_for(2.0, 30) == 60
        cfg = load_config()
        assert clip_frames(10.0, cfg) == frames_for(10.0 + 0.12 + 0.35, 30)


class TestTiming:
    def test_scene_starts_with_and_without_crossfades(self) -> None:
        assert scene_starts([2.0, 3.0, 1.0], card_s=3.5, crossfade_s=0) == [3.5, 5.5, 8.5]
        assert scene_starts([2.0, 3.0, 1.0], card_s=3.5, crossfade_s=0.4) == pytest.approx(
            [3.5, 5.1, 7.7]
        )

    def test_long_narration_splits_into_timed_cues(self) -> None:
        text = (
            "The lanterns along the quay went out one by one. The harbour held its breath, "
            "and somewhere past the breakwater a bell began to ring that nobody had rung in "
            "forty years."
        )
        cues = scene_cues(text, 10.0, 8.0)
        assert len(cues) > 1
        assert cues[0].start == 10.0 and cues[-1].end == pytest.approx(18.0)
        for cue in cues:
            assert len(cue.text.replace("\n", " ")) <= MAX_CUE_CHARS
            assert all(len(line) <= 42 for line in cue.text.splitlines())
        joined = " ".join(c.text.replace("\n", " ") for c in cues)
        assert " ".join(joined.split()) == " ".join(text.split()), "nothing lost"

    def test_srt_format(self) -> None:
        out = srt(scene_cues("A short line.", 61.5, 2.25), offset=3600)
        assert out.startswith("1\n01:01:01,500 --> 01:01:03,750\nA short line.\n")

    def test_markers(self) -> None:
        chapters = [
            Published("ch_01", 1, "The Gate", Path("a.mp4"), 725.4),
            Published("ch_02", 2, "The Debt", Path("b.mp4"), 3000.0),
            Published("ch_03", 3, "The Dawn", Path("c.mp4"), 10.0),
        ]
        assert chapter_markers(chapters).splitlines() == [
            "00:00 Chapter 1 — The Gate",
            "12:05 Chapter 2 — The Debt",
            "1:02:05 Chapter 3 — The Dawn",
        ]
        assert timestamp(0) == "00:00"

    def test_a_concat_list_survives_quotes_and_spaces(self, tmp_path) -> None:
        odd = tmp_path / "it's a clip.mp4"
        listing = concat_list([odd], tmp_path / "list.txt").read_text(encoding="utf-8")
        assert listing.startswith("ffconcat version 1.0\n")
        assert "it'\\''s a clip.mp4'" in listing


class TestPlaceholderImages:
    def test_it_draws_and_composites_its_references(self, tmp_path) -> None:
        provider = get_image_provider("placeholder")
        sheet = tmp_path / "sheet.jpg"
        provider.generate("a sheet", "", ImageSpec(512, 512, 1, 1.0, 5, "m"), sheet)
        refs = [ReferenceImage("noh_kiyan", "v1", sheet, 0.55)]
        spec = ImageSpec(1344, 768, 30, 6.5, 1234, "m")
        result = provider.generate("a sea wall at dusk", "", spec, tmp_path / "s.jpg", refs)
        assert result.refs_applied == ["noh_kiyan"] and result.cost_usd == 0
        from PIL import Image

        with Image.open(result.path) as image:
            assert image.size == (1344, 768)

    def test_references_a_provider_cannot_take_are_refused_not_dropped(self, tmp_path) -> None:
        provider = get_image_provider("placeholder")
        provider.supports_reference_images = False
        with pytest.raises(ConfigError, match="refused rather than dropped"):
            check_references(provider, [ReferenceImage("a", "v1", tmp_path / "x", 0.5)])

    def test_an_unbuilt_provider(self) -> None:
        with pytest.raises(ConfigError, match="not built"):
            get_image_provider("novita")


# -- a real miniature production ----------------------------------------------------------


def tone(tools, path: Path, seconds: float, freq: int = 440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:duration={seconds}",
            "-af",
            "volume=0.3",
            "-ar",
            "44100",
            "-ac",
            "1",
            "-c:a",
            "libmp3lame",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def production(tmp_path):
    """A validated bundle, a project, and every scene's audio and image as the
    earlier stages would leave them."""
    tools = find_tools()
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", make_script()))
    layout = Layout(tmp_path / "project")
    for directory in layout.directories():
        directory.mkdir(parents=True, exist_ok=True)
    states = fresh_chapters(bundle.script)
    master = tone(tools, tmp_path / "tone.mp3", 1.0)
    seconds = probe(tools, master).duration_s
    provider = get_image_provider("placeholder")
    for chapter in bundle.script.chapters:
        for scene in chapter.scenes:
            assets = states[chapter.chapter_id].scenes[scene.scene_id]
            audio = layout.audio_path(chapter.chapter_id, scene.scene_id)
            audio.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(master, audio)
            assets.audio.status = "done"
            assets.audio.path = audio.relative_to(layout.root).as_posix()
            assets.audio.meta = {"duration_s": seconds}
            assets.audio.source_hash = bundle.manifest.hashes.audio.get(scene.scene_id)
            image = layout.image_path(chapter.chapter_id, scene.scene_id)
            provider.generate(
                scene.image_prompt,
                "",
                ImageSpec(640, 360, 1, 1.0, int(scene.scene_id[:4]), "m"),
                image,
            )
            assets.image.status = "done"
            assets.image.path = image.relative_to(layout.root).as_posix()
    return tools, bundle, layout, states


@pytest.mark.media
class TestAssembly:
    def test_a_whole_production(self, production, tmp_path) -> None:
        tools, bundle, layout, states = production
        cfg = small_config(tmp_path)
        script = bundle.script
        for chapter in script.chapters:
            assert assemble_chapter(
                tools, layout, script, bundle.manifest, chapter, states[chapter.chapter_id], cfg
            )
        result = publish(tools, layout, script, states, cfg)
        assert result.final is not None and result.final.is_file()
        assert len(result.published) == len(script.chapters)
        total = sum(p.seconds for p in result.published)
        assert abs(probe(tools, result.final).duration_s - total) < 2.0
        info = probe(tools, result.final)
        assert len(info.of("audio")) == 1 and info.of("video")[0].width == 640

        first = script.chapters[0]
        render = states[first.chapter_id].render
        n = len(first.scenes)
        clip = (
            clip_frames(
                probe(
                    tools,
                    layout.root
                    / states[first.chapter_id].scenes[first.scenes[0].scene_id].audio.path,
                ).duration_s,
                cfg,
            )
            / cfg.video.fps
        )
        expected = render.meta["card_s"] + n * clip - (n - 1) * cfg.transitions.duration_s
        assert render.meta["duration_s"] == pytest.approx(expected, abs=0.25)

        out = layout.output
        assert (
            (out / "chapters.txt").read_text(encoding="utf-8").startswith("00:00 Chapter 1 — ")
        )
        meta = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
        assert [c["number"] for c in meta["chapters"]] == [1, 2, 3, 4]
        assert meta["tags"] == []
        assert first.scenes[0].narration in (out / "transcript.txt").read_text(encoding="utf-8")
        captions = (out / "captions" / f"{first.chapter_id}.srt").read_text(encoding="utf-8")
        cue = chapter_cues(first, states[first.chapter_id], cfg)[0]
        assert cue.start == pytest.approx(render.meta["card_s"] + 0.12)
        assert captions.startswith("1\n00:00:01,")
        assert (out / "captions.srt").is_file()
        assert not list((layout.work / first.chapter_id).glob("scene_*.mp4")), "pruned"

    def test_a_current_chapter_is_not_rendered_again(self, production, tmp_path) -> None:
        tools, bundle, layout, states = production
        cfg = small_config(tmp_path, "transitions: {type: none}\n")
        chapter = bundle.script.chapters[0]
        state = states[chapter.chapter_id]
        assert assemble_chapter(
            tools, layout, bundle.script, bundle.manifest, chapter, state, cfg
        )
        before = layout.chapter_render(chapter.chapter_id).stat().st_mtime_ns
        assert not assemble_chapter(
            tools, layout, bundle.script, bundle.manifest, chapter, state, cfg
        )
        assert layout.chapter_render(chapter.chapter_id).stat().st_mtime_ns == before
        moved = small_config(tmp_path, "transitions: {type: none}\nkenburns: {mode: in}\n")
        assert assemble_chapter(
            tools, layout, bundle.script, bundle.manifest, chapter, state, moved
        )

    def test_missing_audio_drops_the_scene_and_a_missing_image_borrows(
        self, production, tmp_path
    ) -> None:
        tools, bundle, layout, states = production
        cfg = small_config(
            tmp_path, "transitions: {type: none}\nchapters: {title_cards: false}\n"
        )
        chapter = bundle.script.chapters[0]
        state = states[chapter.chapter_id]
        dropped, borrowed = chapter.scenes[1].scene_id, chapter.scenes[2].scene_id
        state.scenes[dropped].audio.status = "failed"
        state.scenes[borrowed].image.status = "failed"
        warnings: list[str] = []
        planned = plan_chapter(
            layout, bundle.script, bundle.manifest, chapter, state, cfg, warnings
        )
        ids = [p.plan.scene_id for p in planned]
        assert dropped not in ids and borrowed in ids
        assert any("no narration" in w for w in warnings)
        assert any("previous image" in w for w in warnings)
        by_id = {p.plan.scene_id: p.plan for p in planned}
        assert by_id[borrowed].image == by_id[chapter.scenes[0].scene_id].image
        assemble_chapter(
            tools, layout, bundle.script, bundle.manifest, chapter, state, cfg, warnings=[]
        )
        timeline = state.render.meta["scene_starts"]
        assert dropped not in timeline and borrowed in timeline
        assert len(chapter_cues(chapter, state, cfg)) >= len(timeline)

    def test_publishing_waits_for_every_chapter(self, production, tmp_path) -> None:
        tools, bundle, layout, states = production
        cfg = small_config(tmp_path)
        chapter = bundle.script.chapters[0]
        assemble_chapter(
            tools,
            layout,
            bundle.script,
            bundle.manifest,
            chapter,
            states[chapter.chapter_id],
            cfg,
        )
        result = publish(tools, layout, bundle.script, states, cfg)
        assert result.final is None and "wait for every chapter" in result.warnings[0]

    def test_a_render_failure_names_its_log(self, production, tmp_path) -> None:
        tools, bundle, layout, states = production
        cfg = small_config(tmp_path, "video: {width: 640, height: 360, fps: 12, codec: nope}\n")
        chapter = bundle.script.chapters[0]
        with pytest.raises(RenderError, match=r"ffmpeg exited .*log: .*_scene_"):
            assemble_chapter(
                tools,
                layout,
                bundle.script,
                bundle.manifest,
                chapter,
                states[chapter.chapter_id],
                cfg,
            )
