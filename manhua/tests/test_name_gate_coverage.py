"""The script's name gate honours the allowlist and reads every text a viewer sees.

It matched raw entries, ignoring `protected_names.allowlist.txt`, so a name the
blueprint check had cleared failed every chapter that said it and queued paid
rewrites (story-bundle-10). And it read only narration and the cast, so a
protected title in a chapter heading, a cliffhanger or an image prompt went to
a title card or the image model with every gate passing (story-bundle-11).

Invented names only (acceptance criterion 21).
"""

from __future__ import annotations

from tests.conftest import make_script

from mnp_story.gates import GateConfig, gate_name_collision, run_gates
from mnp_story.originality import ProtectedNames
from mnp_story.validate import GateOverrides, resolve_gates

NAME = "Emberfall Saga"


def _script(**where):
    script = make_script()
    payload = script.model_dump(mode="json")
    if "title" in where:
        payload["title"] = where["title"]
    chapter = payload["chapters"][1]
    for key in ("chapter_title", "cliffhanger"):
        if key in where:
            chapter["title" if key == "chapter_title" else key] = where[key]
    if "image_prompt" in where:
        chapter["scenes"][2]["image_prompt"] = where["image_prompt"]
    if "narration" in where:
        chapter["scenes"][2]["narration"] = where["narration"]
    return type(script).model_validate(payload)


class TestTheAllowlist:
    def test_an_allowlisted_entry_does_not_reach_the_gate(self) -> None:
        names = ProtectedNames(entries=("Lantern Guild", NAME), allowlist=("Lantern Guild",))
        assert names.as_tuple() == (NAME,)
        assert names.find_in("the Lantern Guild met at dusk") == []

    def test_the_gate_honours_it_directly(self) -> None:
        script = _script(narration="The Lantern Guild met at dusk and counted the cost.")
        flagged = gate_name_collision(script, GateConfig(protected_names=("Lantern Guild",)))
        allowed = gate_name_collision(
            script,
            GateConfig(protected_names=("Lantern Guild",), allowed_names=("Lantern Guild",)),
        )
        assert not flagged.passed
        assert allowed.passed

    def test_validate_passes_the_allowlist_through(self) -> None:
        from mnp_core.models.bundle import BundleManifest

        manifest = BundleManifest.model_validate(
            {
                "bundle_id": "abc",
                "generated_by": "g",
                "generated_at": "2026-01-01T00:00:00Z",
                "plan": {
                    "target_duration_s": 600,
                    "words_per_minute": 150,
                    "total_words": 1,
                    "chapter_count": 2,
                    "total_scenes": 20,
                    "estimated_narration_s": 1,
                    "assembly_overhead_s": 0,
                    "estimated_final_s": 60,
                },
                "hashes": {"script": "s", "style": "t"},
            }
        )
        names = ProtectedNames(entries=("Lantern Guild",), allowlist=("Lantern Guild",))
        config, *_ = resolve_gates(manifest, GateOverrides(protected_names=names))
        assert config.allowed_names == ("Lantern Guild",)


class TestEveryTextIsRead:
    def test_the_script_title(self) -> None:
        result = gate_name_collision(
            _script(title=f"{NAME}: The Hundredfold"), GateConfig(protected_names=(NAME,))
        )
        assert [str(f) for f in result.findings] == [
            "protected name 'emberfall saga' in the script title"
        ]

    def test_a_chapter_title(self) -> None:
        result = gate_name_collision(
            _script(chapter_title=f"The Return of {NAME}"), GateConfig(protected_names=(NAME,))
        )
        assert not result.passed
        assert "the title of ch_02" in str(result.findings[0])

    def test_a_cliffhanger(self) -> None:
        result = gate_name_collision(
            _script(cliffhanger=f"And then {NAME} opened its eyes."),
            GateConfig(protected_names=(NAME,)),
        )
        assert "the cliffhanger of ch_02" in str(result.findings[0])

    def test_an_image_prompt(self) -> None:
        result = gate_name_collision(
            _script(image_prompt=f"a lone figure beneath the {NAME} banner, rain"),
            GateConfig(protected_names=(NAME,)),
        )
        assert "the image prompt" in str(result.findings[0])
        assert result.findings[0].scene_id is not None

    def test_plan_copied_texts_queue_no_rewrite(self) -> None:
        """A prose rewrite cannot change a title or a cliffhanger."""
        script = _script(chapter_title=f"The Return of {NAME}", cliffhanger=f"{NAME} wakes.")
        report = run_gates(script, GateConfig(protected_names=(NAME,)))
        gate = next(r for r in report.results if r.name == "name_collision")
        assert not gate.passed
        assert "ch_02" not in report.chapters_to_regenerate() or any(
            r.name != "name_collision" and "ch_02" in r.offending_chapters
            for r in report.soft_failures
        )

    def test_an_image_prompt_is_the_prose_passes_to_fix(self) -> None:
        script = _script(image_prompt=f"a lone figure beneath the {NAME} banner, rain")
        gate = gate_name_collision(script, GateConfig(protected_names=(NAME,)))
        assert gate.offending_chapters == ["ch_02"]

    def test_punctuation_after_a_name_does_not_hide_it(self) -> None:
        """Tokens kept their punctuation: "saga." was never "saga"."""
        names = ProtectedNames(entries=(NAME, "Kael Ashborne"))
        assert names.find_in("He read Emberfall Saga.") == ["emberfall saga"]
        assert names.find_in("Kael Ashborne, the hunter, and Kael Ashborne's blade") == [
            "kael ashborne"
        ]
        assert names.find_in("the ember fell; a saga began") == []

    def test_narration_is_still_read(self) -> None:
        result = gate_name_collision(
            _script(narration=f"{NAME} was a story nobody in the harbour told twice."),
            GateConfig(protected_names=(NAME,)),
        )
        assert "in narration" in str(result.findings[0])
