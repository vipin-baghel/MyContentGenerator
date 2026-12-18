"""mnp-produce's foundation: config, the bundle reader, seeds, the duration
model, selection, the project layout and state, the estimate, the pre-flight
and the CLI's validate / estimate / run --dry-run. All offline; the one check
that needs FFmpeg finds it or is told where it is not."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from tests.conftest import make_script
from tests.test_web_edit import saga, solo, stamp_bundle
from typer.testing import CliRunner

from mnp_core.infra.errors import BundleError, ConfigError, DependencyError, DiskSpaceError
from mnp_produce import preflight as preflight_module
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.cli import app
from mnp_produce.config import config_hashes, load_config
from mnp_produce.duration import project
from mnp_produce.estimate import estimate, reference_counts, sheet_count
from mnp_produce.plan import image_groups, select_chapters, select_scenes
from mnp_produce.preflight import run_preflight
from mnp_produce.project import Layout, create_project, default_project_dir, slug
from mnp_produce.seeds import character_seed, retry_seed, scene_seed
from mnp_produce.state import (
    ChapterState,
    RunState,
    fresh_chapters,
    load_chapter,
    load_run,
    save_chapter,
    save_run,
)

runner = CliRunner()
ALL = ("tts", "characters", "images", "assembly")


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch):
    for name in (
        "ELEVENLABS_API_KEY",
        "ELEVENLABS_VOICE_ID",
        "FFMPEG_BINARY",
        "FFPROBE_BINARY",
    ):
        monkeypatch.delenv(name, raising=False)


def write_yaml(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "produce.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# -- config -----------------------------------------------------------------------------


class TestConfig:
    def test_the_defaults_load(self) -> None:
        cfg = load_config()
        assert cfg.tts.provider == "elevenlabs"
        assert cfg.image.provider == "placeholder"
        assert cfg.video.width / cfg.video.height == pytest.approx(16 / 9)
        assert cfg.kenburns.climax_zoom == pytest.approx(1.18 * 1.25)

    def test_a_file_overrides_and_a_flag_overrides_the_file(self, tmp_path) -> None:
        path = write_yaml(tmp_path, "tts:\n  provider: kokoro\ntransitions:\n  type: none\n")
        cfg = load_config(path)
        assert cfg.tts.provider == "kokoro" and cfg.transitions.type == "none"
        assert cfg.tts.lead_in_ms == 120, "the rest stays the default"
        flagged = load_config(path, flags={"tts_provider": "elevenlabs", "no_merge": True})
        assert flagged.tts.provider == "elevenlabs"
        assert flagged.chapters.merge is False
        unflagged = load_config(path, flags={"no_merge": False, "zoom": None})
        assert unflagged.chapters.merge is True, "an untouched negating flag sets nothing"

    def test_a_misspelt_key_is_refused_with_the_real_one(self, tmp_path) -> None:
        path = write_yaml(tmp_path, "chapters:\n  title_card: false\n")
        with pytest.raises(
            ConfigError,
            match=r"chapters\.title_card: not a production setting "
            r"\(did you mean chapters\.title_cards\?\)",
        ):
            load_config(path)

    def test_an_unknown_block_is_refused_with_the_real_one(self, tmp_path) -> None:
        with pytest.raises(
            ConfigError, match=r"unknown block kenburn \(did you mean kenburns\?\)"
        ):
            load_config(write_yaml(tmp_path, "kenburn:\n  zoom_end: 1.2\n"))

    def test_a_story_block_is_the_other_programs(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="llm is mnp-story's, not production's"):
            load_config(write_yaml(tmp_path, "llm:\n  model: x\n"))

    def test_a_quoted_number_is_a_string_not_a_count(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match=r"image\.scenes_per_image.*got '2'"):
            load_config(write_yaml(tmp_path, "image:\n  scenes_per_image: '2'\n"))

    @pytest.mark.parametrize(
        ("text", "match"),
        [
            ("kenburns:\n  zoom_end: 1.7\n", r"kenburns\.zoom_end"),
            ("kenburns:\n  zoom_end: 1.0\n", r"kenburns\.zoom_end"),
            ("audio:\n  loudness_target_lufs: -30\n", r"audio\.loudness_target_lufs"),
            ("audio:\n  true_peak_dbtp: 0.5\n", r"audio\.true_peak_dbtp"),
            ("characters:\n  qa:\n    min_similarity: 1.0\n", r"min_similarity"),
            ("characters:\n  qa:\n    sample_rate: 0\n", r"sample_rate"),
            ("tts:\n  provider: azure\n", r"tts\.provider"),
            ("image:\n  provider: dalle\n", r"image\.provider 'dalle' is not one of"),
        ],
    )
    def test_ranges(self, tmp_path, text, match) -> None:
        with pytest.raises(ConfigError, match=match):
            load_config(write_yaml(tmp_path, text))

    def test_sixteen_by_nine_unless_allowed(self, tmp_path) -> None:
        path = write_yaml(tmp_path, "video:\n  width: 1080\n  height: 1920\n")
        with pytest.raises(ConfigError, match=r"not 16:9.*--allow-non-16-9"):
            load_config(path)
        assert load_config(path, allow_non_16_9=True).video.height == 1920

    def test_the_climax_zoom_is_clamped(self, tmp_path) -> None:
        cfg = load_config(write_yaml(tmp_path, "kenburns:\n  zoom_end: 1.5\n"))
        assert cfg.kenburns.climax_zoom == 1.6

    def test_each_change_moves_only_its_group(self, tmp_path) -> None:
        base = config_hashes(load_config())
        cases = {
            "characters:\n  qa:\n    min_similarity: 0.6\n": set(),
            "kenburns:\n  mode: in\n": {"clips"},
            "audio:\n  loudness_target_lufs: -16.0\n": {"audio"},
            "image:\n  seed_salt: reroll\n": {"image"},
            "characters:\n  conditioning:\n    weight: 0.6\n": {"conditioning"},
            "tts:\n  provider: kokoro\n": {"tts"},
            "tts:\n  elevenlabs:\n    usd_per_1k_chars: 0.3\n": set(),
        }
        for text, moved in cases.items():
            changed = config_hashes(load_config(write_yaml(tmp_path, text)))
            assert {k for k in base if base[k] != changed[k]} == moved, text
        assert config_hashes(load_config(), voice_id="other") != base, "the voice is audio's"


# -- the bundle ------------------------------------------------------------------------


class TestReadBundle:
    def test_a_validated_bundle(self, tmp_path) -> None:
        bundle = read_bundle(solo(tmp_path))
        assert bundle.verdict == "pass"
        assert len(bundle.script.chapters) == 4

    def test_a_fail_verdict_is_refused(self, tmp_path) -> None:
        with pytest.raises(BundleError, match="verdict is fail"):
            read_bundle(solo(tmp_path, verdict="fail"))

    def test_warnings_are_taken(self, tmp_path) -> None:
        assert read_bundle(solo(tmp_path, verdict="pass_with_warnings")).verdict == (
            "pass_with_warnings"
        )

    def test_an_edit_never_revalidated_is_refused(self, tmp_path) -> None:
        path = solo(tmp_path)
        data = json.loads((path / "script.json").read_text(encoding="utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = "An edit nobody re-validated."
        (path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(BundleError, match="mnp-story validate"):
            read_bundle(path)

    def test_a_story_in_parts_names_its_parts(self, tmp_path) -> None:
        with pytest.raises(
            BundleError, match=r"one part at a time.*saga/part_01, saga/part_02"
        ):
            read_bundle(saga(tmp_path))
        assert (
            read_bundle(tmp_path / "saga" / "part_02").script.chapters[0].chapter_id == "ch_05"
        )

    def test_no_bundle(self, tmp_path) -> None:
        with pytest.raises(BundleError, match="no such bundle"):
            read_bundle(tmp_path / "nothing")


# -- seeds, duration, selection --------------------------------------------------------


class TestSeeds:
    def test_from_the_bundle_never_the_run(self) -> None:
        assert scene_seed("b", "0001") == scene_seed("b", "0001")
        assert scene_seed("b", "0001") != scene_seed("b", "0002")
        assert scene_seed("b", "0001") != scene_seed("other", "0001")
        assert scene_seed("b", "0001", "salt") != scene_seed("b", "0001")
        assert 0 <= character_seed("b", "noh_kiyan") < 2**31
        assert retry_seed(5, 1) != retry_seed(5, 2) != 5


class TestDuration:
    def test_the_overhead_follows_the_formula(self) -> None:
        script = make_script()
        cfg = load_config()
        p = project(script, cfg)
        scenes = sum(len(c.scenes) for c in script.chapters)
        assert p.padding_s == pytest.approx(scenes * 0.47)
        assert p.titlecard_s == pytest.approx(len(script.chapters) * 3.5)
        assert p.crossfade_s == pytest.approx(-(scenes - len(script.chapters)) * 0.4)
        assert p.final_s == pytest.approx(p.narration_s + p.overhead_s)

    def test_at_scale_the_overhead_is_positive(self) -> None:
        """PRD 3.4: 720 scenes of 0.47 s padding outweigh the crossfades."""
        per_chapter, chapters = 48, 15
        padding = per_chapter * chapters * 0.47
        crossfade = -(per_chapter - 1) * chapters * 0.4
        assert padding + chapters * 3.5 + crossfade > 0

    def test_advice_names_the_levers(self) -> None:
        cfg = load_config(flags={"transitions": "none"})
        p = project(make_script(), cfg, tolerance=0.0001)
        assert not p.within
        assert ("--no-title-cards" in p.advice()) == (p.delta > 0)


class TestSelection:
    def test_chapters_by_number_range_and_id(self) -> None:
        script = make_script()
        ids = [c.chapter_id for c in select_chapters(script, "1-2,ch_04")]
        assert ids == ["ch_01", "ch_02", "ch_04"]
        assert len(select_chapters(script, None)) == 4
        for bad in ("0", "9", "3-1", "ch_99"):
            with pytest.raises(ConfigError):
                select_chapters(script, bad)

    def test_scenes_by_id_and_range(self) -> None:
        script = make_script()
        assert select_scenes(script, "0002-0004,0010") == {"0002", "0003", "0004", "0010"}
        assert select_scenes(script, "") is None
        with pytest.raises(ConfigError, match="no scene '9999'"):
            select_scenes(script, "9999")

    def test_scenes_share_an_image_only_within_cast_and_beat(self) -> None:
        chapter = make_script().chapters[0]
        assert len(image_groups(chapter, 1)) == len(chapter.scenes)
        groups = image_groups(chapter, 3)
        for group in groups:
            assert len(group.scenes) <= 3
            casts = {tuple(s.characters_in_scene) for s in group.scenes}
            beats = {s.beat_index for s in group.scenes}
            assert len(casts) == 1 and len(beats) == 1
        assert sum(len(g.scenes) for g in groups) == len(chapter.scenes)


# -- project and state -------------------------------------------------------------------


class TestProject:
    def test_run_numbers_count_up(self, tmp_path) -> None:
        when = datetime(2026, 10, 21, 14, 2)
        first = default_project_dir(tmp_path, "tale", now=when)
        assert first.name == "tale_run1_20261021_1402"
        first.mkdir()
        (tmp_path / "tale_run7").mkdir()
        assert default_project_dir(tmp_path, "tale", timestamp=False).name == "tale_run8"
        assert default_project_dir(tmp_path, "other", timestamp=False).name == "other_run1"

    def test_slug(self) -> None:
        assert slug("The Sealing Gate: Raid!") == "the_sealing_gate_raid"
        assert len(slug("x" * 100, 40)) == 40

    def test_created_with_its_inputs_and_never_into_a_stranger(self, tmp_path) -> None:
        bundle = read_bundle(solo(tmp_path / "stories"))
        layout = Layout(tmp_path / "projects" / "p1")
        create_project(layout, bundle, "tts: {}\n", resume=False, force=False)
        assert layout.script.read_bytes() == (bundle.path / "script.json").read_bytes()
        assert layout.source_bundle.is_file() and layout.config_resolved.is_file()
        assert layout.state.is_dir() and (layout.logs / "ffmpeg").is_dir()
        save_run(layout.run_json, RunState(project="p1", bundle_id="b", bundle_path="x"))
        with pytest.raises(ConfigError, match="--resume"):
            create_project(layout, bundle, "", resume=False, force=False)
        create_project(layout, bundle, "", resume=True, force=False)
        stranger = tmp_path / "mine"
        stranger.mkdir()
        (stranger / "notes.txt").write_text("keep", encoding="utf-8")
        with pytest.raises(ConfigError, match="holds no production"):
            create_project(Layout(stranger), bundle, "", resume=True, force=True)

    def test_paths(self, tmp_path) -> None:
        layout = Layout(tmp_path)
        assert (
            layout.audio_path("ch_01", "0001")
            .as_posix()
            .endswith("02_audio/ch_01/scene_0001.mp3")
        )
        assert layout.sheet_path("noh", "v2", "bust").name == "v2_bust.jpg"
        assert layout.chapter_render("ch_03") == tmp_path / "05_work" / "ch_03.mp4"


class TestState:
    def test_round_trips(self, tmp_path) -> None:
        run = RunState(project="p", bundle_id="b", bundle_path="stories/b")
        run.chapters["ch_01"] = "done"
        save_run(tmp_path / "run.json", run)
        assert load_run(tmp_path / "run.json").chapters == {"ch_01": "done"}
        chapters = fresh_chapters(make_script())
        first = chapters["ch_01"]
        scene = next(iter(first.scenes))
        first.scenes[scene].audio.status = "done"
        first.scenes[scene].audio.source_hash = "sha256:abc"
        save_chapter(tmp_path / "ch_01.json", first)
        back = load_chapter(tmp_path / "ch_01.json", "ch_01")
        assert back.scenes[scene].audio.source_hash == "sha256:abc"
        assert isinstance(load_chapter(tmp_path / "none.json", "ch_09"), ChapterState)

    def test_a_missing_run_is_not_a_project(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="not a production project"):
            load_run(tmp_path / "run.json")


# -- estimate and pre-flight -------------------------------------------------------------


class TestEstimate:
    def test_elevenlabs_is_priced_from_the_config_rate(self) -> None:
        script = make_script()
        found = estimate(script, load_config())
        chars = sum(len(s.narration) for s in script.scenes)
        tts = next(line for line in found.lines if line.stage == "tts")
        assert tts.count == chars
        assert tts.usd == pytest.approx(chars / 1000 * 0.20)
        assert "unverified" in tts.note
        assert found.as_dict()["measured"] is False

    def test_kokoro_and_placeholder_images_are_free(self) -> None:
        found = estimate(make_script(), load_config(flags={"tts_provider": "kokoro"}))
        assert found.total_usd == 0
        assert {line.basis for line in found.lines} == {"free"}

    def test_fal_prices_each_image_by_how_many_characters_it_references(self) -> None:
        cfg = load_config(flags={"image_provider": "fal"})
        script = make_script()
        found = estimate(script, cfg)
        stages = {line.stage: line for line in found.lines}
        plain, single, multi = reference_counts(script, cfg)
        assert plain + single + multi == found.scene_images
        assert stages["images"].usd == pytest.approx(
            (plain + single) * cfg.image.fal.usd_per_image
            + multi * cfg.image.fal.usd_per_multi_image
        )
        assert stages["sheets"].usd == pytest.approx(found.sheets * cfg.image.fal.usd_per_image)
        assert stages["images"].basis == "config"
        assert "qa_retries" not in stages, "QA is not built, so it redraws nothing"

    def test_replicate_prices_gpu_seconds_and_references_one_character(self) -> None:
        cfg = load_config(flags={"image_provider": "replicate"})
        script = make_script()
        plain, single, multi = reference_counts(script, cfg)
        assert multi == 0  # its IP-Adapter model takes one reference
        block = cfg.image.replicate
        found = estimate(script, cfg)
        images = next(line for line in found.lines if line.stage == "images")
        assert images.usd == pytest.approx(
            block.usd_per_second
            * (plain * block.estimate_text_s + single * block.estimate_reference_s)
        )

    def test_comfyui_is_free_and_draws_one_at_a_time(self) -> None:
        cfg = load_config(flags={"image_provider": "comfyui", "tts_provider": "kokoro"})
        found = estimate(make_script(), cfg)
        assert found.total_usd == 0
        assert found.seconds["images"] == pytest.approx(20.0 * found.scene_images)

    def test_sheets_follow_tiers_and_looks(self) -> None:
        script = make_script()
        cfg = load_config()
        expected = sum(
            len(getattr(cfg.characters.views, c.tier)) * max(1, len(c.variants))
            for c in script.characters
        )
        assert sheet_count(script, cfg) == expected
        assert sheet_count(script, load_config(flags={"no_characters": True})) == 0


class TestPreflight:
    def test_every_check_runs_and_the_first_fatal_one_is_raised(self, tmp_path) -> None:
        story = solo(tmp_path)
        found = run_preflight(story, load_config(), stages=ALL, project_dir=tmp_path)
        names = [c.name for c in found.checks]
        assert {"bundle", "tts", "image provider", "duration", "disk"} <= set(names)
        tts = next(c for c in found.checks if c.name == "tts")
        assert tts.fatal and "ELEVENLABS_API_KEY" in tts.detail
        with pytest.raises(ConfigError, match="TTS provider elevenlabs"):
            found.raise_first()

    def test_a_ready_elevenlabs_needs_a_key_and_a_voice(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
        story = solo(tmp_path)
        found = run_preflight(story, load_config(), stages=("tts",), project_dir=tmp_path)
        assert next(c for c in found.checks if c.name == "tts").fatal
        found = run_preflight(
            story, load_config(), stages=("tts",), project_dir=tmp_path, voice="v123"
        )
        assert next(c for c in found.checks if c.name == "tts").ok

    def test_no_ffmpeg_is_a_dependency_error(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("FFMPEG_BINARY", str(tmp_path / "no-such-ffmpeg"))
        found = run_preflight(
            solo(tmp_path), load_config(), stages=("assembly",), project_dir=tmp_path
        )
        with pytest.raises(DependencyError, match="FFMPEG_BINARY"):
            found.raise_first()

    def test_too_little_disk_is_refused(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            preflight_module.shutil,
            "disk_usage",
            lambda path: os.terminal_size((10, 10)) and type("U", (), {"free": 1024})(),
        )
        found = run_preflight(
            solo(tmp_path), load_config(), stages=("images",), project_dir=tmp_path / "new"
        )
        with pytest.raises(DiskSpaceError, match="GB needed"):
            found.raise_first()

    def test_a_bad_bundle_is_its_own_error(self, tmp_path) -> None:
        found = run_preflight(
            solo(tmp_path, verdict="fail"),
            load_config(),
            stages=("images",),
            project_dir=tmp_path,
        )
        assert found.estimate is None
        with pytest.raises(BundleError):
            found.raise_first()

    def test_ip_adapter_needs_a_provider_that_takes_references(self, tmp_path, monkeypatch):
        monkeypatch.setitem(preflight_module.MAX_REFERENCE_IMAGES, "placeholder", 0)
        found = run_preflight(
            solo(tmp_path), load_config(), stages=("images",), project_dir=tmp_path
        )
        refs = next(c for c in found.checks if c.name == "references")
        assert refs.fatal and "seed_lock" in refs.detail


# -- the CLI -----------------------------------------------------------------------------


def invoke(*args: str):
    return runner.invoke(app, list(args))


class TestCLI:
    def test_estimate_json(self, tmp_path) -> None:
        result = invoke("estimate", "--story", str(solo(tmp_path)), "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["verdict"] == "pass"
        assert doc["estimate"]["tts_provider"] == "elevenlabs"
        assert doc["estimate"]["duration"]["target_s"] > 0

    def test_estimate_plain_reads_as_text(self, tmp_path) -> None:
        result = invoke("estimate", "--story", str(solo(tmp_path)), "--tts-provider", "kokoro")
        assert result.exit_code == 0, result.output
        assert "projected, not measured" in result.output
        assert "$0.00" in result.output

    def test_a_story_in_parts_exits_12(self, tmp_path) -> None:
        result = invoke("estimate", "--story", str(saga(tmp_path)), "--json")
        assert result.exit_code == 12
        assert json.loads(result.stdout)["error"] == "BundleError"

    def test_a_bad_config_exits_2(self, tmp_path) -> None:
        bad = write_yaml(tmp_path, "story:\n  duration: 1h\n")
        result = invoke(
            "estimate", "--story", str(solo(tmp_path)), "--config", str(bad), "--json"
        )
        assert result.exit_code == 2
        assert "mnp-story's" in json.loads(result.stdout)["detail"]

    def test_validate_reports_every_check_and_exits_with_the_first(self, tmp_path) -> None:
        result = invoke("validate", "--story", str(solo(tmp_path)), "--json")
        assert result.exit_code == 2, result.output
        doc = json.loads(result.stdout)
        assert doc["ok"] is False
        assert [c["name"] for c in doc["checks"] if c["fatal"]] == ["tts"]
        plain = invoke("validate", "--story", str(solo(tmp_path / "b")))
        assert "[qa]" in plain.output or "consistency QA" not in plain.output, "markup escaped"

    def test_run_dry_run_plans_and_spends_nothing(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        story = solo(tmp_path)
        result = invoke(
            "run",
            "--story",
            str(story),
            "--dry-run",
            "--only",
            "images",
            "--json",
            "--no-timestamp",
        )
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["dry_run"] is True and doc["stages"] == ["images"]
        expected = f"projects/{make_script().bundle_id}_run1"
        assert doc["project"].replace("\\", "/").endswith(expected)
        assert not (tmp_path / "projects").exists(), "a dry run makes nothing"

    def test_run_refuses_what_its_preflight_refuses(self, tmp_path) -> None:
        result = invoke("run", "--story", str(solo(tmp_path)), "--dry-run", "--json")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["checks"]

    def test_a_paid_run_with_nobody_at_a_terminal_needs_yes(
        self, tmp_path, monkeypatch
    ) -> None:
        """Nothing is spent unattended without --yes, as on the story side."""
        monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
        monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v")
        monkeypatch.chdir(tmp_path)
        result = invoke("run", "--story", str(solo(tmp_path)), "--only", "tts", "--json")
        assert result.exit_code == 2
        assert "pass --yes" in json.loads(result.stdout)["detail"]
        assert not (tmp_path / "projects").exists(), "refused before anything was made"

    def test_an_unknown_stage(self, tmp_path) -> None:
        result = invoke("run", "--story", str(solo(tmp_path)), "--only", "music", "--json")
        assert result.exit_code == 2
        assert "unknown stage music" in json.loads(result.stdout)["detail"]


def test_the_bundle_is_never_written(tmp_path) -> None:
    story = solo(tmp_path)
    before = {p.name: p.read_bytes() for p in story.iterdir() if p.is_file()}
    invoke("validate", "--story", str(story))
    invoke("estimate", "--story", str(story))
    invoke("run", "--story", str(story), "--dry-run", "--only", "images")
    assert {p.name: p.read_bytes() for p in story.iterdir() if p.is_file()} == before


def test_stamp_bundle_helper_is_production_shaped(tmp_path) -> None:
    """The helper these tests use writes what mnp-story writes: production
    reads it exactly as it reads a real bundle."""
    path = stamp_bundle(tmp_path / "x", make_script())
    assert read_bundle(path).bundle_id == make_script().bundle_id
