"""Stage 3 (PRD 8) and the run (PRD 4.1, 10.3-10.4): reference sheets per
tier and look, scene images conditioned on exactly the characters present,
held images, image checks, the review stop, resume, and what a config change
needs. Images come from the free placeholder provider; narration from a fake
provider; the full run with assembly is a `media` test."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from tests.conftest import make_script
from tests.test_produce_tts import FakeTTS
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import AssetValidationError, ConfigError
from mnp_produce import images as images_module
from mnp_produce import runner as runner_module
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.config import load_config
from mnp_produce.images import (
    Illustrator,
    ImagesResult,
    check_image,
    look_of,
    scene_prompt,
    sheet_prompt,
)
from mnp_produce.project import Layout
from mnp_produce.providers.image.base import get_image_provider
from mnp_produce.runner import ProductionRun, RunOptions
from mnp_produce.seeds import character_seed
from mnp_produce.state import fresh_chapters, load_chapter, load_run

SMALL = {"scenes_per_image": None}


def small(tmp_path: Path, extra: str = ""):
    path = tmp_path / "cfg.yaml"
    path.write_text(
        "image: {width: 912, height: 512}\n"
        "characters: {sheet: {width: 512, height: 512, steps: 1, cfg_scale: 1.0}}\n" + extra,
        encoding="utf-8",
    )
    return load_config(path)


@pytest.fixture
def world(tmp_path):
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", make_script()))
    return bundle, Layout(tmp_path / "project")


def illustrator(world, config, **kw) -> Illustrator:
    """Stage 3 alone, in a project made by hand (a run makes its own)."""
    bundle, layout = world
    for directory in layout.directories():
        directory.mkdir(parents=True, exist_ok=True)
    return Illustrator(
        get_image_provider("placeholder"),
        layout=layout,
        script=bundle.script,
        manifest=bundle.manifest,
        config=config,
        costs=CostTracker(),
        **kw,
    )


class TestSheets:
    def test_one_per_view_of_each_conditioned_tier_and_look(self, world, tmp_path) -> None:
        bundle, layout = world
        cfg = small(tmp_path)
        result = ImagesResult()
        art = illustrator(world, cfg)
        art.draw_sheets(result)
        expected = 0
        for character in bundle.script.characters:
            views = getattr(cfg.characters.views, character.tier)
            looks = character.variants or [None]
            expected += len(views) * len(looks)
            for view in views:
                variant = looks[0].variant_id if looks[0] else "v1"
                assert layout.sheet_path(character.character_id, variant, view).is_file()
        assert result.sheets == expected > 0
        manifest = json.loads((layout.characters / "manifest.json").read_text(encoding="utf-8"))
        assert len(manifest) == expected

    def test_every_look_shares_the_characters_seed(self, world, tmp_path) -> None:
        bundle, _ = world
        art = illustrator(world, small(tmp_path))
        art.draw_sheets(ImagesResult())
        for (cid, _variant, _view), sheet in art.sheets.items():
            assert sheet.seed == character_seed(bundle.bundle_id, cid, "")

    def test_current_sheets_are_reused(self, world, tmp_path) -> None:
        cfg = small(tmp_path)
        illustrator(world, cfg).draw_sheets(ImagesResult())
        again = ImagesResult()
        illustrator(world, cfg).draw_sheets(again)
        assert again.sheets == 0

    def test_prompt_only_draws_no_sheet(self, world, tmp_path) -> None:
        result = ImagesResult()
        illustrator(
            world, small(tmp_path, "characters: {reference_mode: prompt_only}\n")
        ).draw_sheets(result)
        assert result.sheets == 0


class TestSceneImages:
    def test_references_are_the_characters_in_the_scene_in_their_look(
        self, world, tmp_path
    ) -> None:
        bundle, _ = world
        art = illustrator(world, small(tmp_path))
        art.draw_sheets(ImagesResult())
        for chapter in bundle.script.chapters:
            for scene in chapter.scenes:
                refs = art.references(scene, chapter.chapter_id)
                present = set(scene.characters_in_scene)
                assert {r.character_id for r in refs} <= present
                for ref in refs:
                    character = bundle.script.character(ref.character_id)
                    assert ref.variant_id == look_of(character, scene, chapter.chapter_id)[0]
                assert len(refs) <= 2
                if not scene.characters_in_scene:
                    assert refs == []

    def test_the_prompt_is_the_prds(self, world) -> None:
        bundle, _ = world
        cfg = load_config()
        chapter = bundle.script.chapters[0]
        scene = next(s for s in chapter.scenes if s.characters_in_scene)
        prompt = scene_prompt(bundle.script, scene, chapter.chapter_id, cfg)
        assert prompt.startswith(scene.image_prompt)
        name = bundle.script.character(scene.characters_in_scene[0]).name
        assert f"{name}: " in prompt
        assert bundle.script.style.visual_identity in prompt
        assert prompt.rstrip().endswith(cfg.image.style_suffix.strip())

    def test_a_referenced_character_is_named_by_its_cue(self, world) -> None:
        """The sheet carries the look: its paragraph of appearance once
        crowded the scene's action out of an SD1.5 prompt."""
        bundle, _ = world
        script = bundle.script
        chapter = script.chapters[0]
        scene = next(s for s in chapter.scenes if s.characters_in_scene)
        character = script.character(scene.characters_in_scene[0])
        cfg = load_config()
        plain = scene_prompt(script, scene, chapter.chapter_id, cfg)
        cued = scene_prompt(
            script, scene, chapter.chapter_id, cfg, referenced={character.character_id}
        )
        appearance = look_of(character, scene, chapter.chapter_id)[1].rstrip(".")
        assert appearance in plain and appearance not in cued
        assert character.identity_cue in cued
        assert len(cued) < len(plain)

    def test_a_provider_that_reads_weights_gets_the_action_first(self, world) -> None:
        bundle, _ = world
        script = bundle.script
        chapter = script.chapters[0]
        scene = chapter.scenes[0]
        prompt = scene_prompt(script, scene, chapter.chapter_id, load_config(), weighted=True)
        action = scene.image_prompt.strip().rstrip(".")
        assert prompt.startswith(f"({action}:{images_module.ACTION_WEIGHT:g})")
        assert f"{images_module.SETTING_WEIGHT:g})" in prompt
        assert "(" not in scene_prompt(script, scene, chapter.chapter_id, load_config())

    def test_brackets_inside_weighted_text_stay_text(self) -> None:
        assert images_module._weighted("a (red) door", 1.2, True) == r"(a \(red\) door:1.2)"
        assert images_module._weighted("a door", 1.2, False) == "a door"

    def test_a_sheet_is_a_portrait_not_a_scene(self, world) -> None:
        """Without the story's setting or the scenes' cinematic suffix, and
        never "character reference sheet", which SD1.5 draws as a turnaround."""
        bundle, _ = world
        script = bundle.script
        character = script.characters[0]
        cfg = load_config()
        prompt = sheet_prompt(script, character, character.appearance, "bust", cfg)
        assert prompt.startswith(images_module.VIEW_TEXT["bust"])
        assert script.style.visual_identity not in prompt
        assert cfg.image.style_suffix.strip() not in prompt
        assert "reference sheet" not in prompt
        assert prompt.endswith(cfg.characters.sheet.style.strip())
        assert "multiple views" in images_module.SHEET_NEGATIVE

    def test_the_illustrator_passes_who_is_referenced_and_weights(self, world, tmp_path):
        bundle, _ = world
        art = illustrator(world, small(tmp_path))
        art.draw_sheets(ImagesResult())
        prompts = []
        placeholder = art.provider

        class Weighted:
            name = "weighted"
            supports_reference_images = True
            max_reference_images = 4
            prompt_weights = True

            def generate(self, prompt, negative, spec, out_path, references=()):
                prompts.append((prompt, [r.character_id for r in references]))
                return placeholder.generate(prompt, negative, spec, out_path, references)

        art.provider = Weighted()
        art.weighted = True
        chapter = bundle.script.chapters[0]
        art.draw_chapter(
            chapter, fresh_chapters(bundle.script)[chapter.chapter_id], ImagesResult()
        )
        referenced = [(p, refs) for p, refs in prompts if refs]
        assert referenced and all(p.startswith("(") for p, _ in prompts)
        for prompt, refs in referenced:
            cue = bundle.script.character(refs[0]).identity_cue
            assert cue in prompt

    def test_a_change_to_the_prompt_rules_redraws(self, monkeypatch) -> None:
        from mnp_produce import config as config_module

        before = config_module.config_hashes(load_config())["image"]
        monkeypatch.setattr(config_module, "IMAGE_PROMPT_RULES", 99)
        assert config_module.config_hashes(load_config())["image"] != before

    def test_a_chapter_is_drawn_once_and_then_skipped(self, world, tmp_path) -> None:
        bundle, layout = world
        cfg = small(tmp_path)
        states = fresh_chapters(bundle.script)
        art = illustrator(world, cfg)
        art.draw_sheets(ImagesResult())
        chapter = bundle.script.chapters[0]
        result = ImagesResult()
        art.draw_chapter(chapter, states[chapter.chapter_id], result)
        assert result.drawn == len(chapter.scenes) and not result.failed
        saved = load_chapter(layout.chapter_state(chapter.chapter_id), chapter.chapter_id)
        first = chapter.scenes[0].scene_id
        assert saved.scenes[first].image.status == "done"
        again = ImagesResult()
        art.draw_chapter(chapter, states[chapter.chapter_id], again)
        assert again.drawn == 0 and again.skipped == len(chapter.scenes)

    def test_held_images_share_one_file(self, world, tmp_path) -> None:
        bundle, _ = world
        cfg = small(tmp_path, "image: {width: 912, height: 512, scenes_per_image: 3}\n")
        states = fresh_chapters(bundle.script)
        art = illustrator(world, cfg)
        chapter = bundle.script.chapters[0]
        result = ImagesResult()
        art.draw_chapter(chapter, states[chapter.chapter_id], result)
        paths = {s.image.path for s in states[chapter.chapter_id].scenes.values()}
        assert result.drawn == len(paths) < len(chapter.scenes)


def drawn(width: int, height: int) -> Image.Image:
    """An image with structure, as a drawing has: bands of colour and a disc."""
    from PIL import ImageDraw

    image = Image.new("RGB", (width, height), (30, 40, 60))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 80):
        draw.rectangle([x, 0, x + 40, height], fill=(200, 120, 40))
    draw.ellipse([width // 4, height // 4, width // 2, height // 2], fill=(240, 240, 240))
    return image


class TestChecks:
    def test_an_off_aspect_image_is_cropped_never_stretched(self, tmp_path) -> None:
        path = tmp_path / "wide.jpg"
        drawn(1600, 600).save(path)
        check_image(path, aspect=16 / 9)
        with Image.open(path) as image:
            assert abs(image.width / image.height - 16 / 9) < 0.01
            assert image.height == 600

    def test_a_flat_or_small_image_is_refused(self, tmp_path) -> None:
        flat = tmp_path / "flat.jpg"
        Image.new("RGB", (800, 600), (0, 0, 0)).save(flat)
        with pytest.raises(AssetValidationError, match="flat colour"):
            check_image(flat, aspect=None)
        tiny = tmp_path / "tiny.jpg"
        drawn(300, 200).save(tiny)
        with pytest.raises(AssetValidationError, match="512"):
            check_image(tiny, aspect=None)


# -- the run, without assembly ----------------------------------------------------------------


def production(world, cfg, stages, monkeypatch, **options) -> ProductionRun:
    bundle, layout = world
    fake = FakeTTS()
    monkeypatch.setattr(runner_module, "get_tts_provider", lambda *a, **k: fake)
    return ProductionRun(
        bundle, cfg, layout, tools=None, options=RunOptions(stages=stages, **options)
    )


class TestRun:
    def test_narration_sheets_and_images(self, world, tmp_path, monkeypatch) -> None:
        bundle, layout = world
        run = production(world, small(tmp_path), ("tts", "characters", "images"), monkeypatch)
        summary = run.execute()
        assert summary.narrated == len(bundle.script.scenes)
        assert summary.images == len(bundle.script.scenes) and summary.sheets > 0
        state = load_run(layout.run_json)
        assert state.stages["tts"] == "done" and state.stages["images"] == "done"
        assert state.bundle_id == bundle.bundle_id
        assert state.spend["total_usd"] > 0, "the fake TTS bills"

    def test_review_stops_after_the_sheets(self, world, tmp_path, monkeypatch) -> None:
        run = production(
            world,
            small(tmp_path),
            ("characters", "images"),
            monkeypatch,
            review_characters=True,
        )
        summary = run.execute()
        assert summary.stopped_for_review and summary.images == 0 and summary.sheets > 0

    def test_a_resume_redoes_nothing_finished(self, world, tmp_path, monkeypatch) -> None:
        cfg = small(tmp_path)
        production(world, cfg, ("tts", "images"), monkeypatch).execute()
        again = production(world, cfg, ("tts", "images"), monkeypatch, resume=True).execute()
        assert again.narrated == 0 and again.images == 0

    def test_a_config_change_that_remakes_work_needs_force(self, world, tmp_path, monkeypatch):
        production(world, small(tmp_path), ("tts", "images"), monkeypatch).execute()
        changed = small(tmp_path, "image: {width: 912, height: 512, seed_salt: reroll}\n")
        with pytest.raises(ConfigError, match=r"image settings changed.*--force"):
            production(world, changed, ("images",), monkeypatch, resume=True).execute()
        forced = production(world, changed, ("images",), monkeypatch, resume=True, force=True)
        assert forced.execute().images > 0

    def test_another_storys_project_is_refused(self, world, tmp_path, monkeypatch) -> None:
        _, layout = world
        production(world, small(tmp_path), ("tts",), monkeypatch).execute()
        other = read_bundle(
            stamp_bundle(
                tmp_path / "stories" / "other",
                make_script().model_copy(update={"bundle_id": "another_story_entirely"}),
            )
        )
        run = ProductionRun(
            other, small(tmp_path), layout, None, RunOptions(stages=("tts",), resume=True)
        )
        with pytest.raises(ConfigError, match="a different story needs a new project"):
            run.execute()

    def test_progress_speaks_the_supervisors_vocabulary(self, world, tmp_path, monkeypatch):
        """A supervising program (mnp-web) reads `progress` records — stage,
        done of in_scope, the spend — as it reads mnp-story's."""
        bundle, _ = world
        seen: list[tuple[str, dict]] = []
        run = production(world, small(tmp_path), ("tts", "characters", "images"), monkeypatch)
        run.progress = lambda event, fields: seen.append((event, dict(fields)))
        run.execute()
        progress = [f for e, f in seen if e == "progress"]
        tts = [f for f in progress if f["stage"] == "tts" and "done" in f]
        assert tts[-1]["done"] == tts[-1]["in_scope"] == len(bundle.script.scenes)
        assert all("spent_usd" in f for f in progress)
        stages = [f["stage"] for f in progress if f.get("detail") == "started"]
        assert stages == ["tts", "characters", "images"]
        assert seen[0][0] == "run.start" and seen[-1][0] == "run.finish"

    def test_a_resume_counts_what_was_spent(self, world, tmp_path, monkeypatch) -> None:
        production(world, small(tmp_path), ("tts",), monkeypatch).execute()
        _, layout = world
        spent = load_run(layout.run_json).spend["total_usd"]
        run = production(world, small(tmp_path), ("tts",), monkeypatch, resume=True)
        run.open()
        assert run.costs.total_usd == pytest.approx(spent)


@pytest.mark.media
def test_a_whole_run_with_assembly(world, tmp_path, monkeypatch) -> None:
    from tests.test_produce_assembly import tone

    from mnp_produce.media.probe import find_tools

    bundle, layout = world
    tools = find_tools()
    master = tone(tools, tmp_path / "tone.mp3", 1.0)

    class ToneTTS(FakeTTS):
        def synthesize(self, text, out_path, prev_text, next_text):
            from mnp_core.models.results import AudioResult

            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(master.read_bytes())
            return AudioResult(out_path, 1.0, out_path.stat().st_size, len(text), 0.0)

    monkeypatch.setattr(runner_module, "get_tts_provider", lambda *a, **k: ToneTTS())
    monkeypatch.setattr("mnp_produce.tts.check_clip", lambda result, text: None)
    cfg = small(
        tmp_path,
        "video: {width: 640, height: 360, fps: 12, preset: ultrafast, crf: 30}\n"
        "kenburns: {supersample_width: 1920}\nchapters: {title_card_s: 1.0}\n",
    )
    run = ProductionRun(
        bundle,
        cfg,
        layout,
        tools,
        RunOptions(stages=("tts", "characters", "images", "assembly")),
    )
    summary = run.execute()
    assert summary.final is not None and summary.final.is_file()
    assert summary.published == len(bundle.script.chapters)
    assert load_run(layout.run_json).stages["assembly"] == "done"
