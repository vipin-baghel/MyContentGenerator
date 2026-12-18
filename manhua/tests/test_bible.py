"""Pass 1a. PRD sections 6.2, 6.2.1.

The provider is stubbed throughout, so these run offline and assert the
orchestration: ordering of the cheap gates against the paid call, the repair
round-trip, and the regeneration loop.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ConfigError, StoryGenerationError, StoryStructureError
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.results import LLMResult, Usage
from mnp_story.bible import generate_bible
from mnp_story.models import StoryBible
from mnp_story.originality import ProtectedNames
from mnp_story.schemas import json_schema_for, schema_token_estimate

NO_WAIT = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)

APPEARANCE = (
    "Late-teens man, lean and wiry, messy jet-black hair over dark grey eyes, pale "
    "skin, a thin scar through the left eyebrow, worn black jacket with a frayed "
    "collar over a grey shirt and scuffed boots."
)
APPEARANCE_2 = (
    "Early-twenties woman, athletic build, chin-length honey-blonde hair, sharp amber "
    "eyes, fair skin, crimson and white uniform with a longsword at her hip and a "
    "battered pauldron on the left shoulder."
)

TIERS = ["F", "E", "D", "C", "B", "A", "S", "Sovereign"]


def bible_payload(**overrides) -> dict:
    payload = {
        "schema_version": 1,
        "title": "The Hundredfold Hunter Who Counted",
        "logline": "A disposable low-rank hunter awakens a system that multiplies every gain.",
        "hook": (
            "Every hunter who cleared the sealed floor came back changed. "
            "He came back counting."
        ),
        "central_conflict": (
            "The gates are a succession trial and someone must take the throne."
        ),
        "narration_voice": "Third person past tense, terse, urgent. No rhetorical questions.",
        "world": {
            "setting": "A modern city fifteen years after the gates opened",
            "rules": ["Gates spawn on a fixed cycle"],
            "visual_identity": "rain-slick neon, brutalist towers, cold blue light",
        },
        "power_system": {
            "name": "Hunter Ranks",
            "tiers": list(TIERS),
            "cost_of_power": "Each tick burns a memory",
        },
        "characters": [
            {
                "name": "Noh Kiyan",
                "role": "protagonist",
                "appearance": APPEARANCE,
                "identity_cue": "Noh Kiyan, black-haired fighter in a worn jacket",
                "want": "To afford his mother's treatment",
                "flaw": "Believes he deserves to be disposable",
            },
            {
                "name": "Seo Danbi",
                "role": "ally",
                "appearance": APPEARANCE_2,
                "identity_cue": "Seo Danbi, blonde swordswoman in crimson armour",
                "want": "To clear her guild's debt",
                "flaw": "Cannot delegate risk",
            },
        ],
        "tone_guardrails": ["no deus ex machina rescues"],
    }
    payload.update(overrides)
    return payload


AUDIT_CLEAN = {
    "verdict": "diverges",
    "closest_known_work": "generic dungeon progression genre",
    "overlap_type": "tropes_only",
    "specific_overlaps": [],
    "risk": "low",
}


class StubProvider:
    """Returns queued payloads; records how it was called."""

    name = "stub"

    def __init__(self, *payloads: dict) -> None:
        self.queue = list(payloads)
        self.calls: list[dict] = []

    def complete_json(self, *, system, user, schema, model, **kw) -> LLMResult:
        self.calls.append({"system": system, "user": user, "schema": schema, "model": model})
        if not self.queue:
            raise AssertionError("stub provider ran out of queued payloads")
        return LLMResult(
            data=self.queue.pop(0),
            usage=Usage(input_tokens=10, output_tokens=20, cost_usd=0.01, model=model),
        )


PROTECTED = ProtectedNames(entries=("Emberfall Saga", "Kael Ashborne"))


def run(provider, **kw):
    return generate_bible(
        kw.pop("premise", "a low-rank hunter gains a multiplier system"),
        provider=provider,
        model="test-model",
        protected=kw.pop("protected", PROTECTED),
        retry=NO_WAIT,
        **kw,
    )


class TestModelValidation:
    def test_valid_payload_parses(self) -> None:
        assert StoryBible.model_validate(bible_payload()).protagonist.name == "Noh Kiyan"

    def test_exactly_one_protagonist(self) -> None:
        payload = bible_payload()
        payload["characters"][1]["role"] = "protagonist"
        with pytest.raises(ValidationError, match="exactly one protagonist"):
            StoryBible.model_validate(payload)

    def test_duplicate_tiers_are_rejected(self) -> None:
        payload = bible_payload()
        payload["power_system"]["tiers"] = ["E", "D", "E"]
        with pytest.raises(ValidationError, match="duplicates"):
            StoryBible.model_validate(payload)

    def test_no_ending_field_is_required(self) -> None:
        """The blueprint deliberately leaves the finish open."""
        assert "ending" not in StoryBible.model_fields

    def test_model_is_not_asked_for_ids_or_tiers(self) -> None:
        """Both are derived; asking a model for a regex-shaped slug only
        creates a way for the whole generation to fail."""
        schema = json_schema_for(StoryBible)
        character = schema["properties"]["characters"]["items"]
        assert "character_id" not in character.get("required", [])
        assert "tier" not in character.get("required", [])

    def test_finalise_derives_slugs_and_tiers(self) -> None:
        bible = StoryBible.model_validate(bible_payload()).finalise()
        assert [c.character_id for c in bible.characters] == ["noh_kiyan", "seo_danbi"]
        assert bible.protagonist.tier == "principal"

    def test_finalise_deduplicates_slugs(self) -> None:
        payload = bible_payload()
        payload["characters"][1]["name"] = "Noh Kiyan"
        bible = StoryBible.model_validate(payload).finalise()
        assert [c.character_id for c in bible.characters] == ["noh_kiyan", "noh_kiyan_2"]

    def test_finalise_handles_non_ascii_names(self) -> None:
        payload = bible_payload()
        payload["characters"][0]["name"] = "Noh Ki-yan!!"
        bible = StoryBible.model_validate(payload).finalise()
        assert bible.characters[0].character_id == "noh_ki_yan"

    def test_finalise_fills_a_missing_cue(self) -> None:
        payload = bible_payload()
        payload["characters"][0]["identity_cue"] = ""
        bible = StoryBible.model_validate(payload).finalise()
        assert bible.characters[0].identity_cue.startswith("Noh Kiyan, ")

    def test_proper_nouns_cover_the_invented_names(self) -> None:
        nouns = StoryBible.model_validate(bible_payload()).proper_nouns()
        assert "Noh Kiyan" in nouns
        assert "Hunter Ranks" in nouns


class TestSchemaSize:
    """The earlier, larger schema exhausted the CLI's structured-output retries."""

    def test_schema_sent_to_the_model_is_unconstrained(self) -> None:
        """Checks keys, not substrings: a description may mention 'pattern'."""
        found: list[str] = []

        def walk(node, path=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in ("minLength", "maxLength", "pattern", "minItems", "maxItems"):
                        found.append(f"{path}.{k}")
                    walk(v, f"{path}.{k}")
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}]")

        walk(json_schema_for(StoryBible))
        assert found == []

    def test_developer_docstrings_are_not_shipped_to_the_model(self) -> None:
        """Pydantic copies class docstrings into the schema; ours are notes
        about implementation history and cost ~300 tokens of prompt."""
        schema = json_schema_for(StoryBible)
        assert "description" not in schema
        assert "description" not in schema["properties"]["characters"]["items"]

    def test_strict_schema_is_still_available_for_validation_docs(self) -> None:
        blob = json.dumps(json_schema_for(StoryBible, relax=False))
        assert "maxLength" in blob

    def test_enums_and_descriptions_survive(self) -> None:
        """Relaxing drops constraints, not guidance."""
        schema = json_schema_for(StoryBible)
        character = schema["properties"]["characters"]["items"]
        assert "enum" in character["properties"]["role"]
        assert character["properties"]["appearance"]["description"]

    def test_blueprint_stays_small(self) -> None:
        """Field count and nesting drive structured-output retry failures."""
        schema = json_schema_for(StoryBible)
        assert len(schema["properties"]) <= 10
        assert schema_token_estimate(schema) < 700


class TestHappyPath:
    def test_generates_and_audits(self) -> None:
        provider = StubProvider(bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert result.bible.title.startswith("The Hundredfold")
        assert result.originality.overlap_type == "tropes_only"
        assert result.attempts == 1
        assert len(provider.calls) == 2

    def test_audit_can_be_skipped(self) -> None:
        provider = StubProvider(bible_payload())
        result = run(provider, run_audit=False)
        assert result.originality is None
        assert len(provider.calls) == 1

    def test_costs_are_attributed_per_stage(self) -> None:
        costs = CostTracker()
        run(StubProvider(bible_payload(), AUDIT_CLEAN), costs=costs)
        assert costs.by_stage["bible"] == pytest.approx(0.01)
        assert costs.by_stage["originality_audit"] == pytest.approx(0.01)
        assert costs.calls == 2

    def test_report_records_provenance(self) -> None:
        report = run(StubProvider(bible_payload(), AUDIT_CLEAN)).report()
        assert report["generated"] == "ai_generated"
        assert "not an adaptation" in report["statement"]
        assert report["name_gate"]["result"] == "pass"

    def test_schema_sent_matches_the_model(self) -> None:
        provider = StubProvider(bible_payload(), AUDIT_CLEAN)
        run(provider)
        assert provider.calls[0]["schema"] == json_schema_for(StoryBible)


class TestPremiseGuardOrdering:
    def test_blocked_premise_spends_nothing(self) -> None:
        """Layer 1 must run before any paid call."""
        provider = StubProvider(bible_payload())
        with pytest.raises(ConfigError):
            run(provider, premise="recap of Emberfall Saga")
        assert provider.calls == [], "premise guard must precede the API call"


class TestRepairRoundTrip:
    def test_invalid_then_valid_succeeds(self) -> None:
        broken = bible_payload()
        broken["characters"] = []
        provider = StubProvider(broken, bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert result.bible.protagonist.name == "Noh Kiyan"
        assert "FAILED VALIDATION" in provider.calls[1]["user"]
        # The repair prompt must name the actual failure, not just say "invalid".
        assert "no characters" in provider.calls[1]["user"]

    def test_invalid_twice_raises(self) -> None:
        broken = bible_payload()
        broken["characters"] = []
        provider = StubProvider(broken, dict(broken))
        with pytest.raises(StoryGenerationError, match="twice"):
            run(provider)

    def test_repair_is_costed_separately(self) -> None:
        broken = bible_payload()
        broken["power_system"]["tiers"] = ["E", "E", "D"]
        costs = CostTracker()
        run(StubProvider(broken, bible_payload(), AUDIT_CLEAN), costs=costs)
        assert costs.by_stage["bible_repair"] == pytest.approx(0.01)


class TestNameCollisionLoop:
    def test_collision_triggers_regeneration_with_a_ban_list(self) -> None:
        colliding = bible_payload()
        colliding["characters"][0]["name"] = "Kael Ashborne"
        provider = StubProvider(colliding, bible_payload(), AUDIT_CLEAN)

        result = run(provider)
        assert result.attempts == 2
        assert "FORBIDDEN NAMES" in provider.calls[1]["user"]
        assert "kael ashborne" in provider.calls[1]["user"]

    def test_persistent_collision_fails_the_run(self) -> None:
        colliding = bible_payload()
        colliding["characters"][0]["name"] = "Kael Ashborne"
        provider = StubProvider(colliding, dict(colliding), dict(colliding))
        with pytest.raises(StoryStructureError, match="kael ashborne"):
            run(provider, max_regenerations=2)

    def test_name_gate_runs_before_the_audit(self) -> None:
        """Layer 3 is free; the audit is not. Cheapest first."""
        colliding = bible_payload()
        colliding["characters"][0]["name"] = "Kael Ashborne"
        provider = StubProvider(colliding, bible_payload(), AUDIT_CLEAN)
        run(provider)
        # bible, regenerated bible, then audit — never audit on a colliding draft
        assert len(provider.calls) == 3
        assert "adversarial originality reviewer" in provider.calls[2]["system"]


STRUCTURAL = {
    **AUDIT_CLEAN,
    "overlap_type": "structural",
    "closest_known_work": "Emberfall Saga",
    "specific_overlaps": ["a disgraced smith", "a parent sealed in the forge"],
    "risk": "medium",
}


class TestAuditHandling:
    """A structural verdict used to be logged and otherwise ignored.

    The reasoning was sound — copyright protects expression, not shape —
    and it still let a live run continue past four cited plot elements. A
    reroll of the blueprint is ~$0.25 against an $18 run, so it is taken;
    it is not fatal if it does not help, because the call is a judgement
    and aborting would deny the operator their own read-through.
    """

    def test_structural_overlap_earns_a_regeneration(self) -> None:
        provider = StubProvider(bible_payload(), dict(STRUCTURAL), bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert result.originality.overlap_type == "tropes_only"

    def test_the_retry_is_told_what_to_diverge_from(self) -> None:
        provider = StubProvider(bible_payload(), dict(STRUCTURAL), bible_payload(), AUDIT_CLEAN)
        run(provider)
        retry_prompt = provider.calls[2]["user"]
        assert "AVOID THESE RESEMBLANCES" in retry_prompt
        assert "a parent sealed in the forge" in retry_prompt

    def test_the_first_finding_is_still_reported(self) -> None:
        """A resolved resemblance is a thing the operator should see."""
        provider = StubProvider(bible_payload(), dict(STRUCTURAL), bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert any("structural resemblance" in w for w in result.warnings)

    def test_persistent_structural_overlap_proceeds(self) -> None:
        """Shape is not expression; the run continues and says so."""
        provider = StubProvider(
            bible_payload(), dict(STRUCTURAL), bible_payload(), dict(STRUCTURAL)
        )
        result = run(provider)
        assert result.originality.overlap_type == "structural"
        assert any("proceeding, because shape is not expression" in w for w in result.warnings)

    def test_a_persistent_structural_overlap_reaches_the_report(self) -> None:
        """`originality_report.json` is what the operator reads before publishing."""
        provider = StubProvider(
            bible_payload(), dict(STRUCTURAL), bible_payload(), dict(STRUCTURAL)
        )
        report = run(provider).report()
        assert report["audit"]["overlap_type"] == "structural"
        assert report["audit"]["closest_known_work"] == "Emberfall Saga"

    def test_tropes_only_produces_no_warning(self) -> None:
        assert run(StubProvider(bible_payload(), AUDIT_CLEAN)).warnings == []

    def test_an_over_long_verdict_is_repaired_not_fatal(self) -> None:
        """A live run died here, three minutes in: `closest_known_work` ran
        past its bound on a clean verdict, and the audit had no repair."""
        rambling = {**AUDIT_CLEAN, "closest_known_work": "a lantern guild " * 30}
        provider = StubProvider(bible_payload(), rambling, AUDIT_CLEAN)
        result = run(provider)
        assert result.originality.overlap_type == "tropes_only"
        # The repair names the field, so the model knows what to shorten.
        assert "closest_known_work" in provider.calls[2]["user"]

    def test_the_audit_repair_is_costed_separately(self) -> None:
        rambling = {**AUDIT_CLEAN, "verdict": "diverges " * 80}
        costs = CostTracker()
        run(StubProvider(bible_payload(), rambling, AUDIT_CLEAN), costs=costs)
        assert costs.by_stage["originality_audit_repair"] == pytest.approx(0.01)

    def test_an_audit_invalid_twice_still_fails(self) -> None:
        rambling = {**AUDIT_CLEAN, "closest_known_work": "a lantern guild " * 30}
        provider = StubProvider(bible_payload(), rambling, dict(rambling))
        with pytest.raises(StoryGenerationError, match="originality audit"):
            run(provider)

    def test_specific_expression_regenerates_once_with_the_overlaps_cited(self) -> None:
        blocking = {
            **AUDIT_CLEAN,
            "overlap_type": "specific_expression",
            "closest_known_work": "Emberfall Saga",
            "specific_overlaps": ["identical throne-sealing finale"],
            "risk": "high",
        }
        provider = StubProvider(bible_payload(), blocking, bible_payload(), AUDIT_CLEAN)
        result = run(provider)

        assert result.originality.overlap_type == "tropes_only"
        retry_prompt = provider.calls[2]["user"]
        assert "AVOID THESE RESEMBLANCES" in retry_prompt
        assert "identical throne-sealing finale" in retry_prompt

    def test_persistent_specific_expression_aborts_before_production(self) -> None:
        """Better to abort than render $50 of borrowed expression."""
        blocking = {
            **AUDIT_CLEAN,
            "overlap_type": "specific_expression",
            "closest_known_work": "Emberfall Saga",
            "specific_overlaps": ["identical finale"],
            "risk": "high",
        }
        provider = StubProvider(
            bible_payload(), dict(blocking), bible_payload(), dict(blocking)
        )
        with pytest.raises(StoryStructureError, match="Emberfall Saga"):
            run(provider)


class TestTierLabels:
    """Tiers are identifiers that later passes echo verbatim.

    A real run produced tier names that were whole sentences; the failure
    surfaced two passes later against the outline's field length and named the
    wrong field. Bounded at the point of creation instead.
    """

    def test_short_labels_pass(self) -> None:
        payload = bible_payload()
        payload["power_system"]["tiers"] = ["F-Rank", "Marrow Read", "Standing Balance"]
        assert StoryBible.model_validate(payload).power_system.tiers[0] == "F-Rank"

    def test_a_tier_written_as_a_description_is_rejected(self) -> None:
        payload = bible_payload()
        payload["power_system"]["tiers"] = [
            "Surface Pull - a vague gut-deep sense of stronger or weaker, no numbers",
            "Marrow Read",
            "Echo Flash",
        ]
        with pytest.raises(ValidationError, match="is a description"):
            StoryBible.model_validate(payload)

    def test_the_error_says_where_to_put_the_explanation(self) -> None:
        payload = bible_payload()
        payload["power_system"]["tiers"] = ["x" * 80, "B", "C"]
        with pytest.raises(ValidationError, match="cost_of_power"):
            StoryBible.model_validate(payload)

    def test_multiline_tier_is_rejected(self) -> None:
        payload = bible_payload()
        payload["power_system"]["tiers"] = ["F\nrank", "E", "D"]
        with pytest.raises(ValidationError, match="is a description"):
            StoryBible.model_validate(payload)
