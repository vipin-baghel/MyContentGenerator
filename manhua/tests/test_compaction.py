"""Ledger compaction. PRD 6.6.

A live ten-chapter run passed the record's 6,000-token prompt budget by
chapter nine, and its protagonist's `knows` passed the forty items a prompt
shows by chapter eight. From then on chapters and audits saw only the newest
lines: a three-hour story would write its last third without its first
third's facts. Compaction merges the oldest lines into fewer, denser ones.

The properties tested here are the ones that make that safe:

* **Over budget, one compaction, and the prompt fits** — and never more than
  one call per chapter boundary.
* **A view, never the record.** The record keeps every fact; a digest is
  keyed by exactly what it covers, reused while that is unchanged (a resume,
  a gate rewrite's record) and never shown once a rewrite changes it.
* **Nothing dropped.** A reply that leaves a line out of every merged line is
  repaired; one that cannot be is a fallback, not a lost fact.
* **Never-compacted fields stay**: tiers, the living and the dead, where
  everyone is, the open questions, the looks.
* **Money**: the ceiling is checked first, a failed call is booked, and both
  fall back to the bounded view with a warning.
* **Both write paths**, with the event in both.

Every provider is stubbed.
"""

from __future__ import annotations

import json
import re

import pytest
from tests.conftest import make_chapter
from tests.test_bible import AUDIT_CLEAN, bible_payload
from tests.test_parallel import LockedProvider
from tests.test_runner import (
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
from mnp_core.infra.errors import ProviderServerError
from mnp_story.bundle import write_story
from mnp_story.compaction import (
    LIST_KEEP,
    CompactedRecord,
    _problems,
    plan_compaction,
)
from mnp_story.gates import GateConfig
from mnp_story.ledger import LEDGER_TOKEN_BUDGET, Ledger, fold_update
from mnp_story.models import MAX_STATE_ITEMS, LedgerUpdate
from mnp_story.runner import CEILING_REASON, RunBudget, StoryRunner
from mnp_story.state import StoryState

#: Small enough that three chapters of six facts outgrow it.
BUDGET = 300
#: Small enough that two chapters of six facts outgrow it, for a whole run:
#: the third chapter's prompt is the first compacted.
RUN_BUDGET = 250


def facts_of(n: int, count: int = 6) -> list[str]:
    """Facts that name their chapter, ~95 characters each."""
    return [
        f"Rule {i} of chapter {n}: the quay lamps stay dark once snuffed, and the "
        "wardens log each."
        for i in range(count)
    ]


def update(**kw) -> LedgerUpdate:
    return LedgerUpdate.model_validate({"protagonist_tier": "", **kw})


def record(
    chapters: int,
    *,
    facts: dict[int, list[str]] | None = None,
    extra: dict[int, dict] | None = None,
) -> Ledger:
    """A record folded chapter by chapter, as the runner rebuilds one.
    `extra` adds to a chapter's update, by chapter number."""
    led = Ledger()
    for n in range(1, chapters + 1):
        fold_update(
            led,
            update(
                established_facts=(facts or {}).get(n) or facts_of(n),
                **(extra or {}).get(n, {}),
            ),
            make_chapter(n, scenes=5, first_scene=1 + (n - 1) * 5),
            tier_ladder=["F", "E", "D"],
        )
    return led


def _numbered(block: str) -> list[int]:
    return [int(m.group(1)) for m in re.finditer(r"^(\d+)\. ", block, re.M)]


def _groups(numbers: list[int], size: int) -> list[list[int]]:
    return [numbers[i : i + size] for i in range(0, len(numbers), size)]


def merge_all(user: str, *, size: int = 4) -> dict:
    """A compaction that does as asked: every numbered line merged, `size` at
    a time, facts and lists alike."""
    out: dict = {"facts": [], "lists": []}
    if "FACTS TO MERGE —" in user:
        block = user.split("FACTS TO MERGE —", 1)[1].split("\n\n", 1)[0]
        out["facts"] = [
            {"text": f"Merged fact of lines {g[0]}-{g[-1]}.", "replaces": g}
            for g in _groups(_numbered(block), size)
        ]
    if "LISTS TO MERGE —" in user:
        section = user.split("LISTS TO MERGE —", 1)[1]
        for block in section.split("\n\n")[:-1] if "Every numbered" in section else []:
            heading = re.search(r"^(.+?) — (injuries|abilities|knows): the oldest", block, re.M)
            if heading is None:
                continue
            out["lists"].append(
                {
                    "name": heading.group(1).strip(),
                    "list_name": heading.group(2),
                    "items": [
                        {"text": f"merged items {g[0]}-{g[-1]}", "replaces": g}
                        for g in _groups(_numbered(block), size)
                    ],
                }
            )
    return out


def make_runner(provider, *, costs=None, budget=BUDGET, events=None, **kw) -> StoryRunner:
    return StoryRunner(
        provider=provider,
        plan=make_plan(kw.pop("arcs", 3)),
        costs=costs or CostTracker(),
        retry=NO_WAIT,
        budget=kw.pop("run_budget", RunBudget(max_gate_rounds=0)),
        protected=PROTECTED,
        ledger_budget=budget,
        on_progress=(
            (lambda stage, detail, **at: events.append((stage, detail, at)))
            if events is not None
            else None
        ),
        **kw,
    )


def compactions(events) -> list[dict]:
    return [at for stage, _, at in events if stage == "compaction"]


# -- over the budget -----------------------------------------------------------------------


class TestOverTheBudget:
    def test_it_compacts_once_and_the_prompt_fits(self) -> None:
        led = record(3)
        assert led.approx_tokens() > BUDGET
        before = led.model_dump()
        events: list = []
        provider = ScriptedProvider(compaction=[merge_all])
        runner = make_runner(provider, events=events)

        text, notes = runner._record_text(led, chapter_id="ch_04")

        assert provider.count("compaction") == 1
        assert notes == [], "the whole record is in the prompt, merged"
        assert len(text) // 4 <= BUDGET
        assert "Rule 0 of chapter 1:" not in text
        assert "[merged ch_01-ch_02] Merged fact of lines 5-8." in text
        assert "Rule 5 of chapter 3:" in text, "the newest chapter stays as written"
        assert "stand for several earlier facts" in text, "and the prompt says so"
        assert led.model_dump() == before, "the record itself is untouched"
        (event,) = compactions(events)
        assert event["compacted"] is True
        assert event["tokens_before"] > BUDGET >= event["tokens_after"]
        assert (event["facts_merged"], event["facts_into"]) == (12, 3)
        assert event["chapter_id"] == "ch_04" and event["through"] == "ch_03"

    def test_under_the_budget_nothing_is_called(self) -> None:
        provider = ScriptedProvider(compaction=[merge_all])
        text, notes = make_runner(provider, budget=6000)._record_text(record(3))
        assert provider.count("compaction") == 0
        assert notes == [] and "Rule 0 of chapter 1:" in text

    def test_it_merges_the_oldest_and_never_the_newest_chapter(self) -> None:
        plan = plan_compaction(record(3), {}, budget=BUDGET)
        assert plan is not None and plan.facts is not None
        assert plan.facts.covers == 12, "chapters one and two; three is the newest"
        assert all("chapter 3" not in s.text for s in plan.facts.sources)
        assert plan.facts.asked < len(plan.facts.sources)


# -- a view, never the record ------------------------------------------------------------


class TestTheDigestIsAView:
    def test_an_unchanged_record_reuses_it(self) -> None:
        """A resume, or a gate rewrite's record rebuilt from the same updates."""
        provider = ScriptedProvider(compaction=[merge_all])
        runner = make_runner(provider)
        runner._record_text(record(3))
        again, notes = runner._record_text(record(3))
        assert provider.count("compaction") == 1
        assert notes == [] and "[merged" in again

    def test_a_rewrite_that_changes_a_covered_fact_is_compacted_again(self) -> None:
        provider = ScriptedProvider(compaction=[merge_all])
        runner = make_runner(provider)
        runner._record_text(record(3))
        rewritten = record(3, facts={1: [f.replace("lamps", "bells") for f in facts_of(1)]})
        runner._record_text(rewritten)
        assert provider.count("compaction") == 2, "the old digest no longer matches"
        assert len(runner.digests) == 2, "and is kept for a record it still matches"

    def test_a_stale_digest_is_never_shown(self) -> None:
        provider = ScriptedProvider(compaction=[merge_all])
        runner = make_runner(provider)
        runner._record_text(record(3))
        rewritten = record(3, facts={1: [f.replace("lamps", "bells") for f in facts_of(1)]})
        # Measured, never compacted: the old digest does not stand in for it.
        shown = rewritten.rendered(token_budget=BUDGET, digests=runner.digests, quiet=True)
        assert shown.merged_facts == 0 and shown.bounded

    def test_a_record_that_fits_is_shown_as_written_though_a_digest_matches(self) -> None:
        """The record before an early chapter's gate rewrite holds only what a
        digest covers, and fits: it is shown whole, not merged."""
        provider = ScriptedProvider(compaction=[merge_all])
        runner = make_runner(provider)
        runner._record_text(record(3))
        early = record(2)
        (digest,) = runner.digests.values()
        assert digest.covers == len(early.established_facts), "the digest matches it"
        text, notes = runner._record_text(early)
        assert provider.count("compaction") == 1 and notes == []
        assert "Rule 0 of chapter 1:" in text and "[merged" not in text

    def test_the_audit_command_is_shown_the_runs_digests(self) -> None:
        """`mnp-story audit` rewinds the record per chapter; where the run's
        digest still matches, it reads the merged view the run's audit did."""
        from tests.conftest import make_script

        from mnp_story.recheck import _record_before

        # Past the real budget, which the audit command renders against.
        led = record(14, facts={n: facts_of(n, 20) for n in range(1, 15)})
        assert led.approx_tokens() > LEDGER_TOKEN_BUDGET
        runner = make_runner(
            ScriptedProvider(compaction=[merge_all]), budget=LEDGER_TOKEN_BUDGET
        )
        runner._record_text(led)
        script = make_script(chapters=15, scenes_per_chapter=5)
        bounded = _record_before(led, script.chapters[14], script)
        merged = _record_before(led, script.chapters[14], script, digests=runner.digests)
        assert "Rule 0 of chapter 1:" not in bounded and "are not shown" in bounded
        assert "[merged ch_01" in merged and "are not shown" not in merged

    def test_the_record_keeps_every_fact(self) -> None:
        led = record(3)
        make_runner(ScriptedProvider(compaction=[merge_all]))._record_text(led)
        assert len(led.established_facts) == 18


# -- nothing dropped -----------------------------------------------------------------------


class TestNothingIsDropped:
    def test_a_reply_that_loses_a_line_is_sent_back(self) -> None:
        plan = plan_compaction(record(3), {}, budget=BUDGET)
        reply = CompactedRecord.model_validate(merge_all(_user(plan)))
        reply.facts[0].replaces = reply.facts[0].replaces[1:]
        problems = _problems(reply, plan)
        assert any("in no merged line's `replaces`" in p for p in problems)

    def test_a_reply_that_merges_nothing_is_sent_back(self) -> None:
        plan = plan_compaction(record(3), {}, budget=BUDGET)
        one_each = {
            "facts": [{"text": f"line {n}", "replaces": [n]} for n in range(1, 13)],
            "lists": [],
        }
        problems = _problems(CompactedRecord.model_validate(one_each), plan)
        assert any("is no merge" in p for p in problems)

    def test_a_reply_that_cannot_be_repaired_falls_back_and_is_booked(self) -> None:
        def loses_one(user: str) -> dict:
            reply = merge_all(user)
            reply["facts"][0]["replaces"] = reply["facts"][0]["replaces"][1:]
            return reply

        provider = ScriptedProvider(compaction=[loses_one])
        costs = CostTracker()
        text, notes = make_runner(provider, costs=costs)._record_text(record(3))
        assert provider.count("compaction") == 2, "one repair, then no more"
        assert "in no merged line's `replaces`" in provider.users("compaction")[1]
        assert costs.by_stage["compaction"] and costs.by_stage["compaction_repair"]
        assert notes and "compaction failed" in notes[0]
        assert len(text) // 4 <= BUDGET, "the bounded view"


def _user(plan) -> str:
    from mnp_story.compaction import _prompt

    return _prompt(plan)


# -- never compacted -----------------------------------------------------------------------


class TestWhatIsNeverCompacted:
    def test_tiers_the_dead_places_threads_and_looks_stay(self) -> None:
        extra = {
            1: {
                "protagonist_tier": "E",
                "character_states": [
                    {"name": "Noh Kiyan", "tier": "E", "location": "the flooded pier"},
                    {"name": "Seo Danbi", "alive": False},
                ],
                "deaths": ["Seo Danbi"],
                "threads": [{"label": "who snuffs the lamps", "status": "open"}],
                "appearance_changes": [
                    {
                        "name": "Noh Kiyan",
                        "scene_id": "0001",
                        "appearance_delta": "a burn scar across the jaw",
                        "appearance": "A lean young man with a burn scar across the "
                        "jaw, dark coat, scuffed boots, tired grey eyes.",
                    }
                ],
            }
        }
        led = record(3, extra=extra)
        before = led.model_dump()
        provider = ScriptedProvider(compaction=[merge_all])
        text, _ = make_runner(provider, budget=BUDGET + 120)._record_text(led)
        assert provider.count("compaction") == 1
        assert "Protagonist tier: E" in text
        assert "Noh Kiyan: tier E, the flooded pier" in text
        assert "Seo Danbi: DEAD" in text and "may not appear or act" in text
        assert "who snuffs the lamps" in text
        assert "a burn scar across the jaw (ch_01)" in text
        # Nor anything outside the facts and the lists: the record is as it was.
        assert led.model_dump() == before
        assert "who snuffs the lamps" not in provider.users("compaction")[0]
        assert "flooded pier" not in provider.users("compaction")[0]


# -- lists at the cap ----------------------------------------------------------------------


def _knowing(items: int) -> Ledger:
    """A protagonist who has learned `items` things, fifteen a chapter."""
    led = Ledger()
    for chapter, start in enumerate(range(0, items, 15), start=1):
        knows = [f"secret {i} of the quay" for i in range(start, min(items, start + 15))]
        fold_update(
            led,
            update(character_states=[{"name": "Noh Kiyan", "knows": knows}]),
            make_chapter(chapter, scenes=5, first_scene=1 + (chapter - 1) * 5),
            tier_ladder=[],
        )
    return led


class TestAListPastItsCap:
    def test_it_is_merged_instead_of_held_back(self) -> None:
        led = _knowing(45)
        provider = ScriptedProvider(compaction=[merge_all])
        text, notes = make_runner(provider, budget=6000)._record_text(led)
        assert provider.count("compaction") == 1, "the list alone overflows"
        assert notes == []
        assert "knows: [earlier, merged: merged items 1-4;" in text
        assert "earlier not shown" not in text
        assert "secret 44 of the quay" in text and "secret 0 of the quay," not in text
        assert len(led.character_states["Noh Kiyan"].knows) == 45, "the record keeps all"
        (asked,) = provider.users("compaction")
        assert f"the oldest {45 - LIST_KEEP}" in asked

    def test_without_a_compaction_the_oldest_are_held_back_and_said(self) -> None:
        led = _knowing(45)
        costs = CostTracker(max_usd=0.001)
        costs.total_usd = 0.01
        provider = ScriptedProvider(compaction=[merge_all])
        text, notes = make_runner(provider, costs=costs, budget=6000)._record_text(led)
        assert provider.count("compaction") == 0
        assert f"[{45 - MAX_STATE_ITEMS} earlier not shown]" in text
        assert notes and "the oldest 5 of Noh Kiyan's knows" in notes[0]

    def test_at_the_records_bound_its_digest_survives_the_oldest_dropping(self) -> None:
        """Past `MAX_RECORD_ITEMS` the fold drops the oldest item at every
        addition, and a digest matched by the hash of its exact prefix never
        matched again: a paid call re-merged some 224 items before every
        chapter from then on. Matched by content, it covers what of it the
        list still holds, and the next is due only once growth refills it."""
        from mnp_story.models import MAX_RECORD_ITEMS

        led = _knowing(MAX_RECORD_ITEMS + 15)
        knows = led.character_states["Noh Kiyan"].knows
        assert len(knows) == MAX_RECORD_ITEMS, "the fold keeps the newest"
        # Eight merged items, the most a list is asked for, whatever it covers.
        into_eight = lambda user: merge_all(user, size=-(-len(_numbered(user)) // 8))  # noqa: E731
        provider = ScriptedProvider(compaction=[into_eight] * 3)
        runner = make_runner(provider, budget=6000)
        runner._record_text(led)
        assert provider.count("compaction") == 1

        chapter = 100

        def learn(*items: str) -> None:
            nonlocal chapter
            chapter += 1
            fold_update(
                led,
                update(character_states=[{"name": "Noh Kiyan", "knows": list(items)}]),
                make_chapter(chapter, scenes=5, first_scene=1 + (chapter - 1) * 5),
                tier_ladder=[],
            )

        for n in range(3):
            learn(f"a new secret {n}")
            text, notes = runner._record_text(led)
            assert provider.count("compaction") == 1, "no call before every chapter"
            assert "knows: [earlier, merged: merged items 1-28;" in text
            assert f"a new secret {n}" in text and notes == []
        for n in range(3, 20):
            learn(f"a new secret {n}")
            runner._record_text(led)
        assert provider.count("compaction") == 2, "once growth passes the prompt's cap again"

    def test_extraction_is_shown_the_newest_as_written(self) -> None:
        from mnp_story.ledger import _recorded_states

        shown = _recorded_states(_knowing(45))
        assert "(5 older knows are recorded and carry forward)" in shown
        assert "knows: secret 44 of the quay" in shown
        assert "secret 4 of the quay" not in shown


# -- money ---------------------------------------------------------------------------------


class TestTheCeilingAndFailures:
    def test_past_the_ceiling_it_is_not_called_and_says_so(self) -> None:
        costs = CostTracker(max_usd=0.001)
        costs.total_usd = 0.01
        events: list = []
        provider = ScriptedProvider(compaction=[merge_all])
        text, notes = make_runner(provider, costs=costs, events=events)._record_text(record(3))
        assert provider.count("compaction") == 0
        assert len(text) // 4 <= BUDGET, "the bounded view"
        assert "earlier facts, ch_01 to" in text
        assert notes and CEILING_REASON in notes[0] and "not shown" in notes[0]
        (event,) = compactions(events)
        assert event["compacted"] is False and CEILING_REASON in event["reason"]

    def test_a_failed_call_is_booked_and_falls_back(self) -> None:
        class Down(ScriptedProvider):
            def complete_json(self, **kw):
                if self._classify(kw["system"], kw["schema"]) == "compaction":
                    raise ProviderServerError("provider fell over")
                return super().complete_json(**kw)

        costs = CostTracker()
        text, notes = make_runner(Down(), costs=costs)._record_text(record(3))
        assert costs.failed_calls == 1 and costs.unknown_cost_calls == 1
        assert notes and "compaction failed" in notes[0]
        assert len(text) // 4 <= BUDGET


# -- the whole run -------------------------------------------------------------------------


def _chapter_facts(user: str) -> dict:
    cid = re.search(r"CHAPTER ch_(\d+):", user).group(1)
    return {"protagonist_tier": "", "established_facts": facts_of(int(cid))}


def _provider(cls=ScriptedProvider, *, arcs: int = 3, per_arc: int = 1) -> ScriptedProvider:
    return cls(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=arcs, chapters_per_arc=per_arc)],
        chapter_outline=[chapter_plans(per_arc)],
        prose=[prose()],
        ledger=[_chapter_facts],
        audit=[AUDIT_OK],
        compaction=[merge_all],
    )


def _continuity(prompt: str) -> str:
    return prompt.split("CONTINUITY SO FAR\n", 1)[1].split("\n\nPREVIOUS CHAPTER ENDED", 1)[0]


class TestASequentialRun:
    def test_the_third_chapter_is_written_and_audited_against_the_merged_record(
        self, tmp_path
    ) -> None:
        events: list = []
        provider = _provider()
        costs = CostTracker()
        result = make_runner(
            provider,
            costs=costs,
            events=events,
            arcs=3,
            arcs_range=(3, 3),
            budget=RUN_BUDGET,
            state_path=tmp_path / ".work" / "story_state.json",
        ).run("premise")

        assert provider.count("compaction") == 1, "once, before chapter three"
        third_prose, third_audit = provider.users("prose")[2], provider.users("audit")[2]
        for prompt in (third_prose, third_audit):
            assert "[merged ch_01]" in prompt and "Rule 0 of chapter 1:" not in prompt
        assert len(_continuity(third_prose)) // 4 <= RUN_BUDGET
        assert result.compactions == result.compactions_total == 1
        assert len(result.ledger.established_facts) == 18, "nothing pruned"
        assert costs.by_stage["compaction"] == pytest.approx(0.01)
        (event,) = compactions(events)
        assert event["compacted"] and event["chapter_id"] == "ch_03"

        state = StoryState.model_validate_json(
            (tmp_path / ".work" / "story_state.json").read_text(encoding="utf-8")
        )
        assert state.compactions == 1 and len(state.digests) == 1

        write_story(tmp_path / "b", result, make_plan(3), premise="p", generator="g", models={})
        report = json.loads((tmp_path / "b" / "quality_report.json").read_text("utf-8"))
        assert report["compactions"] == 1
        assert report["reconciliation"] is None, "nothing to reconcile, and said so"

    def test_a_compaction_survives_a_chapter_that_fails_after_it(self, tmp_path) -> None:
        """Paid for at the start of chapter three; the chapter fails; the resume
        reuses it rather than buying it again."""

        class ProseFailsOnce(ScriptedProvider):
            failed = False

            def complete_json(self, **kw):
                stage = self._classify(kw["system"], kw["schema"])
                if stage == "prose" and self.count("prose") == 2 and not self.failed:
                    ProseFailsOnce.failed = True
                    raise ProviderServerError("provider fell over")
                return super().complete_json(**kw)

        path = tmp_path / ".work" / "story_state.json"
        first = _provider(ProseFailsOnce)
        with pytest.raises(ProviderServerError):
            make_runner(
                first, arcs=3, arcs_range=(3, 3), budget=RUN_BUDGET, state_path=path
            ).run("premise")
        assert first.count("compaction") == 1
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert len(saved.chapters) == 2 and len(saved.digests) == 1

        again = _provider()
        make_runner(
            again, arcs=3, arcs_range=(3, 3), budget=RUN_BUDGET, state_path=path, resume=True
        ).run("premise")
        assert again.count("compaction") == 0, "the cached digest still matches"
        assert "[merged ch_01]" in again.users("prose")[0]

    def test_an_old_checkpoint_loads_with_none(self) -> None:
        raw = json.loads(StoryState().model_dump_json())
        for key in ("digests", "compactions", "reconciled"):
            raw.pop(key)
        state = StoryState.model_validate(raw)
        assert state.digests == {} and state.compactions == 0 and state.reconciled == {}


class TestAParallelRun:
    def test_each_arcs_record_and_the_merged_record_are_compacted(self) -> None:
        events: list = []
        provider = _provider(LockedProvider, arcs=2, per_arc=3)
        StoryRunner(
            provider=provider,
            plan=make_plan(6),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=PROTECTED,
            arcs_range=(2, 2),
            chapter_workers=2,
            ledger_budget=RUN_BUDGET,
            on_progress=lambda stage, detail, **at: events.append((stage, detail, at)),
        ).run("premise")

        # One in each arc before its third chapter, and one for the merged
        # record the reconciliation audit reads.
        assert provider.count("compaction") == 3
        thirds = [p for p in provider.users("prose") if re.search(r"CHAPTER ch_0[36]:", p)]
        assert len(thirds) == 2 and all("[merged" in p for p in thirds)
        (reconciled,) = provider.users("reconcile")
        assert "[merged ch_01]" in reconciled
        done = compactions(events)
        assert len(done) == 3 and all(e["compacted"] for e in done)
        assert {e.get("arc_id") for e in done} >= {"arc_2"}, "the reconciliation's own"
