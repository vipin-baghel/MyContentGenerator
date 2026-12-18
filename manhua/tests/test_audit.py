"""Pass 1f. PRD section 6.7.

Severity is the whole design here. A `major` finding costs a full chapter
regeneration, so the audit must be accurate in both directions: a missed
contradiction ships a visible error into a multi-hour video, and a fabricated
one burns money and usually makes the chapter worse.
"""

from __future__ import annotations

import pytest
from tests.test_bible import StubProvider

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter, Scene
from mnp_story.audit import AuditReport, audit_chapter

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)
LEDGER = "Through ch_02. Dead (may not appear or act): Seo Danbi (ch_02)."


def chapter(chapter_id: str = "ch_03") -> Chapter:
    return Chapter(
        chapter_id=chapter_id,
        title="A Chapter",
        scenes=[
            Scene(
                scene_id=f"{i:04d}",
                narration=f"Something happened for the {i} time and it mattered.",
                image_prompt="a figure at a sealing gate, rain, low angle",
            )
            for i in range(1, 6)
        ],
    )


def finding(severity: str = "major", **kw) -> dict:
    base = {
        "severity": severity,
        "scene_id": "0003",
        "claim": "Seo Danbi shouts a warning",
        "conflicts_with": "Seo Danbi died in ch_02",
        "suggested_fix": "Replace with Noh Kiyan, present and alive",
    }
    base.update(kw)
    return base


class TestReportShape:
    def test_empty_report_is_clean(self) -> None:
        assert AuditReport().clean

    def test_major_findings_make_it_unclean(self) -> None:
        report = AuditReport.model_validate({"contradictions": [finding()]})
        assert not report.clean
        assert len(report.major) == 1

    def test_minor_findings_do_not_block(self) -> None:
        """Only major findings are worth a regeneration."""
        report = AuditReport.model_validate({"contradictions": [finding("minor")]})
        assert report.clean
        assert len(report.minor) == 1

    def test_instructions_name_the_scene_and_the_fix(self) -> None:
        report = AuditReport.model_validate({"contradictions": [finding()]})
        text = report.as_instructions()[0]
        assert "[0003]" in text
        assert "died in ch_02" in text
        assert "Replace with Noh Kiyan" in text

    def test_instructions_exclude_minor_findings(self) -> None:
        report = AuditReport.model_validate(
            {"contradictions": [finding("minor"), finding("major")]}
        )
        assert len(report.as_instructions()) == 1


class TestAuditCall:
    def test_nothing_to_check_against_costs_nothing(self) -> None:
        """No record and no rules is the only case worth skipping."""
        provider = StubProvider()
        report = audit_chapter(
            chapter("ch_01"), "", provider=provider, model="m", retry=NO_WAIT
        )
        assert report.clean
        assert provider.calls == [], "must not pay to be told there is nothing"

    def test_an_empty_record_still_checks_the_world_rules(self) -> None:
        """The gap this closes: chapter one establishes the world.

        A chapter can break the world's own rules without contradicting
        anything written before it, and skipping the call whenever the record
        was empty meant chapter one — the chapter every later one is written
        against — was the one chapter never checked.
        """
        provider = StubProvider({"contradictions": [], "continuity_warnings": []})
        audit_chapter(
            chapter("ch_01"),
            "",
            provider=provider,
            model="m",
            world_rules=["A relit person dies for good within a night"],
            retry=NO_WAIT,
        )
        assert len(provider.calls) == 1
        assert "A relit person dies for good" in provider.calls[0]["user"]

    def test_the_opening_chapter_is_told_there_is_no_record(self) -> None:
        """An empty section reads as a missing prompt, not as a fresh start."""
        provider = StubProvider({"contradictions": []})
        audit_chapter(
            chapter("ch_01"),
            "",
            provider=provider,
            model="m",
            world_rules=["gates reopen larger"],
            retry=NO_WAIT,
        )
        assert "opening chapter" in provider.calls[0]["user"]

    def test_clean_chapter_returns_no_findings(self) -> None:
        provider = StubProvider({"contradictions": [], "continuity_warnings": []})
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert report.clean

    def test_a_contradiction_is_surfaced(self) -> None:
        provider = StubProvider({"contradictions": [finding()]})
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert not report.clean
        assert report.major[0].scene_id == "0003"

    def test_prompt_carries_the_record_rules_and_scene_ids(self) -> None:
        provider = StubProvider({"contradictions": []})
        audit_chapter(
            chapter(),
            LEDGER,
            provider=provider,
            model="m",
            world_rules=["Mana cannot be stored outside a body"],
            retry=NO_WAIT,
        )
        user = provider.calls[0]["user"]
        assert LEDGER in user
        assert "Mana cannot be stored" in user
        assert "[0001]" in user, "scene ids must be visible to cite a finding"

    def test_warnings_are_carried_without_blocking(self) -> None:
        provider = StubProvider(
            {
                "contradictions": [],
                "continuity_warnings": ["ribs cracked in 0002 stop mattering by 0004"],
            }
        )
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert report.clean
        assert len(report.continuity_warnings) == 1

    def test_costs_are_attributed(self) -> None:
        costs = CostTracker()
        audit_chapter(
            chapter(),
            LEDGER,
            provider=StubProvider({"contradictions": []}),
            model="m",
            costs=costs,
            retry=NO_WAIT,
        )
        assert costs.by_stage["audit"] > 0

    def test_world_rules_outrank_the_record(self) -> None:
        """The record is extracted by another model and can be wrong. Given
        equal standing, a mis-recorded rule got a correct chapter flagged
        and a suggested fix that repeated the error."""
        provider = StubProvider({"contradictions": []})
        audit_chapter(
            chapter(),
            LEDGER,
            provider=provider,
            model="m",
            world_rules=["A rival of equal rank may be claimed"],
            retry=NO_WAIT,
        )
        assert "the world rules win" in provider.calls[0]["user"]
        assert "outrank" in provider.calls[0]["system"]

    def test_a_scene_span_is_accepted_first_time(self) -> None:
        """Findings cite spans. At a hidden cap of ten characters one did not
        fit, the audit bought a repair, and the repair blanked the id."""
        provider = StubProvider(
            {"contradictions": [finding(severity="minor", scene_id="0107-0109, 0112")]}
        )
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert len(provider.calls) == 1
        assert report.minor[0].scene_id == "0107-0109, 0112"

    def test_a_quoted_claim_past_400_characters_is_accepted(self) -> None:
        """The prompt asks the audit to quote the claim; quotes run long."""
        claim = ("Seo Danbi calls the warning across the flooded hall, " * 9).strip()
        assert len(claim) > 400
        provider = StubProvider({"contradictions": [finding(claim=claim)]})
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert len(provider.calls) == 1
        assert report.major[0].claim == claim

    @pytest.mark.parametrize("severity", ["major", "minor"])
    def test_both_severities_round_trip(self, severity: str) -> None:
        provider = StubProvider({"contradictions": [finding(severity)]})
        report = audit_chapter(chapter(), LEDGER, provider=provider, model="m", retry=NO_WAIT)
        assert report.contradictions[0].severity == severity
