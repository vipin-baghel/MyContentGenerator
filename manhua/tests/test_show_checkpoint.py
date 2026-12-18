"""`mnp-story show --what checkpoint`: what a folder's checkpoint holds. PRD 12.7.

mnp-web may not parse the story side's checkpoint, so it guessed from file
times whose checkpoint a folder held and whether a story had a run left to
resume — and a copy that does not keep times made every guess wrong. This
view answers from the checkpoint's content, so the tests below include the
copy: a folder whose times say the opposite of the truth reads the same.

All offline: the stories are written by the CLI over the scripted stub.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import PREMISE, STORY, generate, outline, state_of
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_story.checkpoint_view import EMPTY
from mnp_story.cli import REPORT_SCHEMA, app
from mnp_story.runner import DEFAULT_MODEL
from mnp_story.state import Regeneration

cli = CliRunner()


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def view(folder: Path) -> dict:
    result = cli.invoke(app, ["show", str(folder), "--what", "checkpoint", "--json"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["schema_version"] == REPORT_SCHEMA
    assert set(body["checkpoint"]) == set(EMPTY), "one shape, whatever the folder"
    return body["checkpoint"]


def finished(tmp_path, monkeypatch, names, *flags) -> Path:
    out = tmp_path / "story"
    result = generate(monkeypatch, parts_provider(), out, names, "--yes", *flags)
    assert result.exit_code in (0, 11), result.output
    return out


class TestAnOutlinesCheckpoint:
    def test_it_is_the_outlines_own_and_continues_into_the_prose(
        self, tmp_path, monkeypatch, names
    ) -> None:
        out = tmp_path / "story"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        seen = view(out)
        assert seen["exists"] and seen["readable"] and seen["problem"] is None
        assert seen["kind"] == "outline"
        assert seen["agreed"]["scope"] == "outline"
        holds = seen["holds"]
        assert holds["blueprint"] and holds["outline"] and holds["arcs"] == 4
        assert holds["chapter_plans"] == 0 and holds["chapters_written"] == []
        assert seen["continuation"] == "prose"
        assert seen["resume"]["as_agreed"] is None
        prose = seen["resume"]["next"]
        assert prose["buys_anything"] and prose["needs_confirmation"]
        assert "outline" in prose["reason"]
        assert prose["work_left"]["chapter"] == 4
        assert seen["folder"]["outline_files"] == {
            "story_bible.json": "matches",
            "outline.json": "matches",
        }

    def test_its_settings_fill_a_resume_exactly(self, tmp_path, monkeypatch, names) -> None:
        """The flags the view gives are ones the resume's pre-flight accepts:
        the chapter length, recorded only as the count it came to, included."""
        out = tmp_path / "story"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        flags = view(out)["resume_flags"]
        assert flags == {
            "premise": PREMISE,
            "duration": "20m",
            "parts": 2,
            "chapter_length": "10m",
            "wpm": 150,
            "arcs": "4-4",
            "chapter_workers": 1,
            "through_part": 0,
            "no_audit": None,
            "model": DEFAULT_MODEL,
            "audit_model": None,
        }
        story = (
            "--duration",
            flags["duration"],
            "--parts",
            str(flags["parts"]),
            "--chapter-length",
            flags["chapter_length"],
            "--wpm",
            str(flags["wpm"]),
            "--arcs",
            flags["arcs"],
        )
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--dry-run",
            "--json",
            story=story,
            premise=flags["premise"],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["confirmation"]["required"] is True


class TestAProseRunsCheckpoint:
    def test_one_stopped_part_way_is_a_resume(self, tmp_path, monkeypatch, names) -> None:
        """Planning is seven stub calls, $0.07, and a chapter three: the ceiling
        stops the run after its first chapter, before any bundle is written."""
        out = tmp_path / "story"
        result = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.085"
        )
        assert result.exit_code == 9, result.output
        seen = view(out)
        assert seen["kind"] == "prose"
        assert seen["holds"]["chapters_written"] == ["ch_01"]
        assert [p["status"] for p in seen["parts"]] == ["partial", "planned"]
        assert seen["continuation"] == "resume"
        within = seen["resume"]["as_agreed"]
        assert within["buys_anything"] and not within["needs_confirmation"]
        assert within["work_left"]["chapter"] == 3
        assert seen["spend"]["spent_usd"] == pytest.approx(0.10)
        assert seen["folder"]["bundles"][0]["present"] is False

    def test_a_finished_story_has_nothing_left(self, tmp_path, monkeypatch, names) -> None:
        out = finished(tmp_path, monkeypatch, names)
        seen = view(out)
        assert seen["continuation"] is None
        assert seen["resume"]["as_agreed"]["buys_anything"] is False
        assert seen["resume"]["next"] is None
        assert seen["holds"]["parts_delivered"] == [1, 2]
        assert [p["status"] for p in seen["parts"]] == ["written", "written"]
        assert all(p["delivered"] for p in seen["parts"])
        assert seen["folder"]["consistent"] is True
        assert all(b["matches_checkpoint"] for b in seen["folder"]["bundles"])
        assert seen["folder"]["newer_than_bundles"] is False
        assert seen["write_mode"] == "sequential"

    def test_a_story_bought_a_part_at_a_time_offers_the_next(
        self, tmp_path, monkeypatch, names
    ) -> None:
        out = finished(tmp_path, monkeypatch, names, "--through-part", "1")
        seen = view(out)
        assert seen["agreed"]["through_part"] == 1
        assert seen["continuation"] == "part"
        nxt = seen["resume"]["next"]
        assert nxt["through_part"] == 2 and nxt["needs_confirmation"]
        assert "part 1" in nxt["reason"]
        assert nxt["work_left"]["chapter"] == 2
        assert seen["resume_flags"]["through_part"] == 1
        assert [p["status"] for p in seen["parts"]] == ["written", "planned"]

    def test_a_part_folder_answers_for_its_story(self, tmp_path, monkeypatch, names) -> None:
        out = finished(tmp_path, monkeypatch, names)
        assert view(out / "part_01") == view(out)

    def test_a_hand_edit_is_said_and_is_no_run_to_resume(
        self, tmp_path, monkeypatch, names
    ) -> None:
        out = finished(tmp_path, monkeypatch, names)
        script = out / "part_01" / "script.json"
        data = json.loads(script.read_text(encoding="utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = "An edit by hand."
        script.write_text(json.dumps(data, indent=2), encoding="utf-8")
        seen = view(out)
        first = seen["folder"]["bundles"][0]
        assert first["matches_checkpoint"] is False and first["edited_chapters"] == ["ch_01"]
        assert seen["folder"]["consistent"] is False
        assert seen["continuation"] is None, "a delivered part is kept, edit and all"

    def test_its_regenerations_are_listed(self, tmp_path, monkeypatch, names) -> None:
        from datetime import datetime, timezone

        out = finished(tmp_path, monkeypatch, names)
        state = state_of(out)
        state.regenerated.append(
            Regeneration(
                chapter_id="ch_02",
                at=datetime.now(timezone.utc),
                kept=False,
                reason="it reopens 'what it wants', which the draft answered",
                spent_usd=0.03,
            )
        )
        state.save(out / ".work" / "story_state.json")
        (regen,) = view(out)["regenerated"]
        assert regen["chapter_id"] == "ch_02" and regen["kept"] is False


class TestACopyThatKeptNoTimes:
    def test_it_reads_the_same(self, tmp_path, monkeypatch, names) -> None:
        """Every file stamped now, the checkpoint last: by file times the run
        checkpointed after writing its bundles, which the Library read as a
        run to resume. The checkpoint's own content says otherwise."""
        out = finished(tmp_path, monkeypatch, names)
        copy = tmp_path / "copy" / "story"
        shutil.copytree(out, copy)
        stamp = 2_000_000_000
        for path in sorted(copy.rglob("*")):
            os.utime(path, (stamp, stamp))
        os.utime(copy / ".work" / "story_state.json", (stamp + 3600, stamp + 3600))
        original, copied = view(out), view(copy)
        for key in ("continuation", "kind", "resume", "resume_flags", "holds", "parts"):
            assert copied[key] == original[key], key
        assert copied["folder"]["newer_than_bundles"] is False
        assert copied["continuation"] is None


class TestWhenThereIsNoAnswer:
    def test_no_checkpoint(self, tmp_path, story_bundle) -> None:
        for folder in (tmp_path, story_bundle):
            seen = view(folder)
            assert seen["exists"] is False and seen["readable"] is False
            assert seen["continuation"] is None and seen["holds"] is None
            assert seen["path"].endswith("story_state.json")

    def test_a_corrupt_state_file(self, tmp_path) -> None:
        work = tmp_path / ".work"
        work.mkdir()
        (work / "story_state.json").write_text("{not json", encoding="utf-8")
        seen = view(tmp_path)
        assert seen["exists"] is True and seen["readable"] is False
        assert "cannot be read" in seen["problem"]
        assert seen["continuation"] is None

    def test_a_newer_state_version(self, tmp_path, monkeypatch, names) -> None:
        out = finished(tmp_path, monkeypatch, names)
        path = out / ".work" / "story_state.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["state_version"] = 99
        path.write_text(json.dumps(raw), encoding="utf-8")
        seen = view(out)
        assert seen["readable"] is False and seen["state_version"] == 99
        assert "99" in seen["problem"]

    def test_no_folder_is_a_usage_error(self, tmp_path) -> None:
        result = cli.invoke(
            app, ["show", str(tmp_path / "absent"), "--what", "checkpoint", "--json"]
        )
        assert result.exit_code == 2


class TestThePersonsRendering:
    def test_it_carries_the_same_facts(self, tmp_path, monkeypatch, names) -> None:
        out = finished(tmp_path, monkeypatch, names, "--through-part", "1")
        result = cli.invoke(
            app, ["show", str(out), "--what", "checkpoint"], env={"COLUMNS": "300"}
        )
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "a prose run's: agreed for part 1, with the audit" in text
        assert "--duration 20m --parts 2 --chapter-length 10m --wpm 150 --arcs 4-4" in text
        assert "buys the next part" in text
        assert "part 2" in text and "planned" in text

    def test_no_checkpoint_says_so(self, tmp_path) -> None:
        result = cli.invoke(app, ["show", str(tmp_path), "--what", "checkpoint"])
        assert result.exit_code == 0
        assert "nothing to resume" in result.output


def test_it_is_a_show_view() -> None:
    doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
    show = next(c for c in doc["commands"] if c["name"] == "show")
    what = next(p for p in show["params"] if p["name"] == "what")
    assert "checkpoint" in what["choices"]
    assert STORY  # the story shape these tests write
