"""The gate report in sentences. PRD 12.5: "the screen that justifies the module".

Every failing case here is produced by the real `mnp_story.gates`, turned into
the exact JSON the bundle writer stores (`gate_payload`), and only then handed
to `mnp_web.reports`. So a finding the engine rewords stops matching its
translation *here*, as a failing test, instead of quietly degrading the page
to raw text. The web module itself never imports the story side; its tests may.
"""

from __future__ import annotations

import json

import pytest
from tests.conftest import make_script
from tests.test_gates import _clean_script, _script_with, _varied

from mnp_story.bundle import gate_payload
from mnp_story.gates import (
    GateConfig,
    GateReport,
    gate_banned_phrases,
    gate_cast_discipline,
    gate_cliffhangers,
    gate_duration,
    gate_escalation,
    gate_name_collision,
    gate_pacing_variance,
    gate_repetition,
    gate_sentence_openers,
    gate_thread_closure,
    run_gates,
)
from mnp_web import reports
from mnp_web.reports import (
    CATALOGUE,
    FAILED,
    NOT_CHECKED,
    PASSED,
    fmt_seconds,
    gate_report,
    translate_gate,
)

LADDER = ["F", "E", "D", "C"]
#: Invented for this file; not a name from any published work.
PROTECTED = "Oriel Vashmere"


def entry(result) -> dict:
    """A gate result exactly as `quality_report.json` stores it."""
    [payload] = gate_payload(GateReport([result]))
    return payload


def view(result) -> reports.GateView:
    return translate_gate(entry(result))


def assert_translated(gate: reports.GateView) -> None:
    """Every finding matched a phrasing this module knows."""
    untranslated = [f.raw for f in gate.findings if not f.translated]
    assert not untranslated, f"{gate.name}: no translation for {untranslated}"


# -- coverage ----------------------------------------------------------------------


def test_every_gate_the_engine_emits_is_described() -> None:
    """A new gate in `mnp_story.gates` fails here until it has words."""
    script = make_script()
    report = run_gates(
        script,
        # With a list: the name gate with none is left out of the report and
        # listed under `not_run` (story-bundle-9), so it would not be emitted.
        GateConfig(protected_names=("Zzyzx Quorvane",)),
        tier_ladder=LADDER,
        chapter_tiers={c.chapter_id: "E" for c in script.chapters},
        threads=[{"thread_id": "t", "status": "open"}],
    )
    assert {r.name for r in report.results} == set(CATALOGUE)


# -- each gate, failing and passing ----------------------------------------------------


class TestEscalation:
    def test_every_way_it_fails_is_said_plainly(self) -> None:
        script = make_script(chapters=4)
        result = gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers={"ch_01": "E", "ch_02": "F", "ch_03": "Z"},
            arc_of_chapter={"ch_01": "arc_1", "ch_02": "arc_1"},
            expected_end_tier="D",
            expected_end_arc="arc_2",
        )
        gate = view(result)
        assert gate.status == FAILED and gate.severity == "structural"
        assert_translated(gate)
        text = " ".join(f.text for f in gate.findings)
        assert "falls back from E (held in ch_01) to F" in text
        assert "records the tier “Z”, which is not a rung" in text
        assert "ch_04: no tier was recorded" in text
        assert "Arc arc_1 ends on the tier it began on" in text
        assert "outline planned arc_2 to finish at D" in text
        # For an earlier part the planned end is that part's last arc, so the
        # sentence is about this bundle, never "the story".
        assert "This bundle ends at" in text and "The story ends" not in text
        assert "not shippable" in gate.summary

    def test_a_pass_names_the_climb(self) -> None:
        script = make_script(chapters=4)
        result = gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers={"ch_01": "E", "ch_02": "E", "ch_03": "D", "ch_04": "D"},
            arc_of_chapter={
                "ch_01": "arc_1",
                "ch_02": "arc_1",
                "ch_03": "arc_2",
                "ch_04": "arc_2",
            },
            opening_tier="F",
            expected_end_tier="D",
        )
        gate = view(result)
        assert gate.status == PASSED
        assert gate.summary == (
            "The protagonist never loses ground and climbs in every arc, from E to D, "
            "ending on the tier the outline planned."
        )

    def test_without_the_chapter_plans_no_climb_is_claimed(self) -> None:
        """No `arc_of_chapter` (`.work/*.plan.json` absent): the gate checks
        non-regression and the final tier, and passes. It never measured a
        climb in any arc, so the page must not say it did."""
        script = make_script(chapters=4)
        result = gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers={c.chapter_id: "D" for c in script.chapters},
            expected_end_tier="D",
        )
        assert result.passed and result.stats["per_arc_checked"] is False
        gate = view(result)
        assert gate.status == PASSED
        assert "climbs" not in gate.summary
        assert gate.summary.startswith("The protagonist never loses ground, from D to D")
        assert "was not checked" in gate.note and ".work/*.plan.json" in gate.note

    def test_a_report_that_does_not_say_claims_no_climb(self) -> None:
        """Written before the gate recorded `per_arc_checked`."""
        gate = translate_gate(
            {
                "name": "escalation",
                "severity": "structural",
                "passed": True,
                "stats": {"start": "E", "end": "D", "expected_end": "D"},
                "findings": [],
            }
        )
        assert "climbs" not in gate.summary
        assert "does not record whether the climb in each arc was checked" in gate.note

    def test_an_unmeasured_arc_is_a_caveat_not_a_pass(self) -> None:
        gate = translate_gate(
            {
                "name": "escalation",
                "severity": "structural",
                "passed": True,
                "stats": {
                    "start": "E",
                    "end": "D",
                    "expected_end": "D",
                    "unmeasured_arcs": ["arc_1"],
                    "per_arc_checked": True,
                },
                "findings": [],
            }
        )
        assert "arc_1 could not be measured" in gate.note
        assert "climbs in every arc it could measure" in gate.summary


class TestThreadClosure:
    def test_every_way_it_fails_is_said_plainly(self) -> None:
        script = make_script(chapters=4)
        result = gate_thread_closure(
            script,
            GateConfig(),
            threads=[
                {"thread_id": "the_debt", "status": "open"},
                {"thread_id": "the_key", "status": "closed", "resolved_by_scene_id": ""},
                {"thread_id": "the_door", "status": "closed", "resolved_by_scene_id": "9999"},
                {
                    "thread_id": "the_oath",
                    "status": "closed",
                    "resolved_by_scene_id": "0001",
                    "resolved_in_chapter": "ch_04",
                    "resolved_in_arc": "arc_2",
                    "must_close_by_arc": "arc_1",
                },
            ],
            arc_order=["arc_1", "arc_2"],
        )
        gate = view(result)
        assert gate.status == FAILED
        assert_translated(gate)
        text = [f.text for f in gate.findings]
        assert "“the debt” is still open — the outline promised an answer by now." in text
        assert "“the key” is marked answered, but no scene is named as the answer." in text
        assert any("scene 9999, which is not in the script" in t for t in text)
        assert "“the oath” is answered in arc_2 in ch_04, after its deadline of arc_1." in text

    def test_a_pass_explains_what_is_not_owed(self) -> None:
        gate = translate_gate(
            {
                "name": "thread_closure",
                "severity": "structural",
                "passed": True,
                "stats": {
                    "closed": 4,
                    "total": 10,
                    "deferred_to_a_later_part": 2,
                    "unregistered_left_open": 1,
                },
                "findings": [],
            }
        )
        assert gate.summary.endswith("4 answered, each by a scene that exists.")
        assert "2 more are due in a later part" in gate.note
        assert "1 smaller question the prose raised along the way is still open" in gate.note


class TestNameCollision:
    def test_a_protected_name_is_named(self) -> None:
        script = _script_with(f"{PROTECTED} stepped out of the rain and said nothing.")
        cast = script.characters[0].model_copy(update={"name": PROTECTED})
        script = script.model_copy(update={"characters": [cast, *script.characters[1:]]})
        gate = view(gate_name_collision(script, GateConfig(protected_names=(PROTECTED,))))
        assert gate.status == FAILED
        assert_translated(gate)
        text = " ".join(f.text for f in gate.findings)
        assert "uses the protected name “oriel vashmere”" in text
        assert f"The cast member “{PROTECTED}” has a protected name." in text

    def test_an_empty_list_is_not_checked_rather_than_passed(self) -> None:
        gate = view(gate_name_collision(_clean_script(), GateConfig()))
        assert gate.status == NOT_CHECKED
        assert "no protected names were loaded" in gate.summary

    def test_a_pass_says_how_many_it_checked(self) -> None:
        gate = view(
            gate_name_collision(_clean_script(), GateConfig(protected_names=(PROTECTED,)))
        )
        assert gate.status == PASSED
        assert "(1 entry)" in gate.summary


class TestBannedPhrases:
    def test_a_stock_phrase_is_quoted(self) -> None:
        script = _script_with("Little did he know the gate was already open behind him.")
        gate = view(
            gate_banned_phrases(script, GateConfig(banned_phrases=("little did he know",)))
        )
        assert gate.status == FAILED
        assert_translated(gate)
        assert "uses “little did he know”" in gate.findings[0].text
        assert gate.summary.startswith("1 use of banned stock phrases")

    def test_a_pass(self) -> None:
        gate = view(gate_banned_phrases(_clean_script(), GateConfig(banned_phrases=("x y z",))))
        assert gate.summary == "None of the banned stock phrases appear."


class TestRepetition:
    def test_an_overused_phrase_says_where(self) -> None:
        gate = view(gate_repetition(make_script(), GateConfig()))
        assert gate.status == FAILED
        assert_translated(gate)
        assert "appears 24 times (the limit is 3)" in gate.findings[0].text
        assert "of them are in ch_" in gate.findings[0].text
        assert "machine-written" in gate.summary

    def test_an_overall_ratio_is_said_too(self) -> None:
        # No phrase over its own limit, so the ratio is the only finding (the
        # report keeps 20 per gate, and the ratio comes last).
        cfg = GateConfig(
            min_ngrams_for_ratio=10, max_repetition_ratio=0.0001, max_ngram_repeats=1000
        )
        gate = view(gate_repetition(make_script(), cfg))
        assert_translated(gate)
        assert any(
            "of the text is repeated phrasing, above the" in f.text for f in gate.findings
        )

    def test_a_pass_on_a_short_story_says_the_ratio_was_not_judged(self) -> None:
        result = gate_repetition(_clean_script(), GateConfig())
        assert entry(result)["not_judged"]
        gate = view(result)
        assert gate.status == PASSED
        assert "too short for it to mean anything" in gate.note
        # The engine's own figures, from its line.
        total = entry(result)["stats"]["total_ngrams"]
        assert f"{total:,} 5-word phrases, where it is judged from 5,000" in gate.note
        assert gate.note.startswith("The overall share of repeated phrasing (at most ")

    def test_a_part_says_the_part_was_too_short(self) -> None:
        gate = translate_gate(entry(gate_repetition(_clean_script(), GateConfig())), part=True)
        assert "this part is too short" in gate.note

    def test_a_judged_ratio_has_no_note(self) -> None:
        cfg = GateConfig(min_ngrams_for_ratio=10, max_repetition_ratio=1.0)
        result = gate_repetition(_clean_script(), cfg)
        assert result.passed and entry(result)["not_judged"] == []
        gate = view(result)
        assert gate.note == ""
        assert "Repeated phrasing is" in gate.summary

    def test_a_failure_still_says_the_ratio_was_not_judged(self) -> None:
        script = make_script(
            chapter_overrides={1: {"narrations": ["the same five words here"] * 24}}
        )
        result = gate_repetition(script, GateConfig())
        assert not result.passed and entry(result)["not_judged"]
        gate = view(result)
        assert "was not judged" in gate.note


class TestDuration:
    def _short(self, **cfg):
        script = make_script(chapters=4)
        plan = script.plan.model_copy(
            update={"target_duration_s": script.plan.target_duration_s * 3}
        )
        return script.model_copy(update={"plan": plan}), GateConfig(**cfg)

    def test_too_short_names_the_chapters_off_their_share(self) -> None:
        script, cfg = self._short()
        gate = view(gate_duration(script, cfg))
        assert gate.status == FAILED
        assert_translated(gate)
        assert "too short" in gate.summary and "shorter than asked" in gate.summary
        [chapter] = [f.text for f in gate.findings if f.text.startswith("ch_01 runs about")]
        # `validate` sets no chapter target, so the share is the target split
        # equally over the chapters, not the plan's chapter length.
        assert "share of the target" in chapter and "planned" not in chapter

    def test_a_gap_from_the_chapter_count_says_a_rewrite_cannot_fix_it(self) -> None:
        script, _ = self._short()
        per_chapter = script.chapters[0].word_count
        gate = view(gate_duration(script, GateConfig(chapter_words_target=per_chapter)))
        assert_translated(gate)
        assert "rewriting chapters cannot change it" in gate.findings[0].text

    def test_a_pass_gives_both_figures(self) -> None:
        gate = translate_gate(
            {
                "name": "duration",
                "severity": "soft",
                "passed": True,
                "stats": {"target_s": 3563.7, "actual_s": 3609.2, "delta": 0.0128},
                "findings": [],
            }
        )
        assert gate.summary == (
            "The narration runs about 1h 00m 09s against the 59m 24s of narration planned "
            "(+1.3%), within tolerance."
        )


def _varied_openers(share: float, *, chapters: int = 4, scenes: int = 12):
    """A script of 5-sentence scenes, `share` of whose sentences open with
    "He" and every other with a word of its own."""
    syllables = ["ka", "lo", "mi", "re", "su", "ta", "vo", "ne", "pi", "du"]
    words = [(a + b + c).capitalize() for a in syllables for b in syllables for c in syllables]
    total = chapters * scenes * 5
    he = round(share * total)
    marked = {int(i * total / he) for i in range(he)}
    sentences = [
        "He waited." if k in marked else f"{words[k]} stood by the gate." for k in range(total)
    ]
    scene_texts = [" ".join(sentences[i : i + 5]) for i in range(0, total, 5)]
    return make_script(
        chapters=chapters,
        scenes_per_chapter=scenes,
        chapter_overrides={
            c + 1: {"narrations": scene_texts[c * scenes : (c + 1) * scenes]}
            for c in range(chapters)
        },
    )


class TestSentenceOpeners:
    def test_a_dominant_opener_is_quoted(self) -> None:
        script = make_script(
            chapter_overrides={
                i: {"narrations": ["He ran. He fell. He rose. He ran again. He hid."] * 12}
                for i in range(1, 5)
            },
            scenes_per_chapter=12,
        )
        gate = view(gate_sentence_openers(script, GateConfig()))
        assert gate.status == FAILED
        assert_translated(gate)
        assert gate.findings[0].text.startswith("“he” opens 100.0% of sentences")
        # The engine marks it severe, and above 10% it addresses the dominant
        # opener to the chapters using it most (PRD 6.8 gate 7), so the gate
        # rounds rewrite them. Every such finding is translated, by chapter.
        result = gate_sentence_openers(script, GateConfig())
        assert entry(result)["stats"]["regenerate"]
        targets = result.offending_chapters
        assert targets
        assert gate.chapters == targets
        addressed = [f for f in gate.findings if f.chapter]
        assert addressed and all(
            f.text.startswith(f"In {f.chapter}, “he” opens") for f in addressed
        )
        assert "reported, not repaired" not in gate.summary
        assert "gate rounds rewrite the chapters using that word most" in gate.summary
        assert f"({', '.join(targets)})" in gate.summary
        assert "within the run's regeneration budget" in gate.summary
        assert "none under --gate-failure warn" in gate.summary

    def test_a_mild_skew_names_no_chapter_and_promises_no_rewrite(self) -> None:
        result = gate_sentence_openers(_varied_openers(0.08), GateConfig())
        assert not result.passed
        gate = view(result)
        assert gate.status == FAILED
        assert_translated(gate)
        assert not gate.chapters
        assert "rewrite" not in gate.summary

    def test_a_small_sample_is_not_checked(self) -> None:
        result = gate_sentence_openers(_clean_script(), GateConfig())
        assert entry(result)["not_judged"], "the engine says what it did not judge"
        gate = view(result)
        assert gate.status == NOT_CHECKED
        assert "too few" in gate.summary
        # Its own figures, read from the line, never recomputed.
        sentences = entry(result)["stats"]["sentences"]
        assert gate.summary.startswith(f"Not measured: {sentences} sentences are too few")
        assert "judged from 200" in gate.summary

    def test_not_judged_is_preferred_over_the_stats(self) -> None:
        """The report's own list decides: a stat saying "skipped" beside an
        empty `not_judged` is a judged gate, and a line with no stat is not."""
        judged = translate_gate(
            {
                "name": "sentence_openers",
                "severity": "soft",
                "passed": True,
                "stats": {"sentences": 150, "skipped": "sample too small"},
                "findings": [],
                "not_judged": [],
            }
        )
        assert judged.status == PASSED
        unjudged = translate_gate(
            {
                "name": "sentence_openers",
                "severity": "soft",
                "passed": True,
                "stats": {"sentences": 150},
                "findings": [],
                "not_judged": ["the share was not judged: a reason this module does not know"],
            }
        )
        assert unjudged.status == NOT_CHECKED
        assert unjudged.summary == (
            "The share was not judged: a reason this module does not know."
        )

    def test_a_report_from_before_not_judged_reads_the_stats(self) -> None:
        gate = translate_gate(
            {
                "name": "sentence_openers",
                "severity": "soft",
                "passed": True,
                "stats": {"sentences": 150, "skipped": "sample too small"},
                "findings": [],
            }
        )
        assert gate.status == NOT_CHECKED
        assert "too few" in gate.summary

    def test_a_pass(self) -> None:
        gate = translate_gate(
            {
                "name": "sentence_openers",
                "severity": "soft",
                "passed": True,
                "stats": {"worst_share": 0.0481, "sentences": 769, "regenerate": False},
                "findings": [],
            }
        )
        assert gate.summary == (
            "Sentence openings are varied: the most common first word begins 4.8% of "
            "769 sentences."
        )


class TestPacing:
    def test_uniform_scenes_read_as_metronomic(self) -> None:
        gate = view(gate_pacing_variance(make_script(), GateConfig()))
        assert gate.status == FAILED
        assert_translated(gate)
        assert "too uniform" in gate.summary and "metronomic" in gate.summary
        assert "25-50-word band" in gate.findings[0].text

    def test_a_pass(self) -> None:
        gate = view(gate_pacing_variance(_clean_script(), GateConfig()))
        assert gate.status == PASSED
        assert "vary enough" in gate.summary


class TestCliffhangers:
    def test_the_chapters_without_one_are_named(self) -> None:
        script = make_script(chapter_overrides={2: {"cliffhanger": None}})
        gate = view(gate_cliffhangers(script, GateConfig()))
        assert gate.status == FAILED
        assert_translated(gate)
        assert gate.chapters == ["ch_02"]
        assert "1 chapter ends without a cliffhanger: ch_02." in gate.summary

    def test_a_pass(self) -> None:
        gate = view(gate_cliffhangers(_clean_script(), GateConfig()))
        assert gate.summary == "Every chapter but the last ends on a cliffhanger (3 chapters)."

    def test_not_required_is_not_checked(self) -> None:
        gate = view(gate_cliffhangers(_clean_script(), GateConfig(require_cliffhangers=False)))
        assert gate.status == NOT_CHECKED


class TestCastDiscipline:
    def test_an_oversized_tier_is_named(self) -> None:
        gate = view(gate_cast_discipline(make_script(), GateConfig(max_principal=0)))
        assert gate.status == FAILED
        assert_translated(gate)
        assert gate.findings[0].text == "1 principal characters, above the cap of 0."

    def test_a_pass(self) -> None:
        gate = view(gate_cast_discipline(make_script(), GateConfig()))
        assert gate.summary == "The cast is within its caps: 1 principal, 1 recurring, 0 minor."


# -- what the module does not know -------------------------------------------------------


class TestUnknowns:
    def test_an_unknown_gate_is_shown_truthfully(self) -> None:
        gate = translate_gate(
            {
                "name": "dialogue_balance",
                "severity": "soft",
                "passed": False,
                "stats": {"x": 1},
                "findings": ["[ch_02] too much talk", "overall skew"],
            }
        )
        assert gate.known is False
        assert gate.status == FAILED
        assert gate.title == "Dialogue balance"
        assert "reports that this check failed" in gate.summary
        assert [f.text for f in gate.findings] == ["ch_02: too much talk", "overall skew"]
        assert gate.chapters == ["ch_02"]

    def test_an_unknown_gate_that_passed(self) -> None:
        gate = translate_gate({"name": "new_check", "passed": True})
        assert gate.status == PASSED and gate.severity == "unknown"

    def test_a_report_that_does_not_say_is_not_a_pass(self) -> None:
        assert translate_gate({"name": "repetition"}).status == NOT_CHECKED

    def test_an_unfamiliar_finding_is_kept_verbatim(self) -> None:
        gate = translate_gate(
            {
                "name": "repetition",
                "severity": "soft",
                "passed": False,
                "stats": {},
                "findings": ["[ch_03] a sentence nobody has seen before"],
            }
        )
        [finding] = gate.findings
        assert finding.translated is False
        assert finding.text == "ch_03: a sentence nobody has seen before"

    def test_malformed_entries_do_not_raise(self) -> None:
        gate = translate_gate(
            {"name": "duration", "passed": False, "stats": "x", "findings": 3}
        )
        assert gate.status == FAILED and gate.findings == []


# -- the whole report ----------------------------------------------------------------------

G = "2026-09-25T15:14:00+00:00"
LATER = "2026-09-26T09:30:00+00:00"


def quality(verdict: str = "pass", gates: list | None = None, **extra) -> dict:
    return {
        "verdict": verdict,
        "regenerations": 2,
        "contradictions_found": 0,
        "gates": gates
        if gates is not None
        else [entry(gate_cast_discipline(make_script(), GateConfig()))],
        "warnings": [],
        **extra,
    }


def validation(verdict: str, at: str, *, not_run=(), gates=None) -> dict:
    return {
        "validated_at": at,
        "validator": "mnp-story validate 0.1.0",
        "verdict": verdict,
        "gates": gates or [],
        "gates_not_run": list(not_run),
    }


class TestWhichDetailIsCurrent:
    def test_a_bundle_never_rechecked_reads_the_runs_report(self) -> None:
        report = gate_report(
            verdict="pass", validated_at=G, generated_at=G, quality=quality(), validation=None
        )
        assert report.source == "quality_report.json"
        assert report.current is True
        assert "has not been re-checked" in report.source_note

    def test_a_revalidated_bundle_reads_the_validation_report(self) -> None:
        """`validate` rewrites bundle.json and validation_report.json and leaves
        quality_report.json saying what the run found."""
        failing = entry(
            gate_cliffhangers(
                make_script(chapter_overrides={2: {"cliffhanger": None}}), GateConfig()
            )
        )
        report = gate_report(
            verdict="pass_with_warnings",
            validated_at=LATER,
            generated_at=G,
            quality=quality("pass"),
            validation=validation("pass_with_warnings", LATER, gates=[failing]),
        )
        assert report.source == "validation_report.json"
        assert report.current is True
        assert [g.name for g in report.failed] == ["cliffhangers"]
        assert report.verdict_title == "Pass with warnings"

    def test_detail_older_than_the_stamp_is_labelled_not_presented(self) -> None:
        report = gate_report(
            verdict="fail",
            validated_at=LATER,
            generated_at=G,
            quality=quality("pass"),
            validation=None,
        )
        assert report.current is False
        assert "may not describe the current script" in report.source_note
        assert report.verdict == "fail", "the stamp, not the stale file"

    def test_a_report_that_disagrees_with_the_stamp_is_not_current(self) -> None:
        report = gate_report(
            verdict="fail",
            validated_at=G,
            generated_at=G,
            quality=quality("pass"),
            validation=None,
        )
        assert report.current is False
        assert "bundle.json records 'fail'" in report.source_note

    def test_no_report_file_at_all(self) -> None:
        report = gate_report(
            verdict="pass", validated_at=G, generated_at=G, quality=None, validation=None
        )
        assert report.source is None and report.gates == []
        assert report.has_run_record is False, "no contradictions is unknown, not none"

    def test_gates_that_did_not_run_are_their_own_category(self) -> None:
        reasons = ["continuity.json: absent, escalation skipped"]
        report = gate_report(
            verdict="pass_with_warnings",
            validated_at=LATER,
            generated_at=G,
            quality=quality(),
            validation=validation("pass_with_warnings", LATER, not_run=reasons),
        )
        assert report.not_run == reasons
        unchecked = {g.name for g in report.not_checked}
        assert {"escalation", "thread_closure"} <= unchecked, "absent from the report"
        assert not {"escalation", "thread_closure"} & {g.name for g in report.passed}
        assert "not checked" in report.headline


class TestTheRunsRecord:
    def test_the_budget_in_words(self) -> None:
        budget = reports.budget(
            quality(
                regeneration_budget={
                    "used": 6,
                    "max": 6,
                    "exhausted": True,
                    "skipped": ["gate: ch_03: budget spent"],
                }
            )
        )
        assert budget.sentence == (
            "The run made 6 of the 6 chapter rewrites it was allowed. The budget ran out. "
            "1 repair was not made:"
        )
        assert budget.skipped == ["gate: ch_03: budget spent"]

    def test_a_report_from_before_the_budget_block(self) -> None:
        budget = reports.budget({"regenerations": 6})
        assert "made 6 chapter rewrites" in budget.sentence
        assert "predates" in budget.sentence

    def test_unresolved_contradictions_with_their_detail(self) -> None:
        split = reports.contradictions(
            quality(unresolved_contradictions=[contradiction("ch_02", "A dead guard speaks")])
        )
        assert split.here[0].claim == "A dead guard speaks" and split.here[0].chapter == "ch_02"
        assert split.here[0].suggested_fix == "Give the line to the captain"
        assert split.lines == [] and split.elsewhere == []

    def test_an_older_report_counts_them_in_its_warnings(self) -> None:
        split = reports.contradictions(
            {
                "warnings": [
                    "ch_05: 2 unresolved contradiction(s) after the regeneration budget"
                ],
                "contradictions_found": 1,
            }
        )
        assert split.here == []
        assert split.lines == [
            "ch_05 was accepted with 2 unresolved contradictions after its rewrites ran out."
        ]

    def test_each_part_owns_only_its_own_chapters_contradictions(self) -> None:
        """The report is story-wide, so every part carries every part's. Part
        one must not list part two's claim as one it shipped with."""
        record = quality(
            unresolved_contradictions=[
                contradiction("ch_02", "part one's claim"),
                contradiction("ch_08", "part two's claim"),
            ]
        )
        report = gate_report(
            verdict="pass",
            validated_at=G,
            generated_at=G,
            quality=record,
            validation=None,
            chapters=["ch_01", "ch_02"],
        )
        assert [c.claim for c in report.contradictions] == ["part one's claim"]
        assert [c.claim for c in report.contradictions_elsewhere] == ["part two's claim"]

    def test_the_older_warning_lines_are_split_the_same_way(self) -> None:
        split = reports.contradictions(
            {
                "warnings": [
                    "ch_02: 1 unresolved contradiction(s) after the regeneration budget",
                    "ch_08: 2 unresolved contradiction(s) after the regeneration budget",
                ]
            },
            chapters=["ch_06", "ch_07", "ch_08"],
        )
        assert [line[:5] for line in split.lines] == ["ch_08"]
        assert [line[:5] for line in split.lines_elsewhere] == ["ch_02"]

    def test_a_count_alone_is_not_pinned_on_this_part(self) -> None:
        split = reports.contradictions({"contradictions_found": 2}, chapters=["ch_01"])
        assert "does not say which chapters" in split.lines[0]


def contradiction(chapter: str, claim: str) -> dict:
    return {
        "chapter_id": chapter,
        "severity": "major",
        "scene_id": "0044",
        "claim": claim,
        "conflicts_with": "He died in ch_01",
        "suggested_fix": "Give the line to the captain",
    }


class TestWhatWasAudited:
    """`--no-audit` leaves no contradictions for the same reason a clean story
    does, so the report records which chapters the audit read."""

    def test_a_report_that_predates_the_record_says_nothing(self) -> None:
        assert reports.audit_coverage(quality(), ["ch_01"]) == (None, [])

    def test_no_audit_is_not_audited(self) -> None:
        report = gate_report(
            verdict="pass",
            validated_at=G,
            generated_at=G,
            quality=quality(audited_chapters=[]),
            validation=None,
            chapters=["ch_01", "ch_02"],
        )
        assert report.audited == [] and report.not_audited == ["ch_01", "ch_02"]

    def test_coverage_is_this_parts(self) -> None:
        audited, missing = reports.audit_coverage(
            quality(audited_chapters=["ch_01", "ch_03"]), ["ch_01", "ch_02"]
        )
        assert (audited, missing) == (["ch_01"], ["ch_02"])

    def test_the_run_records_what_it_audited(self, tmp_path) -> None:
        from tests.conftest import write_story_bundle

        path = write_story_bundle(tmp_path / "solo")
        record = json.loads((path / "quality_report.json").read_text(encoding="utf-8"))
        assert record["audited_chapters"] == ["ch_01", "ch_02"]


class TestTheVerdictSentence:
    def test_a_structural_gate_that_did_not_run_is_not_verified(self) -> None:
        """`validate` stamps `pass_with_warnings` when a structural gate could
        not run: then nothing structural was checked, so nothing structural
        can be said to be right."""
        report = gate_report(
            verdict="pass_with_warnings",
            validated_at=LATER,
            generated_at=G,
            quality=quality(),
            validation=validation(
                "pass_with_warnings",
                LATER,
                not_run=["story_bible.json: no tier ladder, escalation skipped"],
            ),
        )
        assert "could not run, so the story's structure is not verified" in (
            report.verdict_sentence
        )
        assert "Nothing structural is wrong" not in report.verdict_sentence

    def test_otherwise_no_structural_check_failed(self) -> None:
        sentence = reports.verdict_sentence("pass_with_warnings")
        assert sentence.startswith("No structural check failed")
        assert "Nothing structural is wrong" not in sentence

    def test_a_fail_names_both_strict_policies(self) -> None:
        sentence = reports.verdict_sentence("fail")
        assert "--strict" in sentence and "--gate-failure fail" in sentence


class TestThePolicy:
    def _soft_fail(self) -> dict:
        return entry(
            gate_cliffhangers(
                make_script(chapter_overrides={2: {"cliffhanger": None}}), GateConfig()
            )
        )

    def test_a_policy_only_difference_is_still_current(self) -> None:
        """A report from before the story side wrote the run's policy says
        what the default would stamp; `--gate-failure fail` stamped `fail`."""
        report = gate_report(
            verdict="fail",
            validated_at=G,
            generated_at=G,
            quality=quality("pass_with_warnings", gates=[self._soft_fail()]),
            validation=None,
        )
        assert report.current is True
        assert "--gate-failure fail" in report.source_note

    def test_the_run_writes_its_report_under_its_policy(self, tmp_path) -> None:
        from tests.test_gate_policy import TestTheRunner
        from tests.test_runner import make_plan

        from mnp_story.bundle import write_bundle

        _, result = TestTheRunner()._run("fail")
        write_bundle(
            tmp_path / "b", result, make_plan(2), premise="p", generator="g", models={}
        )
        record = json.loads((tmp_path / "b" / "quality_report.json").read_text("utf-8"))
        manifest = json.loads((tmp_path / "b" / "bundle.json").read_text("utf-8"))
        assert record["verdict"] == manifest["gates"]["quality"] == "fail"


class TestBadFiguresDoNotBreakThePage:
    @pytest.mark.parametrize(
        ("name", "passed", "stats"),
        [
            ("thread_closure", True, {"closed": "many"}),
            ("sentence_openers", True, {"sentences": "lots"}),
            ("banned_phrases", False, {"hits": "several"}),
            ("escalation", True, {"unmeasured_arcs": 5, "per_arc_checked": True}),
        ],
    )
    def test_a_stat_of_the_wrong_type(self, name, passed, stats) -> None:
        gate = translate_gate({"name": name, "passed": passed, "stats": stats, "findings": []})
        assert gate.status == (PASSED if passed else FAILED)
        assert "not in a form this version of mnp-web can read" in gate.summary

    def test_report_fields_of_the_wrong_type(self) -> None:
        report = gate_report(
            verdict="pass",
            validated_at=G,
            generated_at=G,
            quality={
                "verdict": "pass",
                "gates": "x",
                "gates_not_run": 3,
                "warnings": 7,
                "unresolved_contradictions": 1,
                "regeneration_budget": {"used": 1, "max": 2, "skipped": 4},
            },
            validation=None,
        )
        assert report.not_run == [] and report.contradictions == []
        assert report.budget.skipped == []
        assert reports.continuity({"warnings": 7}).count == 0


class TestContinuity:
    def test_notes_are_grouped_and_this_parts_come_first(self) -> None:
        notes = reports.continuity(
            {
                "warnings": [
                    "ch_07: the fog arrives early",
                    "ch_02: [0051] the knuckles ache without cause",
                    "ch_02 ledger: dropped fact 'x'",
                    "ch_02: dropped unknown names ['Someone']",
                    "a note about the whole story",
                ]
            },
            chapters=["ch_01", "ch_02"],
        )
        [(chapter, here)] = notes.here
        assert chapter == "ch_02"
        assert [n.kind for n in here] == ["continuity", "record", "names"]
        assert notes.elsewhere[0][0] == "ch_07"
        assert notes.elsewhere_count == 1
        assert notes.general[0].text == "a note about the whole story"

    def test_a_discarded_rewrite_is_a_rewrite_not_a_contradiction(self) -> None:
        """Its contradictions were the rejected draft's; the shipped prose is
        the previous draft, which does not contain them."""
        from mnp_story.audit import AuditReport, Contradiction
        from mnp_story.runner import _rejection

        major = Contradiction(severity="major", scene_id="0002", claim="x", conflicts_with="y")
        # Only the audit is consulted before this reason is returned.
        reason = _rejection(
            "ch_04",
            audit_before=None,
            audit_after=AuditReport(contradictions=[major, major]),
            problems_before={},
            problems_after={},
            report_before=None,
            report_after=None,
            story_before=None,
            story_after=None,
        )
        assert "unresolved contradiction" in reason
        notes = reports.continuity(
            {
                "warnings": [
                    # As `StoryRunner._rewrite_for_gates` words it.
                    f"ch_04: gate rewrite discarded, {reason}; the previous draft stands",
                    "ch_04: 1 unresolved contradiction(s) after the regeneration budget",
                ]
            }
        )
        [(_, found)] = notes.here
        assert [n.kind for n in found] == ["rewrite", "contradiction"]


class TestNamesChecked:
    def test_how_many_names_the_run_checked(self) -> None:
        def record(checked):
            return {"gates": [{"name": "name_collision", "stats": {"checked": checked}}]}

        assert reports.names_checked(record(0)) == 0
        assert reports.names_checked(record(12)) == 12
        assert reports.names_checked(record("x")) is None
        assert reports.names_checked(None) is None


class TestVerdicts:
    @pytest.mark.parametrize(
        ("verdict", "words"),
        [
            ("pass", "ready to read"),
            ("pass_with_warnings", "confirm first"),
            ("fail", "refuse this bundle"),
        ],
    )
    def test_each_verdict_is_a_sentence(self, verdict, words) -> None:
        assert words in reports.verdict_sentence(verdict)

    def test_an_unknown_verdict_is_admitted(self) -> None:
        assert "does not know" in reports.verdict_sentence("sideways")

    def test_no_verdict(self) -> None:
        assert reports.verdict_title(None) == "No verdict"


@pytest.mark.parametrize(
    ("seconds", "text"), [(3609.2, "1h 00m 09s"), (754, "12m 34s"), (9, "9s"), ("x", "x")]
)
def test_durations_read_as_durations(seconds, text) -> None:
    assert fmt_seconds(seconds) == text


def test_varied_prose_helper_is_what_it_says() -> None:
    """The pass cases above lean on test_gates' clean fixture staying clean."""
    assert len(set(_varied(6))) == 6
