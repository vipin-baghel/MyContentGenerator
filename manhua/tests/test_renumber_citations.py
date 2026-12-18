"""`validate --renumber` moves every citation with the scene it cites.

Renumbering rewrote `script.json`'s ids and left `continuity.json` alone, so
after a deletion every closure citing a later scene named the one after it —
and the closure gate, which checks only that a cited id exists, passed them.
On a story root it restarted every part at 0001, breaking the one scene-id
sequence a story has (PRD 3.4), and stamped `pass` against part two's stale
ids (story-bundle-4). Scene ids stay identities: renumbering is opt-in.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import make_plan as part_plan
from tests.test_parts import spread_deadlines
from tests.test_runner import (
    NO_WAIT,
    chapter_plans,
    full_provider,
    make_plan,
    outline_payload,
    prose,
    runner,
)
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import BundleError, ConfigError
from mnp_core.models.bundle import load_bundle
from mnp_story.bundle import write_bundle, write_story
from mnp_story.cli import app
from mnp_story.gates import GateConfig
from mnp_story.originality import ProtectedNames
from mnp_story.runner import RunBudget, StoryRunner
from mnp_story.validate import validate_bundle, validate_story

cli = CliRunner()

#: Closed by a scene well past the one the tests delete.
CLOSED_LATE = {
    "protagonist_tier": "E",
    "threads": [{"label": "what it wants", "status": "closed", "resolved_by_scene_id": "0010"}],
}


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        prose=[prose(14)],
        ledger=[CLOSED_LATE, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "tide"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _script(path) -> dict:
    return json.loads((path / "script.json").read_text(encoding="utf-8"))


def _narration(path, scene_id) -> str:
    return next(
        s["narration"]
        for c in _script(path)["chapters"]
        for s in c["scenes"]
        if s["scene_id"] == scene_id
    )


def _drop(path, scene_id) -> None:
    data = _script(path)
    for chapter in data["chapters"]:
        chapter["scenes"] = [s for s in chapter["scenes"] if s["scene_id"] != scene_id]
    (path / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def _thread(path) -> dict:
    data = json.loads((path / "continuity.json").read_text(encoding="utf-8"))
    return next(iter(data["threads"].values()))


class TestASingleBundle:
    def test_the_citation_follows_its_scene(self, bundle) -> None:
        cited = _narration(bundle, "0010")
        _drop(bundle, "0003")
        result = validate_bundle(bundle, renumber=True)
        now = _thread(bundle)["resolved_by_scene_id"]
        assert now == "0009"
        assert _narration(bundle, now) == cited, "it still names the answering prose"
        assert result.relinked["continuity.json"] == 1

    def test_the_gates_judge_the_renumbered_citations(self, bundle) -> None:
        _drop(bundle, "0003")
        result = validate_bundle(bundle, write=False, renumber=True)
        closure = next(g for g in result.gates.results if g.name == "thread_closure")
        assert closure.passed

    def test_a_dry_run_changes_nothing(self, bundle) -> None:
        _drop(bundle, "0003")
        before = (bundle / "continuity.json").read_bytes()
        validate_bundle(bundle, write=False, renumber=True)
        assert (bundle / "continuity.json").read_bytes() == before

    def test_a_citation_of_a_deleted_scene_is_cleared_not_reassigned(self, bundle) -> None:
        """Left alone, its old id would land on another scene and pass."""
        _drop(bundle, "0010")
        result = validate_bundle(bundle, renumber=True)
        assert _thread(bundle)["resolved_by_scene_id"] == ""
        assert result.cleared_citations == ["what_it_wants (was 0010)"]
        assert result.verdict == "fail"
        closure = next(g for g in result.gates.results if g.name == "thread_closure")
        assert "no resolving scene" in str(closure.findings[0])

    def test_audit_findings_are_re_pointed_too(self, bundle) -> None:
        audit = bundle / ".work" / "ch_01.audit.json"
        audit.write_text(
            json.dumps(
                {
                    "contradictions": [
                        {
                            "severity": "major",
                            "scene_id": "0010-0011",
                            "claim": "c",
                            "conflicts_with": "w",
                        }
                    ],
                    "continuity_warnings": [],
                }
            ),
            encoding="utf-8",
        )
        _drop(bundle, "0003")
        validate_bundle(bundle, renumber=True)
        data = json.loads(audit.read_text(encoding="utf-8"))
        assert data["contradictions"][0]["scene_id"] == "0009-0010"

    def test_nothing_is_renumbered_without_the_flag(self, bundle) -> None:
        _drop(bundle, "0003")
        validate_bundle(bundle)
        assert _thread(bundle)["resolved_by_scene_id"] == "0010"


def _story(tmp_path, *, through_part: int = 0):
    root = tmp_path / "saga"
    ledgers = [
        {"protagonist_tier": ""},
        {
            "protagonist_tier": "",
            "threads": [
                {
                    "label": "question for part 1",
                    "status": "closed",
                    "resolved_by_scene_id": "0020",
                }
            ],
        },
        {"protagonist_tier": ""},
        {
            "protagonist_tier": "",
            "threads": [
                {
                    "label": "question for part 2",
                    "status": "closed",
                    "resolved_by_scene_id": "0045",
                }
            ],
        },
    ]
    provider = full_provider(
        outline=[spread_deadlines(outline_payload(arcs=4, chapters_per_arc=1), 2)],
        chapter_outline=[chapter_plans()],
        prose=[prose(12)],
        ledger=ledgers,
    )
    result = StoryRunner(
        provider=provider,
        plan=part_plan(2, 4),
        costs=CostTracker(),
        retry=NO_WAIT,
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(4, 4),
        through_part=through_part,
    ).run("premise")
    write_story(root, result, part_plan(2, 4), premise="p", generator="g", models={})
    return root


class TestAWholeStory:
    def test_one_sequence_runs_through_every_part(self, tmp_path) -> None:
        root = _story(tmp_path)
        _drop(root / "part_01", "0005")
        validate_story(root, renumber=True)
        first = [
            s["scene_id"] for c in _script(root / "part_01")["chapters"] for s in c["scenes"]
        ]
        second = [
            s["scene_id"] for c in _script(root / "part_02")["chapters"] for s in c["scenes"]
        ]
        assert first[0] == "0001" and second[0] == f"{len(first) + 1:04d}"
        assert not set(first) & set(second)

    def test_every_parts_continuity_uses_the_one_mapping(self, tmp_path) -> None:
        root = _story(tmp_path)
        cited = _narration(root / "part_01", "0020")
        _drop(root / "part_01", "0005")
        validate_story(root, renumber=True)
        for part in ("part_01", "part_02"):
            data = json.loads((root / part / "continuity.json").read_text("utf-8"))
            closure = next(
                t for t in data["threads"].values() if t["label"] == "question for part 1"
            )
            assert closure["resolved_by_scene_id"] == "0019", part
        assert _narration(root / "part_01", "0019") == cited

    def test_the_next_validate_agrees_with_the_stamp(self, tmp_path) -> None:
        """It stamped `pass`, and the very next validate failed thread_closure."""
        root = _story(tmp_path)
        _drop(root / "part_01", "0005")
        stamped = [r.verdict for _, r in validate_story(root, renumber=True)]
        again = validate_story(root, write=False)
        assert [r.verdict for _, r in again] == stamped
        for _, result in again:
            closure = next(g for g in result.gates.results if g.name == "thread_closure")
            assert closure.passed, closure.findings
        for part in ("part_01", "part_02"):
            load_bundle(root / part)

    def test_one_part_alone_is_refused(self, tmp_path) -> None:
        root = _story(tmp_path)
        with pytest.raises(ConfigError, match="one scene-id sequence"):
            validate_bundle(root / "part_02", renumber=True)

    def test_the_command_refuses_one_part_as_a_usage_error(self, tmp_path) -> None:
        root = _story(tmp_path)
        result = cli.invoke(app, ["validate", str(root / "part_02"), "--renumber", "--json"])
        assert result.exit_code == 2
        assert "--renumber" in json.loads(result.stdout)["detail"]

    def test_a_story_with_a_part_still_to_write_is_refused(self, tmp_path) -> None:
        """A later resume numbers the rest from the checkpoint and would collide."""
        import shutil

        root = _story(tmp_path, through_part=1)
        index = json.loads((root / "story.json").read_text(encoding="utf-8"))
        assert [p["status"] for p in index["parts"]] == ["written", "planned"]
        with pytest.raises(ConfigError, match="not written yet"):
            validate_story(root, renumber=True)
        # A stray second folder does not get it past the check either: a copy
        # of part one claims part one, and is refused as the duplicate it is.
        shutil.copytree(root / "part_01", root / "part_99")
        with pytest.raises(BundleError, match="claimed by more than one folder"):
            validate_story(root, renumber=True)
