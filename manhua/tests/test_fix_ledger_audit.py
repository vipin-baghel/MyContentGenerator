"""The continuity ledger and the per-chapter audit: five fixes. PRD 6.6-6.8.

1. `--gate-failure warn` never regenerates (PRD 6.8), the per-chapter audit's
   rewrite included: it used to spend a regeneration on every major.
2. What the record shows a prompt (PRD 6.6): the timeline, folded from every
   update, reached no prompt; the used set-pieces were cut to the newest
   twelve whatever the size, and the budget measured the same capped view.
3. Minor audit findings are logged and reported (PRD 6.7): they survived
   only in `.work/*.audit.json`.
4. No character's tier decreases (PRD 6.6): only the protagonist's was held.
5. A list-only compaction is explained in the prompt, as a fact merge is.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from tests.test_cli_json import Queued, audit, inject, lines
from tests.test_ledger import TIERS, chapter, update
from tests.test_runner import AUDIT_BAD, full_provider, outline_payload, runner

from mnp_story.bundle import quality_report
from mnp_story.ledger import (
    BOUNDED_SHARE,
    LEDGER_TOKEN_BUDGET,
    Digest,
    DigestEntry,
    Ledger,
    list_key,
)
from mnp_story.models import CharacterState
from mnp_story.runner import RunBudget

MINOR = {
    "severity": "minor",
    "scene_id": "0003",
    "claim": "The lamp is lit with a match",
    "conflicts_with": "Lamps on the quay are lit with flint",
    "suggested_fix": "Use flint",
}
AUDIT_MINOR = {"contradictions": [MINOR], "continuity_warnings": []}


# -- 1. warn never buys an audit rewrite ---------------------------------------------


class TestWarnNeverRewritesForTheAudit:
    def test_a_major_under_warn_is_reported_and_not_rewritten(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_BAD])
        budget = RunBudget(max_total_regenerations=6, max_gate_rounds=0)
        result = runner(provider, budget=budget, gate_policy="warn").run("premise")

        assert provider.count("prose") == 2, "one draft a chapter, no rewrite"
        assert provider.count("audit") == 2
        assert result.regenerations == 0
        assert budget.used == 0
        assert any(
            w.startswith("ch_01: 1 unresolved contradiction(s)")
            and "not rewritten under --gate-failure warn" in w
            for w in result.warnings
        )
        # Reported in the bundle's report as the default policy reports it.
        report = quality_report(result)
        assert [c["chapter_id"] for c in report["unresolved_contradictions"]] == [
            "ch_01",
            "ch_02",
        ]

    def test_the_default_policy_still_rewrites(self) -> None:
        """The control: what `regenerate` does is unchanged."""
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_BAD])
        budget = RunBudget(max_total_regenerations=6, max_gate_rounds=0)
        result = runner(provider, budget=budget).run("premise")
        assert provider.count("prose") == 4, "one audit rewrite a chapter"
        assert result.regenerations == 2
        assert any("after the regeneration budget" in w for w in result.warnings)


# -- 2. the timeline and the used set-pieces reach the prompt ------------------------


def _record(**kw) -> Ledger:
    led = Ledger()
    led.apply(update(**kw), chapter(), tier_ladder=TIERS)
    return led


class TestTheTimelineIsShown:
    def test_it_is_rendered(self) -> None:
        text = _record(elapsed="three days inside the sealed gate").render()
        assert "Time elapsed, by chapter:" in text
        assert "- ch_01: three days inside the sealed gate" in text

    def test_the_budget_counts_it(self) -> None:
        bare = _record()
        timed = _record(elapsed="three days inside the sealed gate")
        assert timed.approx_tokens() > bare.approx_tokens()
        assert timed.rendered().tokens > bare.rendered().tokens

    def test_every_chapter_and_audit_is_shown_it(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[{"protagonist_tier": "", "elapsed": "one long night on the quay"}],
        )
        runner(provider).run("premise")
        assert "ch_01: one long night on the quay" in provider.users("prose")[1]
        assert "ch_01: one long night on the quay" in provider.users("audit")[1]

    def test_past_the_budget_the_newest_that_fit_are_shown_and_counted(self) -> None:
        led = Ledger()
        for n in range(1, 41):
            led.apply(
                update(elapsed=f"day {n} of the long siege, counted by the bell"),
                chapter(f"ch_{n:02d}", first=1 + (n - 1) * 5),
                tier_ladder=TIERS,
            )
        budget = 400
        shown = led.rendered(token_budget=budget, quiet=True)
        assert shown.hidden_timeline > 0
        assert f"({shown.hidden_timeline} earlier entries not shown)" in shown.text
        assert "ch_40: day 40 of the long siege" in shown.text, "the newest kept"
        assert "ch_01: day 1 of the long siege" not in shown.text
        assert f"the oldest {shown.hidden_timeline} timeline" in shown.shortfall()
        assert shown.bounded
        # What it holds is measured whole, as for every other section.
        assert shown.tokens == led.approx_tokens()


class TestEveryUsedSetPieceIsShownWhileItFits:
    PIECES = tuple(f"set piece number {i}" for i in range(30))

    def test_all_of_them_within_the_budget(self) -> None:
        led = _record(set_pieces=self.PIECES[:12])
        led.apply(update(set_pieces=self.PIECES[12:24]), chapter("ch_02", 6), tier_ladder=TIERS)
        led.apply(update(set_pieces=self.PIECES[24:]), chapter("ch_03", 11), tier_ladder=TIERS)
        shown = led.rendered(quiet=True)
        assert not shown.bounded
        for piece in self.PIECES:
            assert f"{piece};" in shown.text or shown.text.endswith(piece)
        assert "earlier not shown" not in shown.text

    def test_the_budget_counts_every_one(self) -> None:
        """It used to measure the newest twelve, as it showed them."""
        twelve = _record(set_pieces=self.PIECES[:12])
        more = twelve.model_copy(deep=True)
        more.apply(
            update(set_pieces=self.PIECES[12:24]), chapter("ch_02", 6), tier_ladder=TIERS
        )
        extra = sum(len(p) + 2 for p in self.PIECES[12:24]) // 4
        assert more.approx_tokens() - twelve.approx_tokens() >= extra - 2

    def test_past_the_budget_the_newest_that_fit_are_shown_and_counted(self) -> None:
        led = Ledger()
        for n in range(1, 11):
            led.apply(
                update(
                    set_pieces=[
                        f"a long distinctive set piece {n}-{i} on the quay" for i in range(6)
                    ]
                ),
                chapter(f"ch_{n:02d}", first=1 + (n - 1) * 5),
                tier_ladder=TIERS,
            )
        budget = 500
        assert led.approx_tokens() > budget
        shown = led.rendered(token_budget=budget, quiet=True)
        hidden = shown.hidden_set_pieces
        assert 0 < hidden < 60
        assert f"Already used (do not repeat): [{hidden} earlier not shown]; " in shown.text
        assert "set piece 10-5 on the quay" in shown.text, "the newest kept"
        assert "set piece 1-0 on the quay" not in shown.text
        assert f"the oldest {hidden} used set-piece(s)" in shown.shortfall()
        line = next(x for x in shown.text.splitlines() if x.startswith("Already used"))
        # Within its share of the budget, give or take its heading.
        assert len(line) <= budget * 4 * BOUNDED_SHARE + 60
        assert shown.tokens == led.approx_tokens()

    def test_the_default_budget_holds_a_measured_runs_worth(self) -> None:
        """A measured run recorded 58 over ten chapters: all are shown."""
        led = Ledger()
        for n in range(1, 11):
            led.apply(
                update(set_pieces=[f"scene type {n}-{i}" for i in range(6)]),
                chapter(f"ch_{n:02d}", first=1 + (n - 1) * 5),
                tier_ladder=TIERS,
            )
        shown = led.rendered(token_budget=LEDGER_TOKEN_BUDGET, quiet=True)
        assert shown.hidden_set_pieces == 0
        assert "scene type 1-0" in shown.text


# -- 3. minor findings are logged and reported ---------------------------------------


class TestMinorFindingsAreReported:
    def test_they_reach_the_chapter_warnings_and_the_report(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_MINOR])
        result = runner(provider).run("premise")

        assert provider.count("prose") == 2, "a minor is never regenerated"
        assert result.regenerations == 0
        assert any(
            w.startswith("ch_01: minor contradiction [0003] The lamp is lit with a match")
            for w in result.warnings
        )
        report = quality_report(result)
        assert report["minor_contradictions"] == [
            {"chapter_id": "ch_01", **MINOR},
            {"chapter_id": "ch_02", **MINOR},
        ]
        assert report["unresolved_contradictions"] == []
        json.dumps(report)

    def test_they_are_logged(self, caplog) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_MINOR])
        with caplog.at_level(logging.INFO, logger="mnp_story.audit"):
            runner(provider).run("premise")
        assert any(
            "ch_01 minor contradiction" in r.getMessage() and "match" in r.getMessage()
            for r in caplog.records
        )

    def test_the_audit_command_reports_them_in_json(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(AUDIT_MINOR))
        result = audit(story_bundle, "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "clean", "a minor is no contradiction verdict"
        assert payload["contradictions"] == 0
        assert payload["minor_contradictions"] == 2
        first = payload["chapters"][0]
        assert first["clean"] is True
        assert first["contradictions"] == []
        assert first["minor_contradictions"] == [MINOR]

    def test_the_audit_command_reports_them_on_the_console(
        self, story_bundle, monkeypatch
    ) -> None:
        inject(monkeypatch, Queued(AUDIT_MINOR))
        result = audit(story_bundle)
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "minor ch_01: [0003] The lamp is lit with a match" in text
        assert "fix Use flint" in text

    def test_the_audit_commands_event_counts_them(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(AUDIT_MINOR))
        result = audit(story_bundle, "--log-json")
        [finish] = [e for e in lines(result.stderr) if e.get("event") == "run.finish"]
        assert finish["minor_contradictions"] == 2
        assert finish["contradictions"] == 0

    def test_renumbering_repoints_them(self, tmp_path) -> None:
        from mnp_story.validate import _relink_files

        (tmp_path / "quality_report.json").write_text(
            json.dumps({"minor_contradictions": [{"chapter_id": "ch_01", **MINOR}]}),
            encoding="utf-8",
        )
        result = SimpleNamespace(sidecars=SimpleNamespace(ledger=None), relinked={})
        _relink_files(tmp_path, result, {"0003": "0002"})
        data = json.loads((tmp_path / "quality_report.json").read_text(encoding="utf-8"))
        assert data["minor_contradictions"][0]["scene_id"] == "0002"
        assert result.relinked["quality_report.json"] == 1


# -- 4. no character's tier falls ----------------------------------------------------


class TestACharactersTierCannotFall:
    def _with(self, tier: str) -> Ledger:
        return Ledger(
            through_chapter="ch_01",
            character_states={"Seo Danbi": CharacterState(name="Seo Danbi", tier=tier)},
        )

    def test_a_regression_keeps_the_recorded_tier_and_is_corrected(self) -> None:
        led = self._with("C")
        problems = led.apply(
            update(
                character_states=[{"name": "Seo Danbi", "tier": "E", "location": "the pier"}]
            ),
            chapter("ch_02", 6),
            tier_ladder=TIERS,
        )
        state = led.character_states["Seo Danbi"]
        assert state.tier == "C"
        assert state.location == "the pier", "the rest of the change still lands"
        assert any("Seo Danbi's tier would regress 'C' -> 'E'" in p for p in problems)

    def test_a_rise_is_taken(self) -> None:
        led = self._with("E")
        problems = led.apply(
            update(character_states=[{"name": "Seo Danbi", "tier": "B"}]),
            chapter("ch_02", 6),
            tier_ladder=TIERS,
        )
        assert led.character_states["Seo Danbi"].tier == "B"
        assert not any("regress" in p for p in problems)

    def test_a_tier_off_the_ladder_is_compared_with_nothing(self) -> None:
        led = self._with("C")
        led.apply(
            update(character_states=[{"name": "Seo Danbi", "tier": "guild captain"}]),
            chapter("ch_02", 6),
            tier_ladder=TIERS,
        )
        assert led.character_states["Seo Danbi"].tier == "guild captain"


# -- 5. a list-only compaction is explained ------------------------------------------


class TestAListMergeIsExplained:
    ITEMS = tuple(f"secret {i} of the quay" for i in range(45))

    def _knowing(self) -> Ledger:
        return Ledger(
            through_chapter="ch_03",
            character_states={
                "Noh Kiyan": CharacterState(name="Noh Kiyan", knows=list(self.ITEMS))
            },
        )

    def _digest(self) -> Digest:
        covers = 29
        return Digest(
            kind="list",
            key=list_key("Noh Kiyan", "knows", self.ITEMS[:covers]),
            covers=covers,
            who="Noh Kiyan",
            list_name="knows",
            entries=[DigestEntry(text="the quay's first twenty-nine secrets")],
        )

    def test_the_prompt_says_what_a_merged_list_entry_is(self) -> None:
        digest = self._digest()
        text = self._knowing().render(digests={digest.key: digest})
        assert "[earlier, merged: the quay's first twenty-nine secrets]" in text
        assert "An [earlier, merged: ...] entry stands for several" in text
        assert "may still be recorded" in text
        # No fact was merged, so the facts' sentence is not said.
        assert "Lines marked [merged" not in text

    def test_nothing_merged_nothing_said(self) -> None:
        text = self._knowing().render()
        assert "[earlier, merged:" not in text
        assert "An [earlier, merged: ...] entry" not in text
