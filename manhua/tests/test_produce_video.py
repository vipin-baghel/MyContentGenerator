"""The video choices: AI motion clips, burned-in subtitles, the thumbnail and
the cast sheet (PRD 9.6). The motion provider is driven over a recorded fal
queue; the renders are miniature (`media`, skipped without FFmpeg)."""

from __future__ import annotations

import io
import json
import random
import subprocess
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
from PIL import Image, ImageFilter
from tests.conftest import make_script
from tests.test_produce_images_run import small
from tests.test_produce_tts import FakeTTS
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.errors import ConfigError, ProviderBadResponse
from mnp_produce import runner as runner_module
from mnp_produce.ancillary import PROVENANCE, characters_md, sharpness, write_thumbnail
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.config import config_hashes, load_config
from mnp_produce.estimate import estimate
from mnp_produce.media.audio import subtitle_filter, video_args
from mnp_produce.motion import motion_prompt, motion_scenes
from mnp_produce.preflight import run_preflight
from mnp_produce.project import Layout
from mnp_produce.providers.video.fal import FalMotionProvider, MotionResult
from mnp_produce.runner import ProductionRun, RunOptions
from mnp_produce.state import fresh_chapters, load_chapter, load_run


def climaxed(script, scene_ids):
    """`script` with `scene_ids` marked as climaxes."""
    chapters = [
        chapter.model_copy(
            update={
                "scenes": [
                    s.model_copy(update={"emphasis": "climax"})
                    if s.scene_id in scene_ids
                    else s
                    for s in chapter.scenes
                ]
            }
        )
        for chapter in script.chapters
    ]
    return script.model_copy(update={"chapters": chapters})


def cfg_from(tmp_path: Path, yaml_text: str):
    path = tmp_path / "motion.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    return load_config(path)


# -- which scenes move -------------------------------------------------------------------


class TestWhichScenesMove:
    def test_nothing_moves_unless_switched_on(self) -> None:
        assert motion_scenes(climaxed(make_script(), {"0003"}), load_config()) == {}

    def test_each_chapters_climaxes_up_to_its_cap(self, tmp_path) -> None:
        script = make_script()
        ids = [c.scenes[n].scene_id for c in script.chapters for n in (2, 4)]
        script = climaxed(script, set(ids))
        chosen = motion_scenes(script, load_config(flags={"motion": True}))
        assert len(chosen) == len(script.chapters)
        for chapter in script.chapters:
            (only,) = chosen[chapter.chapter_id]
            assert only.scene_id == chapter.scenes[2].scene_id, (
                "the first climax, per_chapter 1"
            )

    def test_openers_and_a_run_wide_cap(self, tmp_path) -> None:
        cfg = cfg_from(tmp_path, "motion: {enabled: true, select: [opener], max_clips: 3}\n")
        script = make_script()
        chosen = motion_scenes(script, cfg)
        assert [scenes[0].scene_id for scenes in chosen.values()] == [
            c.scenes[0].scene_id for c in script.chapters[:3]
        ]

    def test_a_held_image_does_not_move(self, tmp_path) -> None:
        cfg = cfg_from(
            tmp_path,
            "motion: {enabled: true, select: [opener]}\nimage: {scenes_per_image: 2}\n",
        )
        script = make_script()
        # Openers lead a group of two, so none is alone in its image.
        assert motion_scenes(script, cfg) == {}

    def test_the_prompt_is_the_scenes_with_the_suffix(self) -> None:
        cfg = load_config()
        scene = make_script().scenes[0]
        prompt = motion_prompt(scene, cfg)
        assert prompt.startswith(scene.image_prompt)
        assert prompt.endswith(cfg.motion.prompt_suffix.strip())

    def test_the_estimate_prices_each_clip(self, tmp_path) -> None:
        cfg = cfg_from(tmp_path, "motion: {enabled: true, select: [opener]}\n")
        script = make_script()
        found = estimate(script, cfg)
        line = next(line for line in found.lines if line.stage == "motion")
        assert line.count == len(script.chapters)
        assert line.usd == pytest.approx(len(script.chapters) * cfg.motion.usd_per_clip)
        assert found.seconds["motion"] > 0
        assert not any(line.stage == "motion" for line in estimate(script, load_config()).lines)

    def test_what_is_hashed_is_what_draws_a_clip(self, tmp_path) -> None:
        base = config_hashes(load_config())["motion"]
        more = cfg_from(tmp_path, "motion: {per_chapter: 3, max_clips: 9, enabled: true}\n")
        assert config_hashes(more)["motion"] == base
        other = cfg_from(tmp_path, "motion: {endpoint: alibaba/wan-3.0/image-to-video}\n")
        assert config_hashes(other)["motion"] != base


# -- the provider ------------------------------------------------------------------------


def still(tmp_path: Path) -> Path:
    path = tmp_path / "still.jpg"
    rng = random.Random(1)
    image = Image.new("RGB", (640, 360))
    image.putdata([(rng.randrange(256), 90, 160) for _ in range(640 * 360)])
    image.save(path, "JPEG")
    return path


def fal_motion(handler, cfg=None) -> FalMotionProvider:
    from tests.test_produce_image_providers import Sleeps

    return FalMotionProvider(
        key="fal-test",
        config=cfg or load_config(flags={"motion": True}),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=Sleeps(),
    )


def motion_queue(submitted: list, *, video=True):
    queued = {
        "request_id": "m1",
        "status_url": "https://queue.fal.run/fal-ai/ltxv-13b-098-distilled/requests/m1/status",
        "response_url": "https://queue.fal.run/fal-ai/ltxv-13b-098-distilled/requests/m1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            submitted.append(request)
            return httpx.Response(200, json=queued)
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        if request.url.path.endswith("/m1"):
            body = {"video": {"url": "https://fal.media/files/clip.mp4"}} if video else {}
            return httpx.Response(200, json={**body, "seed": 5, "prompt": "p"})
        return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42")

    return handler


class TestFalMotion:
    def test_the_still_goes_with_the_configured_inputs(self, tmp_path) -> None:
        submitted: list = []
        provider = fal_motion(motion_queue(submitted))
        out = tmp_path / "scene_0001_motion.mp4"
        made = provider.animate(still(tmp_path), "a duel, subtle motion", 77, out)
        (post,) = submitted
        body = json.loads(post.content)
        block = provider.config.motion
        assert post.url.path == f"/{block.endpoint}"
        assert post.headers["authorization"] == "Key fal-test"
        assert body["image_url"].startswith("data:image/jpeg;base64,")
        assert body["prompt"] == "a duel, subtle motion" and body["seed"] == 77
        for key, value in block.inputs.items():
            assert body[key] == value
        assert isinstance(made, MotionResult) and made.cost_usd == block.usd_per_clip
        assert out.read_bytes().startswith(b"\x00\x00\x00\x18ftyp")

    def test_wan_takes_its_still_as_start_image_url(self, tmp_path) -> None:
        submitted: list = []
        cfg = cfg_from(
            tmp_path,
            "motion: {enabled: true, endpoint: alibaba/wan-3.0/image-to-video, "
            "image_field: start_image_url, inputs: {resolution: 480p, duration: 5}}\n",
        )
        fal_motion(motion_queue(submitted), cfg).animate(
            still(tmp_path), "p", 1, tmp_path / "m.mp4"
        )
        body = json.loads(submitted[0].content)
        assert "start_image_url" in body and "image_url" not in body
        assert body["duration"] == 5 and body["resolution"] == "480p"
        assert submitted[0].url.path == "/alibaba/wan-3.0/image-to-video"

    def test_no_video_is_a_bad_response_that_was_billed(self, tmp_path) -> None:
        provider = fal_motion(motion_queue([], video=False))
        with pytest.raises(ProviderBadResponse) as caught:
            provider.animate(still(tmp_path), "p", 1, tmp_path / "m.mp4")
        assert caught.value.usage.cost_usd == provider.config.motion.usd_per_clip

    def test_motion_without_a_key_is_refused_before_anything(self, tmp_path, monkeypatch):
        from tests.test_produce_foundation import solo

        monkeypatch.delenv("FAL_KEY", raising=False)
        found = run_preflight(
            solo(tmp_path),
            load_config(flags={"motion": True}),
            stages=("motion",),
            project_dir=tmp_path,
        )
        check = next(c for c in found.checks if c.name == "motion")
        assert check.fatal and "FAL_KEY" in check.detail
        with pytest.raises(ConfigError, match="FAL_KEY"):
            found.raise_first()


# -- subtitles ---------------------------------------------------------------------------


class TestBurnedSubtitles:
    def test_the_filter_names_the_file_from_its_own_folder(self, tmp_path) -> None:
        cfg = load_config(flags={"burn_subs": True})
        captions = tmp_path / "My Folder" / "ch_01.srt"
        text = subtitle_filter(captions, cfg)
        assert text.startswith("subtitles=filename=ch_01.srt:force_style='")
        assert "My Folder" not in text and ":/" not in text
        assert f"FontSize={cfg.chapters.subtitle_font_size}" in text

    def test_burning_re_encodes_and_otherwise_the_video_is_copied(self, tmp_path) -> None:
        cfg = load_config()
        assert video_args(cfg, None)[-2:] == ["-c:v", "copy"]
        burnt = video_args(cfg, tmp_path / "ch_01.srt")
        assert "copy" not in burnt and cfg.video.codec in burnt and "-vf" in burnt

    def test_off_by_default_and_on_by_flag(self) -> None:
        assert load_config().chapters.burn_subs is False
        assert load_config(flags={"burn_subs": True}).chapters.burn_subs is True


# -- the thumbnail and the cast sheet ----------------------------------------------------


def noisy(path: Path, *, blur: float = 0.0) -> Path:
    rng = random.Random(str(path))
    image = Image.new("RGB", (912, 512))
    image.putdata(
        [(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(912 * 512)]
    )
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "JPEG")
    return path


class TestThumbnailAndCast:
    def setup_project(self, tmp_path):
        script = make_script()
        layout = Layout(tmp_path / "project")
        states = fresh_chapters(script)
        return script, layout, states

    def draw(self, layout, states, chapter, scene, *, blur: float) -> None:
        path = noisy(layout.image_path(chapter.chapter_id, scene.scene_id), blur=blur)
        image = states[chapter.chapter_id].scenes[scene.scene_id].image
        image.status = "done"
        image.path = path.relative_to(layout.root).as_posix()

    def test_the_sharpest_image_of_the_protagonist(self, tmp_path) -> None:
        script, layout, states = self.setup_project(tmp_path)
        hero = next(c for c in script.characters if c.role == "protagonist").character_id
        with_hero = [
            (c, s) for c in script.chapters for s in c.scenes if hero in s.characters_in_scene
        ]
        without = [
            (c, s)
            for c in script.chapters
            for s in c.scenes
            if hero not in s.characters_in_scene
        ]
        assert len(with_hero) >= 2
        for n, (chapter, scene) in enumerate(with_hero[:3]):
            self.draw(layout, states, chapter, scene, blur=0.0 if n == 1 else 4.0)
        for chapter, scene in without[:1]:
            self.draw(layout, states, chapter, scene, blur=0.0)
        path, scene_id = write_thumbnail(layout, script, states)
        assert scene_id == with_hero[1][1].scene_id
        with Image.open(path) as thumb:
            assert thumb.size == (1280, 720) and thumb.format == "JPEG"

    def test_no_image_no_thumbnail(self, tmp_path) -> None:
        script, layout, states = self.setup_project(tmp_path)
        assert write_thumbnail(layout, script, states) is None

    def test_sharpness_prefers_detail(self, tmp_path) -> None:
        crisp = noisy(tmp_path / "a.jpg")
        soft = noisy(tmp_path / "b.jpg", blur=5.0)
        assert sharpness(crisp) > sharpness(soft)

    def test_the_cast_sheet_says_what_it_is_and_links_the_sheets(self, tmp_path) -> None:
        script, layout, _ = self.setup_project(tmp_path)
        hero = script.characters[0]
        sheet = layout.sheet_path(hero.character_id, "v1", "bust")
        sheet.parent.mkdir(parents=True, exist_ok=True)
        sheet.write_bytes(b"jpg")
        text = characters_md(layout, script, None)
        assert PROVENANCE in text and "Originality audit: `not_checked`" in text
        assert f"## {hero.name} — the protagonist" in text
        assert f"(../03_images/_characters/{hero.character_id}/v1_bust.jpg)" in text
        assert f"{hero.character_id}/v1_body.jpg" not in text, "only sheets that exist"
        assert "Not measured: consistency QA" in text
        for character in script.characters:
            assert character.appearance in text


# -- in a real render --------------------------------------------------------------------


def make_testsrc(tools, path: Path, seconds: float, size="640x360", rate=12) -> Path:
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
            f"testsrc=size={size}:rate={rate}:duration={seconds}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.mark.media
def test_a_run_with_motion_clips_burned_subtitles_and_extras(tmp_path, monkeypatch) -> None:
    from tests.test_produce_assembly import tone

    from mnp_core.models.results import AudioResult
    from mnp_produce.media.probe import find_tools, probe

    tools = find_tools()
    script = make_script()
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", script))
    layout = Layout(tmp_path / "project")
    master = tone(tools, tmp_path / "tone.mp3", 2.0)
    clip = make_testsrc(tools, tmp_path / "motion_src.mp4", 1.0)

    class ToneTTS(FakeTTS):
        def synthesize(self, text, out_path, prev_text, next_text):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(master.read_bytes())
            return AudioResult(out_path, 2.0, out_path.stat().st_size, len(text), 0.0)

    class FakeMotion:
        calls: ClassVar[list] = []

        def animate(self, still_path, prompt, seed, out):
            FakeMotion.calls.append((still_path, prompt, seed))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(clip.read_bytes())
            return MotionResult(out, "fake/motion", 0.10)

    monkeypatch.setattr(runner_module, "get_tts_provider", lambda *a, **k: ToneTTS())
    monkeypatch.setattr(runner_module, "get_motion_provider", lambda cfg: FakeMotion())
    monkeypatch.setattr("mnp_produce.tts.check_clip", lambda result, text: None)
    cfg = small(
        tmp_path,
        "video: {width: 640, height: 360, fps: 12, preset: ultrafast, crf: 30}\n"
        "kenburns: {supersample_width: 1920}\n"
        "chapters: {title_card_s: 1.0, burn_subs: true}\n"
        "motion: {enabled: true, select: [opener]}\n",
    )
    run = ProductionRun(
        bundle,
        cfg,
        layout,
        tools,
        RunOptions(stages=("tts", "characters", "images", "motion", "assembly")),
    )
    summary = run.execute()
    assert summary.motion_clips == len(script.chapters) == len(FakeMotion.calls)
    assert summary.final is not None and summary.final.is_file()
    state = load_run(layout.run_json)
    assert state.stages["motion"] == "done" and state.stages["assembly"] == "done"
    first = script.chapters[0]
    chapter_state = load_chapter(layout.chapter_state(first.chapter_id), first.chapter_id)
    motion = chapter_state.scenes[first.scenes[0].scene_id].motion
    assert motion.status == "done" and motion.meta["cost_usd"] == 0.10
    # The chapter still runs exactly as long as its narration says.
    expected = float(chapter_state.render.meta["duration_s"])
    published = layout.root / chapter_state.published.path
    assert abs(probe(tools, published).duration_s - expected) < 0.5
    log = (layout.logs / "ffmpeg" / f"{first.chapter_id}_loudness.log").read_text(
        encoding="utf-8"
    )
    assert "subtitles=filename=" in log and "-c:v copy" not in log
    assert (layout.output / "thumbnail.jpg").is_file()
    assert PROVENANCE in (layout.output / "characters.md").read_text(encoding="utf-8")
    assert run.costs.total_usd == pytest.approx(0.10 * len(script.chapters))
    # A resume makes no clip again.
    again = ProductionRun(
        bundle,
        cfg,
        layout,
        tools,
        RunOptions(stages=("motion",), resume=True),
    ).execute()
    assert again.motion_clips == 0


@pytest.mark.media
def test_a_motion_clip_fills_its_scene_frame_for_frame(tmp_path) -> None:
    from tests.test_produce_assembly import tone

    from mnp_produce.media.clips import ClipPlan, clip_frames, render_clip
    from mnp_produce.media.kenburns import Move
    from mnp_produce.media.probe import find_tools, probe

    tools = find_tools()
    cfg = small(
        tmp_path,
        "video: {width: 640, height: 360, fps: 12, preset: ultrafast, crf: 30}\n"
        "kenburns: {supersample_width: 1920}\n",
    )
    audio = tone(tools, tmp_path / "a.mp3", 2.5)
    image = noisy(tmp_path / "s.jpg")
    frames = clip_frames(2.5, cfg)
    for seconds in (1.0, 6.0):  # shorter than the scene, and longer
        moving = make_testsrc(tools, tmp_path / f"m{seconds}.mp4", seconds)
        plan = ClipPlan(
            "0001", image, audio, 2.5, Move(1.0, 1.18, 10, 5), frames, motion=moving
        )
        out = tmp_path / f"clip{seconds}.mp4"
        made = render_clip(tools, plan, out, config=cfg)
        info = probe(tools, out)
        assert made == pytest.approx(frames / 12)
        assert abs(info.duration_s - frames / 12) < 0.1
        assert not (tmp_path / f"clip{seconds}_last.jpg").exists()


def test_the_still_sent_is_bounded(tmp_path) -> None:
    from mnp_produce.providers.image.http import reference_jpeg
    from mnp_produce.providers.video.fal import STILL_EDGE

    big = tmp_path / "big.png"
    Image.new("RGB", (4000, 2250), (10, 20, 30)).save(big)
    with Image.open(io.BytesIO(reference_jpeg(big, STILL_EDGE))) as sent:
        assert max(sent.size) == STILL_EDGE
