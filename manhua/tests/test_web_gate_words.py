"""The gate report says what the gates now check, in words. PRD 12.5.

The engine changed what three gates look at and how a missing list is
reported (story-bundle-9, -11, -15, -17; web-screens-docs-1, -4): the name
gate reads titles, cliffhangers and image prompts and, with no list, is left
out of the report as not run; the escalation gate cross-checks the chapter
plans; the cliffhanger gate judges a non-final part's last chapter. As in
`tests/test_web_reports.py`, every finding here comes from the real
`mnp_story.gates`, stored as the bundle writer stores it, so a reworded
finding fails here rather than degrading the page to raw text.

Invented names only (acceptance criterion 21).
"""

from __future__ import annotations

from tests.conftest import make_script
from tests.test_gates import _clean_script
from tests.test_web_reports import LADDER, assert_translated, entry, view

from mnp_story.bundle import gate_payload
from mnp_story.gates import (
    NAME_GATE_NOT_RUN,
    GateConfig,
    gate_cliffhangers,
    gate_escalation,
    gate_name_collision,
    run_gates,
)
from mnp_web import reports
from mnp_web.reports import FAILED, NOT_CHECKED, PASSED, gate_report

NAME = "Oriel Vashmere"


def _script(**where):
    script = make_script()
    payload = script.model_dump(mode="json")
    if "title" in where:
        payload["title"] = where["title"]
    chapter = payload["chapters"][1]
    if "chapter_title" in where:
        chapter["title"] = where["chapter_title"]
    if "cliffhanger" in where:
        chapter["cliffhanger"] = where["cliffhanger"]
    if "image_prompt" in where:
        chapter["scenes"][2]["image_prompt"] = where["image_prompt"]
    return type(script).model_validate(payload)


class TestEveryPlaceANameIsFound:
    def test_titles_cliffhangers_and_image_prompts_are_translated(self) -> None:
        script = _script(
            title=f"The {NAME} Ledger",
            chapter_title=f"{NAME} at the Gate",
            cliffhanger=f"{NAME} opens the door",
            image_prompt=f"{NAME} under rain, low angle",
        )
        gate = view(gate_name_collision(script, GateConfig(protected_names=(NAME,))))
        assert gate.status == FAILED
        assert_translated(gate)
        text = " ".join(f.text for f in gate.findings)
        # The engine names the match as it compares it: case-folded.
        name = NAME.lower()
        assert f"The story's title uses the protected name “{name}”." in text
        assert f"The title of ch_02 uses the protected name “{name}”" in text
        assert f"The cliffhanger of ch_02 uses the protected name “{name}”." in text
        assert f"image prompt uses the protected name “{name}”." in text
        # A title or a cliffhanger is the plan's: no rewrite fixes it.
        assert "no rewrite fixes it" in gate.summary
        assert "title" in gate.measures and "image prompts" in gate.measures

    def test_a_name_only_in_the_prose_says_nothing_of_the_plan(self) -> None:
        script = _script(image_prompt=f"{NAME} under rain")
        gate = view(gate_name_collision(script, GateConfig(protected_names=(NAME,))))
        assert gate.status == FAILED and "no rewrite fixes it" not in gate.summary


class TestANameGateThatDidNotRun:
    def report(self):
        script = make_script()
        result = run_gates(script, GateConfig())
        assert NAME_GATE_NOT_RUN in result.not_run
        quality = {
            "verdict": "pass_with_warnings",
            "gates": gate_payload(result),
            "gates_not_run": list(result.not_run),
        }
        return quality, gate_report(
            verdict="pass_with_warnings",
            validated_at="2026-09-25T10:00:00+00:00",
            generated_at="2026-09-25T10:00:00+00:00",
            quality=quality,
            validation=None,
        )

    def test_is_not_checked_with_the_report_s_own_reason(self) -> None:
        _, report = self.report()
        [names] = [g for g in report.gates if g.name == "name_collision"]
        assert names.status == NOT_CHECKED
        assert names.summary.startswith("Not checked: no protected-names list was loaded")
        # Said on the gate, and not again in the list of reasons.
        assert not any(r.startswith("name_collision:") for r in report.not_run)

    def test_the_names_checked_are_none(self) -> None:
        quality, _ = self.report()
        assert reports.names_checked(quality) == 0

    def test_recorded_settings_say_how_many(self) -> None:
        assert reports.names_checked({"gate_settings": {"protected_names": 7}}) == 7
        assert reports.names_checked({"gate_settings": {"protected_names": 0}}) == 0


class TestTheVerdictWhenSomethingWasNotChecked:
    def test_nothing_failed_is_still_not_a_pass(self) -> None:
        """validate degrades a bare pass when anything is not checked
        (story-bundle-14): the sentence says why, not "some soft checks
        did not pass"."""
        report = gate_report(
            verdict="pass_with_warnings",
            validated_at="2026-09-25T10:00:00+00:00",
            generated_at="2026-09-25T10:00:00+00:00",
            quality={
                "verdict": "pass_with_warnings",
                "gates": [
                    {"name": g, "severity": "soft", "passed": True, "stats": {}}
                    for g in reports.CATALOGUE
                    if g != "name_collision"
                ],
                "gates_not_run": [NAME_GATE_NOT_RUN],
            },
            validation=None,
        )
        assert not report.failed
        sentence = report.verdict_sentence
        assert sentence.startswith("Every check that ran passed, but ")
        assert "could not run, so this is not a pass" in sentence


class TestThePlanCrossCheck:
    def _gate(self, recorded: str, planned: str, **kw):
        script = make_script(chapters=4)
        ids = [c.chapter_id for c in script.chapters]
        previous, crossings = "F", {}
        for cid, tier in zip(ids, planned, strict=True):
            crossings[cid] = (previous, tier)
            previous = tier
        return gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers=dict(zip(ids, recorded, strict=True)),
            planned_crossings=crossings,
            **kw,
        )

    def test_a_missed_crossing_is_said_plainly(self) -> None:
        gate = view(self._gate("EEDD", "EDDD", expected_end_tier="D"))
        assert gate.status == FAILED
        assert_translated(gate)
        [finding] = gate.findings
        # And that it fails the story under every policy (regressions-3).
        assert finding.text == (
            "ch_02: its plan climbs from E to D, but the prose never rises — the record "
            "still reads E. The chapter must be rewritten to make the climb it was planned to. "
            "This fails the story whatever the gate policy: the run's one rewrite for it was "
            "skipped under --gate-failure warn or fail, or with the regeneration budget "
            "spent, or did not land, and the gate rounds never rewrite for a structural gate."
        )

    def test_a_pass_says_the_plans_agree(self) -> None:
        gate = view(self._gate("EDDC", "EDDC"))
        assert gate.status == PASSED
        assert "rises wherever the chapter plans climb a rung (3 crossings)" in gate.summary

    def test_without_the_plans_it_says_so(self) -> None:
        script = make_script(chapters=4)
        result = gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers={"ch_01": "E", "ch_02": "E", "ch_03": "D", "ch_04": "D"},
        )
        gate = view(result)
        assert gate.status == PASSED
        assert "was not checked: that needs the chapter plans" in gate.note


class TestAPartsLastChapter:
    def test_a_part_the_story_continues_past_judges_its_last_chapter(self) -> None:
        gate = view(gate_cliffhangers(_clean_script(), GateConfig(), story_continues=True))
        assert gate.status == PASSED
        assert gate.summary.startswith("Every chapter ends on a cliffhanger, the last included")

    def test_the_story_s_last_is_exempt(self) -> None:
        gate = view(gate_cliffhangers(_clean_script(), GateConfig()))
        assert gate.summary.startswith("Every chapter but the last")
        assert gate.note == ""

    def test_a_report_from_before_says_what_it_cannot(self) -> None:
        stored = entry(gate_cliffhangers(_clean_script(), GateConfig()))
        stored["stats"].pop("last_exempt")
        gate = reports.translate_gate(stored)
        assert "its last chapter was not judged even if it is a part's" in gate.note


class TestWhatTheVerdictWasReachedUnder:
    def test_the_recorded_settings_are_a_line(self) -> None:
        report = gate_report(
            verdict="pass",
            validated_at="2026-09-25T10:00:00+00:00",
            generated_at="2026-09-25T10:00:00+00:00",
            quality={
                "verdict": "pass",
                "gates": [],
                "gate_settings": {
                    "policy": "regenerate",
                    "max_principal": 3,
                    "duration_tolerance": 0.07,
                    "banned_phrases_file": None,
                    "banned_phrases": 41,
                    "protected_names": 0,
                },
            },
            validation=None,
        )
        assert report.settings_line == (
            "policy regenerate; running time within 7%; at most 3 principal characters; "
            "41 banned phrases (the packaged list); no protected names, so the name check "
            "did not run"
        )


def test_an_originality_audit_that_did_not_run_is_not_a_finding() -> None:
    title, sentence = reports.overlap("not_checked")
    assert title == "Not audited" and "did not run" in sentence
