"""Schema generation.

Written after a real failure: `_tidy` stripped every key named `title` to drop
Pydantic's auto-generated annotation, which also deleted the bible's `title`
*field* from `properties` while leaving it in `required`. With
`additionalProperties: false` that schema is unsatisfiable, and the provider's
response to an unsatisfiable schema is not an error — it silently retries five
times and times out three minutes later.

So the headline test here is `test_no_dangling_required_anywhere`, and every
model that goes to a provider is covered by it.
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel, Field

from mnp_story.audit import AuditReport
from mnp_story.compaction import CompactedRecord
from mnp_story.ledger import STATE_LISTS
from mnp_story.models import (
    LEDGER_FACTS_ASKED,
    MAX_CAST,
    MAX_TIER_LABEL,
    Arc,
    BibleCharacter,
    ChapterOutline,
    ChapterPlan,
    DraftChapter,
    LedgerUpdate,
    OriginalityVerdict,
    Outline,
    PowerSystem,
    StoryBible,
    ThreadRegistryEntry,
    ThreadState,
    World,
)
from mnp_story.reconcile import ReconciliationReport
from mnp_story.schemas import (
    find_dangling_required,
    json_schema_for,
    schema_token_estimate,
)

#: Every model whose schema is sent to a provider.
PROMPTED_MODELS = [
    StoryBible,
    Outline,
    OriginalityVerdict,
    LedgerUpdate,
    ChapterOutline,
    DraftChapter,
    AuditReport,
    CompactedRecord,
    ReconciliationReport,
]
ALL_MODELS = [*PROMPTED_MODELS, World, PowerSystem, BibleCharacter, Arc, ThreadState]


class TestSatisfiability:
    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    @pytest.mark.parametrize("relax", [True, False], ids=["relaxed", "strict"])
    def test_no_dangling_required_anywhere(self, model, relax: bool) -> None:
        """The bug that cost three minutes and five provider retries."""
        assert find_dangling_required(json_schema_for(model, relax=relax)) == []

    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    def test_every_required_field_survives(self, model) -> None:
        schema = json_schema_for(model)
        for name in schema.get("required", []):
            assert name in schema["properties"], f"{model.__name__}.{name} was dropped"

    def test_field_named_like_a_keyword_survives(self) -> None:
        """A model may legitimately have fields called `title` or `pattern`."""

        class Awkward(BaseModel):
            title: str
            pattern: str
            minimum: int
            description: str = Field(description="a real field, not an annotation")

        schema = json_schema_for(Awkward)
        assert set(schema["properties"]) == {
            "title",
            "pattern",
            "minimum",
            "description",
        }
        assert find_dangling_required(schema) == []

    def test_bible_title_is_present(self) -> None:
        """Regression: this exact field was the one deleted."""
        schema = json_schema_for(StoryBible)
        assert "title" in schema["properties"]
        assert schema["properties"]["title"]["type"] == "string"
        assert "title" in schema["required"]


class TestInlining:
    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    def test_no_refs_remain(self, model) -> None:
        blob = json.dumps(json_schema_for(model))
        assert "$ref" not in blob
        assert "$defs" not in blob

    def test_nested_models_are_expanded(self) -> None:
        world = json_schema_for(StoryBible)["properties"]["world"]
        assert world["type"] == "object"
        assert "visual_identity" in world["properties"]

    def test_arrays_of_models_are_expanded(self) -> None:
        items = json_schema_for(StoryBible)["properties"]["characters"]["items"]
        assert "appearance" in items["properties"]


class TestRelaxation:
    def _keys(self, node, acc=None):
        acc = acc if acc is not None else set()
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "properties" and isinstance(v, dict):
                    for sub in v.values():
                        self._keys(sub, acc)
                    continue
                acc.add(k)
                self._keys(v, acc)
        elif isinstance(node, list):
            for v in node:
                self._keys(v, acc)
        return acc

    def test_relaxed_drops_value_constraints(self) -> None:
        keys = self._keys(json_schema_for(StoryBible, relax=True))
        assert not keys & {"minLength", "maxLength", "pattern", "minItems", "maxItems"}

    def test_strict_keeps_them(self) -> None:
        keys = self._keys(json_schema_for(StoryBible, relax=False))
        assert "maxLength" in keys

    def test_enums_survive_relaxation(self) -> None:
        items = json_schema_for(StoryBible)["properties"]["characters"]["items"]
        assert set(items["properties"]["role"]["enum"]) >= {"protagonist", "ally"}

    def test_field_descriptions_survive(self) -> None:
        """Guidance written for the model is kept; docstrings are not."""
        props = json_schema_for(StoryBible)["properties"]
        assert props["hook"]["description"]
        assert "cold open" in props["hook"]["description"]

    def test_model_docstrings_are_not_shipped(self) -> None:
        schema = json_schema_for(StoryBible)
        assert "description" not in schema
        assert "description" not in schema["properties"]["world"]


class TestStrictness:
    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    def test_objects_forbid_extra_properties(self, model) -> None:
        def check(node) -> None:
            if isinstance(node, dict):
                if node.get("type") == "object":
                    assert node.get("additionalProperties") is False
                for k, v in node.items():
                    if k == "properties" and isinstance(v, dict):
                        for sub in v.values():
                            check(sub)
                    else:
                        check(v)
            elif isinstance(node, list):
                for v in node:
                    check(v)

        check(json_schema_for(model))


class TestSize:
    """Prompt size is a real cost at ~55 calls per story."""

    def test_bible_schema_stays_small(self) -> None:
        schema = json_schema_for(StoryBible)
        assert len(schema["properties"]) <= 10
        assert schema_token_estimate(schema) < 800

    def test_outline_schema_stays_small(self) -> None:
        assert schema_token_estimate(json_schema_for(Outline)) < 700


class TestDerivedFieldsAreHidden:
    """A field the pipeline fills must not appear in the prompted schema.

    `ThreadState` carried three of them. It went unnoticed while the ledger
    prompt showed no threads — with nothing to echo, the model left them
    blank. Seeding the outline's registry gave it threads to copy, it filled
    `last_touched` with a phrase, and a 20-character bound killed the call
    after both repair attempts.
    """

    def _thread_schema(self) -> dict:
        return json_schema_for(LedgerUpdate)["properties"]["threads"]["items"]

    def test_the_model_is_asked_only_for_what_it_can_know(self) -> None:
        assert sorted(self._thread_schema()["properties"]) == [
            "label",
            "question",
            "resolved_by_scene_id",
            "status",
        ]

    def test_derived_fields_still_exist_on_the_model(self) -> None:
        """Hidden from the prompt, not removed — the ledger writes them."""
        for name in ("thread_id", "last_touched", "resolved_in_chapter"):
            assert name in ThreadState.model_fields

    def test_the_marker_itself_does_not_leak(self) -> None:
        assert "derived" not in json.dumps(json_schema_for(LedgerUpdate))

    def test_hiding_a_field_never_leaves_it_required(self) -> None:
        """The unsatisfiable-schema failure, in its newest possible form."""
        assert find_dangling_required(json_schema_for(LedgerUpdate)) == []


class TestAskedFieldsAreRequired:
    """A default is for parsing; it must not tell the model a field is optional.

    `Outline.thread_registry` defaulted to an empty list, so the prompted
    schema listed only `arcs` as required and carried `"default": []`. At
    `xhigh` effort the model filled it anyway; at `medium` it followed the
    schema, returned no threads twice — through a repair prompt naming the
    omission — and the run died at the outline. `ChapterPlan.cliffhanger` had
    the same shape and caused the blank-cliffhanger failures.
    """

    @pytest.mark.parametrize(
        ("model", "field"),
        [
            (Outline, "thread_registry"),
            (ChapterPlan, "cliffhanger"),
            (ChapterPlan, "characters_present"),
            (LedgerUpdate, "appearance_changes"),
        ],
        ids=[
            "outline.thread_registry",
            "chapter_plan.cliffhanger",
            "chapter_plan.characters_present",
            "ledger_update.appearance_changes",
        ],
    )
    def test_the_prompt_requires_it_and_offers_no_default(self, model, field) -> None:
        schema = json_schema_for(model)
        assert field in schema["required"]
        assert "default" not in schema["properties"][field]

    def test_it_reaches_the_schema_the_chapter_pass_sends(self) -> None:
        plan = json_schema_for(ChapterOutline)["properties"]["chapters"]["items"]
        assert "cliffhanger" in plan["required"]

    def test_parsing_still_accepts_an_omission(self) -> None:
        """Hand-edited and older bundles must keep loading."""
        arc = {
            "title": "t",
            "goal": "g",
            "antagonist": "a",
            "escalation": "e",
            "climax": "c",
            "payoff": "p",
            "tier_start": "E",
            "tier_end": "D",
            "stakes_start": 1,
            "stakes_end": 2,
            "chapter_count": 1,
        }
        outline = Outline.model_validate({"arcs": [arc, dict(arc)]})
        assert outline.thread_registry == []

    def test_the_marker_itself_does_not_leak(self) -> None:
        for model in (Outline, ChapterOutline):
            assert '"asked"' not in json.dumps(json_schema_for(model))

    @pytest.mark.parametrize("model", [Outline, ChapterOutline], ids=lambda m: m.__name__)
    def test_requiring_it_never_dangles(self, model) -> None:
        assert find_dangling_required(json_schema_for(model)) == []


def _described(schema: dict, path: str = "$") -> list[tuple[str, str, int | None]]:
    """(path, description, bound) for every described property, nested too."""
    found: list[tuple[str, str, int | None]] = []
    for name, sub in (schema.get("properties") or {}).items():
        here = f"{path}.{name}"
        if sub.get("description"):
            found.append((here, sub["description"], sub.get("maxItems", sub.get("maxLength"))))
        found += _described(sub, here)
        if isinstance(sub.get("items"), dict):
            found += _described(sub["items"], f"{here}[]")
    return found


class TestHiddenBoundsAreStatedOrGenerous:
    """A bound stripped from the prompt must be stated where the model reads.

    `LedgerUpdate.established_facts` capped at 10 with no description. A
    49-scene chapter naturally yields 13, so the first attempt failed schema
    validation on most chapters of two live runs and bought a repair each
    time — for a limit no prompt ever mentioned.
    """

    def test_the_fact_count_reaches_the_model(self) -> None:
        desc = json_schema_for(LedgerUpdate)["properties"]["established_facts"].get(
            "description", ""
        )
        stated = re.search(r"at most (\d+)", desc, re.IGNORECASE)
        assert stated, "the model is never told how many facts to give"
        bound = json_schema_for(LedgerUpdate, relax=False)["properties"]["established_facts"][
            "maxItems"
        ]
        assert int(stated.group(1)) == LEDGER_FACTS_ASKED
        assert int(stated.group(1)) * 2 <= bound, "guidance sits well inside the bound"

    @pytest.mark.parametrize("model", PROMPTED_MODELS, ids=lambda m: m.__name__)
    def test_stated_guidance_never_exceeds_its_bound(self, model) -> None:
        """As COPIED_FIELDS guards contract bounds: a model told "at most 12"
        against a cap of 10 fails by following instructions."""
        for path, desc, bound in _described(json_schema_for(model, relax=False)):
            for number in re.findall(r"(?:at most|up to)\s+(\d+)", desc, re.IGNORECASE):
                assert bound is not None and int(number) <= bound, (
                    f"{path} asks for up to {number} against a bound of {bound}"
                )


# ---------------------------------------------------------------------------
# Every hidden bound, systematically
# ---------------------------------------------------------------------------

#: How far inside a bound the model cannot see its guidance must sit — what
#: it is told, or failing that the most it has been seen to write. At 0.6,
#: the three bounds live runs actually hit (injuries at 6, tone_guardrails at
#: 5, a 346-character cliffhanger against 400) all fail this test.
HEADROOM = 0.6
#: Characters per word, for a length asked in words. Measured: 5.4 in
#: narration, 5.9 in image prompts.
WORD_CHARS = 6


def _max(model: type[BaseModel], field: str) -> int:
    """A field's upper bound: `max_length` for strings and lists, `le` for ints."""
    for meta in model.model_fields[field].metadata:
        for attr in ("max_length", "le"):
            if getattr(meta, attr, None) is not None:
                return getattr(meta, attr)
    raise AssertionError(f"{model.__name__}.{field} has no upper bound")


#: The largest value a measured run produced for a bound nothing states: the
#: two-part lamplighter story (10 chapters, 480 scenes, Opus 5.5 at high).
#: One run is a small sample, which is why the margin is 0.6 and not 0.9.
OBSERVED = {
    "StoryBible.logline": 327,
    "StoryBible.hook": 271,
    "StoryBible.central_conflict": 356,
    "StoryBible.narration_voice": 296,
    "StoryBible.world.setting": 289,
    "StoryBible.world.rules": 4,
    "StoryBible.world.visual_identity": 254,
    "StoryBible.power_system.name": 9,
    "StoryBible.power_system.tiers": 7,
    "StoryBible.power_system.cost_of_power": 337,
    "StoryBible.characters": 4,
    "StoryBible.characters[].name": 27,
    "StoryBible.characters[].appearance": 308,
    "StoryBible.characters[].identity_cue": 81,
    "StoryBible.characters[].want": 90,
    "StoryBible.characters[].flaw": 131,
    "Outline.arcs": 5,
    "Outline.arcs[].title": 25,
    "Outline.arcs[].goal": 151,
    "Outline.arcs[].antagonist": 108,
    "Outline.arcs[].escalation": 254,
    "Outline.arcs[].climax": 145,
    "Outline.arcs[].payoff": 201,
    "Outline.thread_registry[].label": 25,
    "Outline.thread_registry[].question": 106,
    "OriginalityVerdict.verdict": 163,
    "OriginalityVerdict.closest_known_work": 31,
    "OriginalityVerdict.specific_overlaps": 4,
    "LedgerUpdate.character_states[].location": 95,
    # Extraction reports every open thread it is shown; this record held 21.
    "LedgerUpdate.threads": 21,
    # "scene 0068a": the longest form `normalise_scene_id` reads back.
    "LedgerUpdate.threads[].resolved_by_scene_id": 11,
    # Not measured: the same citation, read back the same way.
    "LedgerUpdate.appearance_changes[].scene_id": 11,
    "LedgerUpdate.elapsed": 101,
    "ChapterOutline.chapters[].title": 34,
    "ChapterOutline.chapters[].summary": 516,
    "DraftChapter.scenes": 50,
    "AuditReport.contradictions": 1,
    "AuditReport.contradictions[].scene_id": 9,
    "AuditReport.contradictions[].claim": 152,
    "AuditReport.contradictions[].conflicts_with": 194,
    "AuditReport.contradictions[].suggested_fix": 110,
    "AuditReport.continuity_warnings": 5,
    # Not measured: a scene citation, read back the way the audit's and a
    # closure's are ("scene 0068a", `normalise_scene_id`).
    "ReconciliationReport.contradictions[].scene_id": 11,
    # Not measured: a chapter id as the prompt's headings print it, `ch_NN`.
    "ReconciliationReport.contradictions[].chapter_id": 5,
}

#: Fields that repeat a value bounded where it is created, with that bound.
#: Copying can never overrun them, so no margin is needed — only that the
#: echo is at least as roomy as its source.
ECHOES = {
    "Outline.arcs[].tier_start": MAX_TIER_LABEL,
    "Outline.arcs[].tier_end": MAX_TIER_LABEL,
    "Outline.thread_registry[].opened_in_arc": _max(Outline, "arcs"),
    "Outline.thread_registry[].must_close_by_arc": _max(Outline, "arcs"),
    "LedgerUpdate.protagonist_tier": MAX_TIER_LABEL,
    "LedgerUpdate.character_states": MAX_CAST,
    "LedgerUpdate.character_states[].name": _max(BibleCharacter, "name"),
    "LedgerUpdate.character_states[].tier": MAX_TIER_LABEL,
    "LedgerUpdate.threads[].label": _max(ThreadRegistryEntry, "label"),
    "LedgerUpdate.threads[].question": _max(ThreadRegistryEntry, "question"),
    "LedgerUpdate.deaths": MAX_CAST,
    "LedgerUpdate.appearance_changes[].name": _max(BibleCharacter, "name"),
    "ChapterOutline.chapters": _max(Arc, "chapter_count"),
    "ChapterOutline.chapters[].characters_present": MAX_CAST,
    "ChapterOutline.chapters[].tier_at_chapter": MAX_TIER_LABEL,
    "DraftChapter.scenes[].characters_present": MAX_CAST,
    # One entry per list the prompt asks to merge: at most every list of
    # every cast member.
    "CompactedRecord.lists": MAX_CAST * len(STATE_LISTS),
    "CompactedRecord.lists[].name": _max(BibleCharacter, "name"),
}

_WORD_NUMBERS = {
    word: i
    for i, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
    )
}
_N = r"(\d+|[a-z]+)"
_STATED = re.compile(
    rf"\b(?:at most|up to|under|no more than)\s+{_N}|\b{_N}\s*(?:-|to)\s*{_N}\b",
    re.IGNORECASE,
)


def _stated(description: str, kind: str) -> int | None:
    """The upper figure a description asks for, in the bound's own unit.

    A length only counts when it names its unit, characters or words — "one
    or two sentences" is guidance, but not a number anything can check.
    """
    found: list[int] = []
    for match in _STATED.finditer(description):
        raw = match.group(1) or match.group(3)
        value = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw.casefold())
        if value is None:
            continue
        if kind == "maxLength":
            unit = description[match.end() :].split(maxsplit=1)
            if not unit or not unit[0].startswith(("character", "word")):
                continue
            value *= WORD_CHARS if unit[0].startswith("word") else 1
        found.append(value)
    return max(found) if found else None


def _hidden_bounds(model: type[BaseModel]) -> list[tuple[str, str, int, str]]:
    """(path, kind, bound, description) for every upper bound the prompt strips."""
    found: list[tuple[str, str, int, str]] = []

    def walk(strict: dict, relaxed: dict, path: str) -> None:
        for kind in ("maxItems", "maxLength", "maximum"):
            if kind in strict:
                found.append((path, kind, strict[kind], relaxed.get("description", "")))
        for name, sub in (strict.get("properties") or {}).items():
            walk(sub, relaxed["properties"][name], f"{path}.{name}")
        if isinstance(strict.get("items"), dict):
            walk(strict["items"], relaxed["items"], f"{path}[]")

    walk(json_schema_for(model, relax=False), json_schema_for(model), model.__name__)
    return found


_EVERY_BOUND = [b for m in PROMPTED_MODELS for b in _hidden_bounds(m)]


class TestEveryHiddenBound:
    """Each bound the prompt strips is stated, echoed, or has measured room.

    Every hidden-bound bug so far — facts at 10, a contradiction at 400,
    `last_touched` at 20, injuries at 6 — was found by a paid live run and
    then fixed by hand in one field, with a hand-kept list of five guarded
    fields. This walks all of them, so a new bound with no stated guidance
    and no evidence of room fails here rather than in a run.
    """

    @pytest.mark.parametrize(
        ("path", "kind", "bound", "description"), _EVERY_BOUND, ids=[b[0] for b in _EVERY_BOUND]
    )
    def test_it_has_room(self, path: str, kind: str, bound: int, description: str) -> None:
        stated = _stated(description, kind)
        if stated is not None:
            # A range the model is told, such as a 1-10 scale, is a definition
            # it will not overrun; a count or a length is guidance it might.
            limit = bound if kind == "maximum" else HEADROOM * bound
            assert stated <= limit, (
                f"{path} asks for up to {stated} against a hidden {kind} of {bound}"
            )
        elif path in ECHOES:
            assert ECHOES[path] <= bound, (
                f"{path} repeats a value bounded at {ECHOES[path]} but allows only {bound}"
            )
        else:
            assert path in OBSERVED, (
                f"{path} has a hidden {kind} of {bound} that no description states. "
                "State the count or length the model should aim for (well inside "
                "it), or record the most a measured run produced in OBSERVED."
            )
            assert OBSERVED[path] <= HEADROOM * bound, (
                f"{path}: a measured run reached {OBSERVED[path]} of a hidden "
                f"{bound}. Raise the bound or state a smaller target."
            )

    def test_the_evidence_names_real_bounds(self) -> None:
        """A renamed field must not leave its entry vouching for nothing."""
        paths = {b[0] for b in _EVERY_BOUND}
        assert set(OBSERVED) <= paths, set(OBSERVED) - paths
        assert set(ECHOES) <= paths, set(ECHOES) - paths

    def test_every_prompted_model_is_covered(self) -> None:
        """Every model a pass sends to a provider, found in the source."""
        from pathlib import Path

        import mnp_story

        sent = set()
        for source in Path(mnp_story.__file__).parent.glob("*.py"):
            text = source.read_text(encoding="utf-8")
            sent |= set(re.findall(r"generate_validated\(\s*([A-Z]\w+)", text))
            sent |= set(re.findall(r"json_schema_for\(([A-Z]\w+)", text))
        assert sent, "the scan found nothing; the call sites have moved"
        assert sent <= {m.__name__ for m in PROMPTED_MODELS}, sent

    def test_the_parser_reads_what_the_descriptions_say(self) -> None:
        assert _stated("Spoken text. 25-50 words.", "maxLength") == 50 * WORD_CHARS
        assert _stated("20 to 60 characters, carrying the hook.", "maxLength") == 60
        assert _stated("In one or two sentences.", "maxLength") is None
        assert _stated("Four to six ordered moments.", "maxItems") == 6
        assert _stated("At most 8, most important first.", "maxItems") == 8
        assert _stated("On a scale of 1 to 10.", "maximum") == 10
