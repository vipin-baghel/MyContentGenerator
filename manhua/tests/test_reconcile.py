"""The reconciliation audit of arcs written in parallel. PRD 6.9.

With `--chapter-workers` above 1, arc 2 is written before arc 1 exists, and
each chapter's audit reads only its own arc's record: a detail one arc
established and the next contradicted was caught by nothing. Once every arc
is written, each arc after the first is audited against the merged record of
the arcs before it, and a chapter a major finding names is rewritten.

The properties tested here:

* a contradiction between arc 2 and arc 1 is found, and its chapter
  rewritten from the record as it stood before it in story order — the
  earlier arc included — without being told to keep the contradiction;
* a clean run makes one call per arc after the first, and says which arcs it
  checked;
* the ceiling stops it cleanly, and the resume finishes it;
* it spends from the shared budget, obeys `warn` and `--no-audit`, and a
  rewrite that makes things worse is discarded;
* a sequential run never runs it, and its report says there was nothing to
  reconcile rather than implying a check.

Every provider is stubbed.
"""

from __future__ import annotations

import json
import re

import pytest
from tests.test_bible import AUDIT_CLEAN, bible_payload
from tests.test_parallel import LockedProvider, answer_with, next_answer
from tests.test_runner import (
    AUDIT_BAD,
    AUDIT_OK,
    NO_WAIT,
    PROTECTED,
    ScriptedProvider,
    chapter_plans,
    make_plan,
    outline_payload,
    prose,
)

from mnp_core.infra.costs import CostTracker
from mnp_story.bundle import write_story
from mnp_story.gates import GateConfig
from mnp_story.reconcile import ReconciliationReport, place_findings
from mnp_story.runner import CEILING_REASON, RunBudget, StoryRunner
from mnp_story.state import StoryState

NORTH = "The lantern guild was founded in the northern hills"
SOUTH = "The lantern guild was founded in the southern harbour"
REWRITE = "The lantern guild's oldest hall stands on the southern harbour"


class Routed(LockedProvider):
    """Answers ledger and audit calls by chapter: each chapter's list is its
    first draft, then its rewrites."""

    def __init__(self, *, ledgers=None, audits=None, **by_stage) -> None:
        super().__init__(**by_stage)
        self.routes = {("ledger", c): list(v) for c, v in (ledgers or {}).items()}
        self.routes.update({("audit", c): list(v) for c, v in (audits or {}).items()})

    def complete_json(self, **kw):
        with self._lock:
            stage = self._classify(kw["system"], kw["schema"])
            found = re.search(r"CHAPTER (ch_\d+):", kw["user"])
            route = self.routes.get((stage, found.group(1))) if found else None
            if route is not None:
                return answer_with(self, stage, next_answer(route), **kw)
            return ScriptedProvider.complete_json(self, **kw)


def facts(*items: str) -> dict:
    return {"protagonist_tier": "", "established_facts": list(items)}


def provider(arcs: int = 2, cls=Routed, **kw) -> ScriptedProvider:
    base = dict(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=arcs)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=[facts("Gates reopen larger")],
        audit=[AUDIT_OK],
    )
    base.update(kw)
    return cls(**base)


def build(prov, *, arcs: int = 2, workers: int = 2, events=None, **kw) -> StoryRunner:
    return StoryRunner(
        provider=prov,
        plan=make_plan(arcs),
        costs=kw.pop("costs", CostTracker()),
        retry=NO_WAIT,
        budget=kw.pop("budget", RunBudget(max_gate_rounds=0)),
        gate_config=GateConfig(),
        protected=PROTECTED,
        arcs_range=(arcs, arcs),
        chapter_workers=workers,
        on_progress=(
            (lambda stage, detail, **at: events.append((stage, detail, at)))
            if events is not None
            else None
        ),
        **kw,
    )


def finding(chapter: str = "ch_02", **kw) -> dict:
    return {
        "severity": "major",
        "chapter_id": chapter,
        "scene_id": "",
        "claim": NORTH,
        "conflicts_with": f"ch_01 records: {SOUTH}",
        "suggested_fix": "Place the guild's founding in the southern harbour",
        **kw,
    }


def contradicting(**kw) -> Routed:
    """Arc 1 founds the guild in the south; arc 2's draft, in the north."""
    return provider(
        ledgers={"ch_01": [facts(SOUTH)], "ch_02": [facts(NORTH), facts(REWRITE)]},
        reconcile=[{"contradictions": [finding()], "continuity_warnings": []}],
        **kw,
    )


def rewrites(prov, chapter: str) -> list[str]:
    return [p for p in prov.users("prose") if f"CHAPTER {chapter}:" in p][1:]


class TestAContradictionBetweenArcs:
    def test_it_is_found_and_its_chapter_rewritten(self, tmp_path) -> None:
        prov = contradicting()
        result = build(prov).run("premise")

        assert prov.count("reconcile") == 1
        (asked,) = prov.users("reconcile")
        assert SOUTH in asked, "checked against the earlier arc's record"
        assert NORTH in asked and "ch_02 —" in asked, "the later arc's, by chapter"

        (rewrite,) = rewrites(prov, "ch_02")
        assert "an earlier arc" in rewrite and "southern harbour" in rewrite
        assert SOUTH in rewrite.split("CONTINUITY SO FAR", 1)[1], (
            "written from the record before it in story order: the earlier arc too"
        )
        assert f"keep: {NORTH}" not in rewrite, "never told to keep the contradiction"
        assert result.regenerations == 1, "from the shared budget"

        record = [f.fact for f in result.ledger.established_facts]
        assert REWRITE in record and NORTH not in record
        assert result.reconciliation == {
            "arcs": ["arc_2"],
            "not_reconciled": [],
            "rewritten": ["ch_02"],
            "unresolved": [],
        }
        write_story(tmp_path / "b", result, make_plan(2), premise="p", generator="g", models={})
        report = json.loads((tmp_path / "b" / "quality_report.json").read_text("utf-8"))
        assert report["reconciliation"]["rewritten"] == ["ch_02"]

    def test_a_rewrite_that_makes_it_worse_is_discarded(self) -> None:
        two = {"contradictions": AUDIT_BAD["contradictions"] * 2}
        prov = contradicting(audits={"ch_02": [AUDIT_OK, two, two]})
        result = build(prov).run("premise")
        # The rewrite, and the second attempt its own audit asked for.
        assert len(rewrites(prov, "ch_02")) == 2
        record = [f.fact for f in result.ledger.established_facts]
        assert NORTH in record, "the draft stands"
        (left,) = result.reconciliation["unresolved"]
        assert left["chapter_id"] == "ch_02" and left["claim"] == NORTH
        assert any("reconciliation rewrite discarded" in w for w in result.warnings)
        assert any(
            "reconciliation with the earlier arcs: unresolved" in w for w in result.warnings
        )

    def test_warn_never_rewrites_and_records_it(self) -> None:
        prov = contradicting()
        result = build(prov, gate_policy="warn").run("premise")
        assert rewrites(prov, "ch_02") == []
        assert result.regenerations == 0
        assert [f["chapter_id"] for f in result.reconciliation["unresolved"]] == ["ch_02"]

    def test_an_exhausted_budget_leaves_it_unresolved(self) -> None:
        prov = contradicting()
        result = build(
            prov, budget=RunBudget(max_total_regenerations=0, max_gate_rounds=0)
        ).run("premise")
        assert rewrites(prov, "ch_02") == []
        assert result.reconciliation["unresolved"]
        assert any("reconcile: ch_02" in s for s in result.skipped_repairs)

    def test_minor_findings_and_warnings_are_kept_as_warnings(self) -> None:
        prov = provider(
            reconcile=[
                {
                    "contradictions": [finding(severity="minor")],
                    "continuity_warnings": ["ch_02: the journey took half as long as before"],
                }
            ]
        )
        result = build(prov).run("premise")
        assert rewrites(prov, "ch_02") == []
        assert any(
            w.startswith("ch_02: reconciliation with the earlier arcs:") and NORTH in w
            for w in result.warnings
        )
        assert (
            "ch_02: reconciliation with the earlier arcs: the journey took half as long "
            "as before" in result.warnings
        )


class TestALookALaterArcDrawsWhole:
    """A look an arc written in parallel records is whole — the blueprint's,
    plus its own change — and replaces the earlier arcs' latest in the merge.
    Arc 1 scars the lead; arc 2 takes his eye and draws him unscarred from
    then on. The two changes never contradict each other, so an audit shown
    only them came back clean and production drew the scar away."""

    EYE = "a black patch over the lost left eye"

    def _prov(self, rewrite: dict) -> Routed:
        from tests.test_appearance_variants import SCARRED, change
        from tests.test_bible import APPEARANCE

        unscarred = APPEARANCE.replace("pale skin,", f"pale skin, {self.EYE},")
        return provider(
            ledgers={
                "ch_01": [{**facts(), "appearance_changes": [change("0003")]}],
                "ch_02": [
                    {
                        **facts(),
                        "appearance_changes": [
                            change("0083", delta="lost his left eye", look=unscarred)
                        ],
                    },
                    rewrite,
                ],
            },
            reconcile=[
                {
                    "contradictions": [
                        finding(
                            claim=f"Noh Kiyan drawn as: {unscarred[:60]}",
                            conflicts_with=f"ch_01 made the scar lasting: {SCARRED[:60]}",
                            suggested_fix="Keep the cheek scar in the new look",
                        )
                    ],
                    "continuity_warnings": [],
                }
            ],
        )

    def test_the_audit_is_shown_both_whole_looks_and_the_rewrite_keeps_the_scar(self) -> None:
        from tests.test_appearance_variants import SCAR, SCARRED, change

        both = SCARRED.replace("pale skin,", f"pale skin, {self.EYE},")
        prov = self._prov(
            {
                **facts(),
                "appearance_changes": [change("0083", delta="lost his left eye", look=both)],
            }
        )
        result = build(prov).run("premise")
        (asked,) = prov.users("reconcile")
        assert "HOW THE EARLIER ARCS LEFT THE CHARACTERS WHOSE LOOK arc_2 CHANGES" in asked
        earlier = asked.split("HOW THE EARLIER ARCS LEFT", 1)[1].split("WHAT arc_2", 1)[0]
        assert SCARRED in earlier and SCAR in earlier, "arc 1's whole look, scar and all"
        assert self.EYE in asked.split("WHAT arc_2", 1)[1], "arc 2's whole look, too"

        extraction = [u for u in prov.users("ledger") if "CHAPTER ch_02:" in u][-1]
        assert SCARRED in extraction.split("CURRENT LOOKS", 1)[1], (
            "the rewrite's look is extracted against the merged record: the scar"
        )
        latest = result.ledger.appearances["Noh Kiyan"][-1]
        assert (latest.variant_id, latest.from_chapter) == ("v3", "ch_02")
        assert SCAR in latest.appearance and self.EYE in latest.appearance
        assert result.reconciliation["rewritten"] == ["ch_02"]

    def test_a_look_no_earlier_arc_changed_shows_the_blueprints(self) -> None:
        from tests.test_appearance_variants import change

        prov = provider(
            ledgers={"ch_02": [{**facts(), "appearance_changes": [change("0083")]}]}
        )
        build(prov).run("premise")
        (asked,) = prov.users("reconcile")
        assert "- Noh Kiyan (the blueprint's):" in asked


class TestTheRoutedStub:
    """A routed answer must never change what an unrouted call gets.

    The stub once answered a routed chapter by replacing the stage's shared
    queue, so with two arcs in parallel ch_01's extraction read ch_02's payload
    whenever ch_02's call ran first — "ch_01 ledger: Noh Kiyan's change of look
    cites scene '0083', which is not in ch_01", once in a full run. These
    force that order rather than wait for it.
    """

    def _ask(self, prov: Routed, chapter: str) -> dict:
        schema = {"properties": {"protagonist_tier": {}, "threads": {}}}
        return prov.complete_json(
            system="", user=f"CHAPTER {chapter}: extract", schema=schema, model="m"
        ).data

    def test_an_unrouted_chapter_after_a_routed_one_reads_its_own_queue(self) -> None:
        prov = provider(ledgers={"ch_02": [facts("routed"), facts("routed again")]})
        assert self._ask(prov, "ch_02") == facts("routed")
        assert self._ask(prov, "ch_01") == facts("Gates reopen larger")
        assert self._ask(prov, "ch_02") == facts("routed again")
        assert self._ask(prov, "ch_01") == facts("Gates reopen larger")
        assert self._ask(prov, "ch_02") == facts("routed again"), "the last, for good"

    def test_ch_02s_extraction_running_first_leaves_ch_01_its_own(self) -> None:
        import threading

        from tests.test_appearance_variants import change

        class SecondArcFirst(Routed):
            """Holds ch_01's extraction, outside the lock, until ch_02's is done."""

            def __init__(self, **kw) -> None:
                super().__init__(**kw)
                self.second_done = threading.Event()
                self.order: list[str] = []

            def complete_json(self, **kw):
                chapter = re.search(r"CHAPTER (ch_\d+):", kw["user"])
                ledger = self._classify(kw["system"], kw["schema"]) == "ledger"
                if ledger and chapter and chapter.group(1) == "ch_01":
                    assert self.second_done.wait(60), "ch_02's extraction never ran"
                result = super().complete_json(**kw)
                if ledger and chapter:
                    self.order.append(chapter.group(1))
                    if chapter.group(1) == "ch_02":
                        self.second_done.set()
                return result

        prov = provider(
            cls=SecondArcFirst,
            ledgers={"ch_02": [{**facts(), "appearance_changes": [change("0083")]}]},
        )
        result = build(prov).run("premise")
        assert prov.order[:2] == ["ch_02", "ch_01"], "the order the old stub broke on"
        looks = result.ledger.appearances["Noh Kiyan"]
        assert [(v.variant_id, v.from_chapter) for v in looks] == [("v2", "ch_02")], (
            "ch_01 records no change of look: it was answered from its own queue"
        )
        (asked,) = prov.users("reconcile")
        assert "- Noh Kiyan (the blueprint's):" in asked


class TestACheckALaterRewriteMadeStale:
    """Reconciliation runs once, before the parts are gated. A gate round
    that then rewrites arc 1's chapter can put on the record exactly what arc
    2 was checked against — the hall burned, and arc 2's courier sleeps in it
    every night — and the report still said arc 2 was checked, clean. A
    resume that checks such an arc again was not priced for it either."""

    BURNED = "The guild hall burned to the ground in chapter one"
    SLEEPS = "The courier sleeps in the guild hall every night"

    def _run(self, path=None):
        from tests.test_gate_rounds import build as rounds
        from tests.test_gate_rounds import closes, distinct, states
        from tests.test_gate_rounds import provider as story

        prov = story(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [states("The guild hall stands on the quay"), states(self.BURNED)],
                "ch_02": [closes("what it wants", "0082", self.SLEEPS)],
            },
            reconcile=[{"contradictions": [], "continuity_warnings": []}],
        )
        return prov, rounds(prov, chapter_workers=2, state_path=path).run("premise")

    def test_it_is_not_reported_as_checked(self) -> None:
        from mnp_story.runner import STALE_REASON

        prov, result = self._run()
        assert prov.count("reconcile") == 1
        facts_now = [f.fact for f in result.ledger.established_facts]
        assert self.BURNED in facts_now and self.SLEEPS in facts_now, "the rewrite was kept"
        assert result.reconciliation == {
            "arcs": [],
            "not_reconciled": [{"arc_id": "arc_2", "reason": STALE_REASON}],
            "rewritten": [],
            "unresolved": [],
        }

    def test_a_resume_that_checks_it_again_is_priced_for_it(self, tmp_path) -> None:
        from mnp_story.runner import stale_reconciliations, work_left

        path = tmp_path / ".work" / "story_state.json"
        self._run(path)
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert stale_reconciliations(state.outline, state) == ["arc_2"]
        kwargs = dict(through_part=None, run_audit=True, run_originality=True)
        delivered = work_left(state, make_plan(2), (2, 2), chapter_workers=2, **kwargs)
        assert delivered.reconcile == (0, 0), "its part shipped: nothing re-checks it"
        state.parts_gated = {}  # as if the ceiling had cut the rounds short
        left = work_left(state, make_plan(2), (2, 2), chapter_workers=2, **kwargs)
        assert left.reconcile == (1, 1) and left.stale == ("arc_2",)
        assert left.pending_gates == (1,)
        assert left.anything, "a paid call, so never quoted as nothing to buy"


class TestACleanRun:
    def test_one_call_per_arc_after_the_first(self) -> None:
        events: list = []
        prov = provider(arcs=3)
        result = build(prov, arcs=3, events=events).run("premise")
        assert prov.count("reconcile") == 2
        assert result.reconciliation == {
            "arcs": ["arc_2", "arc_3"],
            "not_reconciled": [],
            "rewritten": [],
            "unresolved": [],
        }
        progress = [at for stage, _, at in events if stage == "reconcile"]
        assert [(p["arc_id"], p["index"], p["total"]) for p in progress] == [
            ("arc_2", 1, 2),
            ("arc_3", 2, 2),
        ]
        # Arc 3 is checked against both before it.
        assert "(arc_1, arc_2)" in prov.users("reconcile")[1]

    def test_it_runs_before_the_gates(self) -> None:
        events: list = []
        build(provider(), events=events).run("premise")
        stages = [stage for stage, _, _ in events]
        assert stages.index("reconcile") < stages.index("gates")

    def test_a_sequential_run_never_runs_it(self, tmp_path) -> None:
        prov = provider(arcs=3)
        result = build(prov, arcs=3, workers=1).run("premise")
        assert prov.count("reconcile") == 0
        assert result.reconciliation is None
        write_story(tmp_path / "b", result, make_plan(3), premise="p", generator="g", models={})
        report = json.loads((tmp_path / "b" / "quality_report.json").read_text("utf-8"))
        assert report["reconciliation"] is None

    def test_no_audit_skips_it_and_says_so(self) -> None:
        prov = provider(arcs=3)
        result = build(prov, arcs=3).run("premise", run_audit=False)
        assert prov.count("reconcile") == 0
        assert result.reconciliation["arcs"] == []
        assert {r["arc_id"] for r in result.reconciliation["not_reconciled"]} == {
            "arc_2",
            "arc_3",
        }
        assert all("--no-audit" in r["reason"] for r in result.reconciliation["not_reconciled"])


class TestTheCeiling:
    #: Planning bills six stub calls and three chapters nine more: $0.15, just
    #: under. The first reconciliation call crosses it.
    CEILING = 0.155

    def test_it_stops_cleanly_and_the_resume_finishes_it(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        prov = provider(arcs=3)
        result = build(
            prov, arcs=3, costs=CostTracker(max_usd=self.CEILING), state_path=path
        ).run("premise")

        assert prov.count("reconcile") == 1, "the second was refused, not raised"
        assert result.reconciliation["arcs"] == ["arc_2"]
        assert result.reconciliation["not_reconciled"] == [
            {"arc_id": "arc_3", "reason": CEILING_REASON}
        ]
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert set(saved.reconciled) == {"arc_2"}
        assert not saved.parts_gated, "not delivered, so the resume reconciles it"

        again = provider(arcs=3)
        resumed = build(
            again, arcs=3, costs=CostTracker(max_usd=5), state_path=path, resume=True
        ).run("premise")
        assert again.count("reconcile") == 1, "arc 3 only: arc 2's record is unchanged"
        assert "WHAT arc_3" in again.users("reconcile")[0]
        assert resumed.reconciliation["arcs"] == ["arc_2", "arc_3"]
        assert again.count("prose") == 0, "nothing re-bought"


class TestPlacingAFinding:
    def _chapters(self):
        from tests.conftest import make_chapter

        return [
            make_chapter(3, first_scene=11, arc_id="arc_2"),
            make_chapter(4, first_scene=21, arc_id="arc_2"),
        ]

    def test_by_the_chapter_it_names_or_else_by_its_scene(self) -> None:
        report = ReconciliationReport.model_validate(
            {
                "contradictions": [
                    finding("ch_4"),
                    finding("", scene_id="scene 0012"),
                    finding("ch_09"),
                ]
            }
        )
        placed, unplaced = place_findings(report, "arc_2", self._chapters())
        assert [f.chapter_id for f in placed] == ["ch_04", "ch_03"]
        assert placed[1].scene_id == "0012"
        assert len(unplaced) == 1, "a chapter of another arc names nothing to rewrite"


@pytest.mark.parametrize("workers", [2, 3])
def test_the_estimate_prices_it_for_a_parallel_run(workers) -> None:
    from mnp_story.duration import plan_duration
    from mnp_story.estimate import estimate_run

    plan = plan_duration(10800)
    parallel = estimate_run(plan, arcs=6, chapter_workers=workers)
    line = next(x for x in parallel.lines if x.pass_name == "reconcile")
    assert line.calls == 5 and line.basis == "approximated"
    assert all(x.pass_name != "reconcile" for x in estimate_run(plan, arcs=6).lines)
    assert all(
        x.pass_name != "reconcile"
        for x in estimate_run(plan, arcs=6, chapter_workers=workers, run_audit=False).lines
    )
