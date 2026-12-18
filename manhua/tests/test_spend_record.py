"""Where a story's spend is recorded, and what `story.json` is. NFR13, PRD 4.5, 12.5.

Spend used to live only in the story side's resume checkpoint, which is
internal and versioned for resuming — so the one consumer that wanted it (the
web module's library) could only have parsed it. The rule is to extend the
contract instead: `bundle.json.spend` for a single-part story, `story.json`'s
for a story in parts, recorded once there because no call belongs to one part.
Both are optional, so every bundle written before still loads.
"""

from __future__ import annotations

import json

from tests.conftest import write_story_bundle

from mnp_core.infra.costs import CostTracker
from mnp_core.models.bundle import BundleManifest, Spend, StoryIndex, load_bundle
from mnp_core.models.results import Usage


def tracker(*costs: float) -> CostTracker:
    spent = CostTracker()
    for i, usd in enumerate(costs or (0.4, 0.85)):
        spent.add(
            Usage(input_tokens=10, output_tokens=20, cost_usd=usd, model="m"), stage=f"s{i}"
        )
    spent.add_failure(None, stage="chapter")
    return spent


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_parts(tmp_path, *, costs=None):
    from tests.test_parts import make_plan, run

    from mnp_story.bundle import write_story

    path = tmp_path / "story"
    write_story(
        path,
        run(),
        make_plan(),
        premise="premise",
        generator="mnp-story test",
        models={"chapter": "m"},
        costs=costs,
    )
    return path


class TestOnePart:
    def test_bundle_json_records_the_spend(self, tmp_path) -> None:
        costs = tracker()
        path = write_story_bundle(tmp_path / "solo", costs=costs)
        manifest, _ = load_bundle(path)
        assert manifest.spend == Spend.model_validate(costs.summary())
        assert manifest.spend.total_usd == 1.25
        assert manifest.spend.unknown_cost_calls == 1, "a floor, and it says so"

    def test_validate_keeps_it(self, tmp_path) -> None:
        """A re-stamp rewrites `bundle.json`; the provenance must survive it."""
        from mnp_story.validate import validate_bundle

        path = write_story_bundle(tmp_path / "solo", costs=tracker())
        before = load_bundle(path)[0].spend
        validate_bundle(path)
        assert load_bundle(path)[0].spend == before

    def test_without_a_tracker_nothing_is_claimed(self, tmp_path) -> None:
        path = write_story_bundle(tmp_path / "solo")
        assert load_bundle(path)[0].spend is None

    def test_a_bundle_from_before_spend_still_loads(self, tmp_path) -> None:
        path = write_story_bundle(tmp_path / "solo", costs=tracker())
        manifest = _json(path / "bundle.json")
        del manifest["spend"]
        text = json.dumps(manifest)
        assert BundleManifest.model_validate_json(text).spend is None


class TestManyParts:
    def test_story_json_records_it_once(self, tmp_path) -> None:
        costs = tracker(1.0, 2.5)
        path = _write_parts(tmp_path, costs=costs)
        index = StoryIndex.model_validate_json((path / "story.json").read_text("utf-8"))
        assert index.spend == Spend.model_validate(costs.summary())
        for part in ("part_01", "part_02"):
            manifest, _ = load_bundle(path / part)
            assert manifest.spend is None, "story-wide spend is not repeated per part"

    def test_story_json_is_the_models_shape(self, tmp_path) -> None:
        """Written through `StoryIndex`, so a reader parsing it with the model
        reads what was written — and the keys existing readers use are kept."""
        path = _write_parts(tmp_path)
        raw = _json(path / "story.json")
        index = StoryIndex.model_validate(raw)
        assert [p.number for p in index.parts] == [1, 2]
        assert [p.bundle for p in index.parts] == ["part_01", "part_02"]
        assert all(p.status == "written" for p in index.parts)
        assert {
            "story_id",
            "title",
            "premise",
            "parts",
            "total_words",
            "generated_by",
            "generated_at",
        } <= set(raw)

    def test_an_index_from_before_spend_still_parses(self, tmp_path) -> None:
        path = _write_parts(tmp_path, costs=tracker())
        raw = _json(path / "story.json")
        del raw["spend"]
        raw["generated_at"] = "2026-09-25T15:14:00.841632+00:00"  # the old stamp's form
        assert StoryIndex.model_validate(raw).spend is None


class TestUnresolvedContradictions:
    def test_the_report_carries_what_the_audit_said(self, tmp_path) -> None:
        """The count and a warning line were all the bundle kept; the claim and
        the proposed fix lived in `.work/`, which a copy may leave behind."""
        from tests.test_parts import make_plan, run

        from mnp_story.audit import AuditReport, Contradiction
        from mnp_story.bundle import write_story

        result = run(parts=1, arcs=2)
        chapter = result.chapters[0].chapter_id
        result.audits[chapter] = AuditReport(
            contradictions=[
                Contradiction(
                    severity="major",
                    scene_id="0002",
                    claim="A dead guard speaks",
                    conflicts_with="The guard died last chapter",
                    suggested_fix="Give the line to someone alive",
                ),
                Contradiction(
                    severity="minor", scene_id="0003", claim="minor slip", conflicts_with="x"
                ),
            ]
        )
        write_story(
            tmp_path / "b", result, make_plan(1, 2), premise="p", generator="g", models={}
        )
        report = _json(tmp_path / "b" / "quality_report.json")
        [entry] = report["unresolved_contradictions"]
        assert entry["chapter_id"] == chapter
        assert entry["claim"] == "A dead guard speaks"
        assert entry["suggested_fix"] == "Give the line to someone alive"

    def test_a_clean_story_lists_none(self, tmp_path) -> None:
        path = write_story_bundle(tmp_path / "solo")
        assert _json(path / "quality_report.json")["unresolved_contradictions"] == []

    def test_the_report_says_which_chapters_were_audited(self, tmp_path) -> None:
        """`--no-audit` leaves the list above empty for the same reason a
        clean story does, so the report says which chapters the audit read."""
        from tests.test_parts import make_plan, run

        from mnp_story.audit import AuditReport
        from mnp_story.bundle import write_story

        result = run(parts=1, arcs=2)
        result.audits.clear()
        write_story(
            tmp_path / "none", result, make_plan(1, 2), premise="p", generator="g", models={}
        )
        assert _json(tmp_path / "none" / "quality_report.json")["audited_chapters"] == []
        first = result.chapters[0].chapter_id
        result.audits[first] = AuditReport(contradictions=[])
        write_story(
            tmp_path / "one", result, make_plan(1, 2), premise="p", generator="g", models={}
        )
        assert _json(tmp_path / "one" / "quality_report.json")["audited_chapters"] == [first]
