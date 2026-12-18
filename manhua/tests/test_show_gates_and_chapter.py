"""`show --what gates` and `show --what chapter`, which PRD 11.2 lists.

`gates` is the verdict a bundle is stamped with and the report behind it, read
and never re-run; `chapter` is one chapter's scenes. Both renderings, both
read-only, and `schema --json` offers both choices.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import make_plan as part_plan
from tests.test_parts import run as run_parts
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_story.bundle import write_bundle, write_story
from mnp_story.cli import COMMAND_COST, SHOW_WHAT, app
from mnp_story.validate import validate_bundle

cli = CliRunner()


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "abundle"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _snapshot(path) -> dict:
    return {p: p.read_bytes() for p in path.rglob("*") if p.is_file()}


def _show(*args) -> dict:
    result = cli.invoke(app, ["show", *map(str, args), "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


class TestShowGates:
    def test_a_fresh_bundle_reads_the_runs_report(self, bundle) -> None:
        stamp = _show(bundle, "--what", "gates")["gates"][0]
        manifest = json.loads((bundle / "bundle.json").read_text("utf-8"))
        assert stamp["verdict"] == manifest["gates"]["quality"]
        assert stamp["source"] == "quality_report.json" and stamp["current"]
        assert stamp["stale"] is None
        assert {g["name"] for g in stamp["gates"]} >= {"repetition", "duration"}

    def test_after_validate_it_reads_the_validation(self, bundle) -> None:
        validate_bundle(bundle)
        stamp = _show(bundle, "--what", "gates")["gates"][0]
        assert stamp["source"] == "validation_report.json" and stamp["current"]
        assert stamp["not_checked"], "the name gate with no list is listed"

    def test_an_edit_since_is_called_stale(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text("utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = "A line changed by hand, unvalidated."
        (bundle / "script.json").write_text(json.dumps(data), encoding="utf-8")
        import os
        import time

        later = time.time() + 3600
        os.utime(bundle / "script.json", (later, later))
        assert _show(bundle, "--what", "gates")["gates"][0]["stale"]

    def test_a_story_root_lists_every_part(self, tmp_path) -> None:
        write_story(
            tmp_path / "saga", run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        stamps = _show(tmp_path / "saga", "--what", "gates")["gates"]
        assert [s["part"]["number"] for s in stamps] == [1, 2]

    def test_it_writes_nothing(self, bundle) -> None:
        before = _snapshot(bundle)
        _show(bundle, "--what", "gates")
        cli.invoke(app, ["show", str(bundle), "--what", "gates"])
        assert _snapshot(bundle) == before

    def test_the_human_rendering_carries_the_verdict(self, bundle) -> None:
        out = cli.invoke(app, ["show", str(bundle), "--what", "gates"]).output
        manifest = json.loads((bundle / "bundle.json").read_text("utf-8"))
        assert manifest["gates"]["quality"] in out
        assert "quality_report.json" in out


class TestShowChapter:
    def test_one_chapters_scenes(self, bundle) -> None:
        chapter = _show(bundle, "--what", "chapter", "--chapter", "ch_02")["chapter"]
        assert chapter["chapter_id"] == "ch_02"
        assert chapter["scenes"] and {"scene_id", "narration"} <= set(chapter["scenes"][0])

    def test_a_story_root_finds_the_part_holding_it(self, tmp_path) -> None:
        write_story(
            tmp_path / "saga", run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        chapter = _show(tmp_path / "saga", "--what", "chapter", "--chapter", "ch_03")["chapter"]
        assert chapter["bundle"].endswith("part_02")

    def test_the_human_rendering_lists_the_scenes(self, bundle) -> None:
        out = cli.invoke(app, ["show", str(bundle), "--what", "chapter", "--chapter", "ch_01"])
        assert out.exit_code == 0
        assert "0001" in out.output and "ch_01" in out.output

    @pytest.mark.parametrize(
        "args",
        [
            ["--what", "chapter"],
            ["--what", "chapter", "--chapter", "ch_99"],
            ["--what", "cast", "--chapter", "ch_01"],
        ],
    )
    def test_a_bad_request_is_a_usage_error(self, bundle, args) -> None:
        result = cli.invoke(app, ["show", str(bundle), *args, "--json"])
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"] == "UsageError"


class TestShowClosures:
    """`show --what closures`: the promised answers the continuity record
    closes and the scene each cites — what the Edit screen names before a
    cut would leave one unanswered. Read, never re-run."""

    def test_each_closed_thread_and_the_scene_it_cites(self, bundle) -> None:
        before = _snapshot(bundle)
        entry = _show(bundle, "--what", "closures")["closures"][0]
        ledger = json.loads((bundle / "continuity.json").read_text("utf-8"))
        closed = [
            t
            for t in ledger["threads"].values()
            if t["status"] == "closed" and t.get("resolved_by_scene_id")
        ]
        assert closed, "the fixture closes a thread"
        assert {c["scene_id"] for c in entry["closures"]} == {
            t["resolved_by_scene_id"] for t in closed
        }
        assert all(c["label"] for c in entry["closures"])
        assert entry["problem"] is None
        assert _snapshot(bundle) == before

    def test_a_story_root_answers_part_by_part(self, tmp_path) -> None:
        write_story(
            tmp_path / "saga", run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        entries = _show(tmp_path / "saga", "--what", "closures")["closures"]
        assert [e["part"] for e in entries] == [1, 2]

    def test_no_record_is_no_closures_and_a_broken_one_says_so(self, bundle) -> None:
        (bundle / "continuity.json").write_text("{not json", encoding="utf-8")
        broken = _show(bundle, "--what", "closures")["closures"][0]
        assert broken["closures"] == [] and "does not parse" in broken["problem"]
        (bundle / "continuity.json").unlink()
        none = _show(bundle, "--what", "closures")["closures"][0]
        assert none == {**none, "closures": [], "problem": None}

    def test_the_human_rendering(self, bundle) -> None:
        out = cli.invoke(app, ["show", str(bundle), "--what", "closures"])
        assert out.exit_code == 0 and "answers" in out.output


class TestTheSchemaOffersThem:
    def test_the_choices(self) -> None:
        doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
        show = next(c for c in doc["commands"] if c["name"] == "show")
        what = next(p for p in show["params"] if p["name"] == "what")
        assert {"gates", "chapter", "closures"} <= set(what["choices"]) == set(SHOW_WHAT)
        assert "chapter" in {p["name"] for p in show["params"]}
        assert COMMAND_COST["show"] == "free"

    def test_validate_publishes_its_new_overrides(self) -> None:
        doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
        validate = next(c for c in doc["commands"] if c["name"] == "validate")
        names = {p["name"] for p in validate["params"]}
        assert {"max_principal", "gate_failure"} <= names
        policy = next(p for p in validate["params"] if p["name"] == "gate_failure")
        assert policy["choices"] == ["regenerate", "warn", "fail"]
