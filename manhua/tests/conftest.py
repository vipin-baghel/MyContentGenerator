"""Fixture builders for a valid Script, plus knobs to plant specific defects.

Every gate test works by taking `make_script()` and breaking exactly one thing,
so a failing test names the defect it planted.

All invented names here are deliberately generic-genre, never drawn from a
published work (acceptance criterion 21).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from mnp_core.models.script import Chapter, Character, Plan, Scene, Script, Style, Variant


def pytest_collection_modifyitems(config, items) -> None:
    """Tests marked `media` need a real FFmpeg and FFprobe: without them they
    skip, saying so, rather than fail (the offline suite runs anywhere)."""

    def found(env: str, name: str) -> bool:
        return bool(shutil.which(os.environ.get(env, "").strip() or name))

    if found("FFMPEG_BINARY", "ffmpeg") and found("FFPROBE_BINARY", "ffprobe"):
        return
    skip = pytest.mark.skip(reason="needs FFmpeg and FFprobe (not found)")
    for item in items:
        if item.get_closest_marker("media"):
            item.add_marker(skip)


WPM = 150


@pytest.fixture(autouse=True)
def _no_live_providers(request, monkeypatch):
    """Make it impossible for a test to reach a real, billable backend.

    Not a hypothetical. A CLI test asserted on the error you get when the
    shipped protected-names list is empty; populating that list for a real run
    made the guard pass, so `generate` sailed on to `get_provider("claude_cli")`
    and started spending money from inside `pytest`. The suite hung instead of
    failing, which is the worst way to find out.

    What is forbidden is the *call*, not the construction. `--dry-run`
    deliberately builds a provider without using one: resolving the binary or
    the API key is part of the pre-flight, and a guard that refused that would
    be stopping a command whose whole purpose is to spend nothing. So the
    factory returns something that looks like a provider and detonates the
    moment anyone bills against it.

    Tests marked `live` are exempt — that marker is the deliberate opt-in, and
    it is already gated on RUN_LIVE_TESTS.
    """
    if request.node.get_closest_marker("live"):
        return

    from mnp_story.providers.llm import base

    class Detonates:
        """Constructs freely, refuses to be called."""

        def __init__(self, name: str) -> None:
            self.name = name

        def complete_json(self, **kwargs):
            raise AssertionError(
                f"test tried to call the real {self.name!r} provider. Tests "
                "are offline: inject a stub, or mark the test `live`."
            )

    def factory(name: str, **kwargs):
        return Detonates(name)

    # Both the factory and the name the CLI imported from it: patching only
    # the module leaves `cli.get_provider` bound to the original function.
    monkeypatch.setattr(base, "get_provider", factory)
    monkeypatch.setattr("mnp_story.cli.get_provider", factory)


@pytest.fixture(autouse=True)
def _no_local_protected_names(monkeypatch):
    """Hide the operator's own protected-names list from the suite.

    `ProtectedNames.load()` with no path discovers a gitignored local list,
    which is what makes the documented commands work on a configured
    machine. It also makes every test that loads the default depend on
    whether the developer running it happens to have one — the shipped list
    is empty, so the same assertion passes on one machine and fails on the
    next. Tests that mean to exercise discovery point these back at a
    tmp_path themselves.
    """
    from mnp_story import originality

    monkeypatch.delenv(originality.NAMES_ENV, raising=False)
    monkeypatch.setattr(originality, "LOCAL_NAMES", ())


#: 36 words. Sits inside the 30-45 target so the pacing and duration gates pass
#: unless a test deliberately perturbs them.
BASE_NARRATION = (
    "The gate behind them turned red and the sound of it closing was not a sound "
    "at all but a pressure against the ears that every hunter in the room "
    "recognised and nobody wanted to name aloud tonight."
)

APPEARANCE = (
    "Late-teens man, lean and wiry, messy jet-black hair over dark grey eyes, pale "
    "skin, a thin scar through the left eyebrow, worn black jacket with a frayed "
    "collar over a grey shirt and scuffed boots."
)

APPEARANCE_ALT = (
    "Early-twenties woman, athletic build, chin-length honey-blonde hair, sharp amber "
    "eyes, fair skin, crimson and white uniform with a longsword at her hip and a "
    "battered pauldron on the left shoulder."
)


def make_scene(scene_id: str, *, narration: str | None = None, **kw) -> Scene:
    return Scene(
        scene_id=scene_id,
        narration=narration if narration is not None else BASE_NARRATION,
        image_prompt=kw.pop(
            "image_prompt",
            "a lone figure at the mouth of a sealed gate, rain, low angle, rim light",
        ),
        characters_in_scene=kw.pop("characters_in_scene", ["noh_kiyan"]),
        **kw,
    )


def make_chapter(
    index: int,
    *,
    scenes: int = 6,
    first_scene: int = 1,
    cliffhanger: str | None = "The fragment speaks his name before the cut",
    narrations: list[str] | None = None,
    **kw,
) -> Chapter:
    built = [
        make_scene(
            f"{first_scene + i:04d}",
            narration=(narrations[i] if narrations else None),
        )
        for i in range(scenes)
    ]
    return Chapter(
        chapter_id=f"ch_{index:02d}",
        title=kw.pop("title", f"Chapter {index}"),
        arc_id=kw.pop("arc_id", f"arc_{(index - 1) // 2 + 1}"),
        cliffhanger=cliffhanger,
        scenes=built,
        **kw,
    )


def make_script(
    *,
    chapters: int = 4,
    scenes_per_chapter: int = 6,
    characters: list[Character] | None = None,
    chapter_overrides: dict[int, dict] | None = None,
) -> Script:
    """A minimal but fully valid Script. Plan fields are derived, not guessed."""
    overrides = chapter_overrides or {}
    built: list[Chapter] = []
    next_scene = 1
    for i in range(1, chapters + 1):
        kw = dict(scenes=scenes_per_chapter, first_scene=next_scene)
        kw.update(overrides.get(i, {}))
        chapter = make_chapter(i, **kw)
        built.append(chapter)
        next_scene += len(chapter.scenes)

    cast = characters or [
        Character(
            character_id="noh_kiyan",
            name="Noh Kiyan",
            tier="principal",
            role="protagonist",
            appearance=APPEARANCE,
            identity_cue="Noh Kiyan, black-haired young fighter in a worn black jacket",
        ),
        Character(
            character_id="seo_danbi",
            name="Seo Danbi",
            tier="recurring",
            role="ally",
            appearance=APPEARANCE_ALT,
            identity_cue="Seo Danbi, blonde swordswoman in crimson armour",
        ),
    ]

    total_scenes = sum(len(c.scenes) for c in built)
    total_words = sum(c.word_count for c in built)
    narration_s = total_words / WPM * 60
    # The contract floors a request at ten minutes and a fixture is a few
    # hundred words. The gap is carried as overhead, so the narration the plan
    # asked for — target less overhead, which the duration gate checks — is
    # exactly the narration the fixture contains.
    target_s = max(600, int(narration_s))

    return Script(
        bundle_id="testbundle_20260919_0000",
        title="The Hundredfold Test Fixture",
        plan=Plan(
            target_duration_s=target_s,
            words_per_minute=WPM,
            chapter_count=len(built),
            total_scenes=total_scenes,
            total_words=total_words,
            estimated_narration_s=narration_s,
            assembly_overhead_s=target_s - narration_s,
            estimated_final_s=max(float(target_s), 60.0),
        ),
        style=Style(
            visual_identity="rain-slick neon, brutalist towers, cold blue light",
            genre_tags=["progression fantasy"],
        ),
        characters=cast,
        chapters=built,
    )


@pytest.fixture
def story_bundle(tmp_path):
    """A complete, structurally clean bundle on disk, as a run leaves it.

    Lives here rather than in a test module because two of them need it, and
    importing a fixture across test modules makes the parameter that uses it
    look like a redefinition of the imported name. The builders are imported
    inside the body for the same reason.
    """
    return write_story_bundle(tmp_path / "abundle")


def write_story_bundle(path: Path, *, costs=None, premise: str = "premise") -> Path:
    """Write the `story_bundle` fixture's bundle to `path`. `costs`, when given,
    is the tracker the writer records as the story's spend."""
    from tests.test_bible import AUDIT_CLEAN, bible_payload
    from tests.test_runner import (
        AUDIT_OK,
        ScriptedProvider,
        chapter_plans,
        make_plan,
        outline_payload,
        prose,
    )

    from mnp_core.infra.costs import CostTracker
    from mnp_core.infra.retry import RetryConfig
    from mnp_story.bundle import write_story
    from mnp_story.gates import GateConfig
    from mnp_story.originality import ProtectedNames
    from mnp_story.runner import RunBudget, StoryRunner

    provider = ScriptedProvider(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=2)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        # Closes the registry's one thread and climbs to the outline's final
        # tier, so the bundle is structurally clean and a test asserting a
        # failure has to plant one.
        ledger=[
            {
                "protagonist_tier": "E",
                "threads": [
                    {
                        "label": "what it wants",
                        "status": "closed",
                        "resolved_by_scene_id": "0002",
                    }
                ],
            },
            {"protagonist_tier": "D"},
        ],
        audit=[AUDIT_OK],
    )
    result = StoryRunner(
        provider=provider,
        plan=make_plan(2),
        costs=CostTracker(),
        retry=RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0),
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(2, 2),
    ).run(premise)

    write_story(
        path,
        result,
        make_plan(2),
        premise=premise,
        generator="mnp-story test",
        models={"chapter": "m"},
        costs=costs,
    )
    return path


@pytest.fixture
def script() -> Script:
    return make_script()


@pytest.fixture
def variant_character() -> Character:
    return Character(
        character_id="noh_kiyan",
        name="Noh Kiyan",
        tier="principal",
        appearance=APPEARANCE,
        identity_cue="Noh Kiyan, black-haired young fighter",
        variants=[
            Variant(
                variant_id="v2",
                from_chapter="ch_03",
                appearance=APPEARANCE_ALT,
                appearance_delta="ash-marked violet eyes, long grey coat",
            )
        ],
    )


# -- mnp-web (PRD 12.9) -------------------------------------------------------
#
# The web tests drive a stub child, never mnp-story: `tests/fixtures/
# stub_mnp_story.py` speaks the CLI's JSON and event contract and cannot call
# anything. What it serves as `schema --json` is the real CLI's own schema, so
# the web module is validated against the options mnp-story actually has.

STUB_STORY = Path(__file__).parent / "fixtures" / "stub_mnp_story.py"
STUB_PRODUCE = Path(__file__).parent / "fixtures" / "stub_mnp_produce.py"


@pytest.fixture(autouse=True)
def _no_installed_produce(monkeypatch):
    """The web tests never start the real mnp-produce, installed or not: a
    test that wants one passes the stub (`produce_program`). Without this a
    Settings or Produce page drawn in a test would ask whatever mnp-produce
    this machine has, and a start would render a real video."""
    from mnp_web import programs

    real = programs.find_program
    monkeypatch.setattr(
        programs, "find_program", lambda name: None if name == "mnp-produce" else real(name)
    )


@pytest.fixture(autouse=True)
def _no_local_comfyui(monkeypatch, tmp_path_factory):
    """No test sees a ComfyUI this machine has: the managed install lives in
    a fresh folder, and no server is asked on localhost (readiness asks one
    at this machine's address when there is no install)."""
    try:
        from mnp_produce.providers import readiness
        from mnp_produce.providers.image import comfyui_setup
    except ImportError:
        return
    # This machine's shared local AI folder (C:\AI here) is never seen either.
    monkeypatch.delenv("MNP_LOCAL_AI_DIR", raising=False)
    home = tmp_path_factory.mktemp("comfyui_home")
    monkeypatch.setattr(comfyui_setup, "default_install_dir", lambda: home / "comfyui")
    monkeypatch.setattr(readiness, "_answers", lambda base_url: False)


@pytest.fixture
def produce_program(tmp_path, monkeypatch) -> list[str]:
    """The argv prefix that runs the mnp-produce stub, with its invocation log."""
    import sys

    monkeypatch.setenv("MNP_PRODUCE_STUB_LOG", str(tmp_path / "produce_invocations.jsonl"))
    for name in (
        "MNP_PRODUCE_STUB_PAID",
        "MNP_PRODUCE_STUB_DELAY",
        "MNP_PRODUCE_STUB_FAIL",
        "MNP_PRODUCE_STUB_NO_KOKORO_MODEL",
        "MNP_PRODUCE_STUB_WAITING",
    ):
        monkeypatch.delenv(name, raising=False)
    return [sys.executable, str(STUB_PRODUCE)]


@pytest.fixture(scope="session")
def story_schema() -> dict:
    """`mnp-story schema --json`, from the real CLI definitions."""
    import json

    from typer.testing import CliRunner

    from mnp_story.cli import app

    result = CliRunner().invoke(app, ["schema", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.fixture
def stub_program(tmp_path, story_schema, monkeypatch) -> list[str]:
    """The argv prefix that runs the stub, with its schema and invocation log."""
    import json
    import sys

    schema_file = tmp_path / "stub_schema.json"
    schema_file.write_text(json.dumps(story_schema), encoding="utf-8")
    monkeypatch.setenv("MNP_STUB_SCHEMA", str(schema_file))
    monkeypatch.setenv("MNP_STUB_LOG", str(tmp_path / "stub_invocations.jsonl"))
    monkeypatch.delenv("MNP_STUB_SCENARIO", raising=False)
    monkeypatch.delenv("MNP_STUB_DELAY", raising=False)
    monkeypatch.delenv("MNP_STUB_RELEASE", raising=False)
    return [sys.executable, str(STUB_STORY)]


# -- a refused backend ----------------------------------------------------------
#
# No backend is refused today: `DISABLED_PROVIDERS` is empty since the
# `anthropic` backend was rebuilt. The refusal is still the rule for a backend
# no call on can succeed, in every command, in `schema --json` and on every
# web screen, so its tests run on `anthropic` marked refused for one test.

#: What a refused backend's entry says, in those tests.
REFUSED_REASON = (
    "the 'anthropic' backend is refused for this test, standing in for a "
    "backend no call on can succeed"
)


@pytest.fixture
def refused_backend(story_schema, monkeypatch) -> str:
    """`anthropic` in `DISABLED_PROVIDERS` for one test; its reason.

    The one dict every reader shares — `check_provider` and `schema` alike —
    is changed in place and restored after. `story_schema` is built first, so
    the session's copy of the real schema never holds the refusal.
    """
    from mnp_story.providers.llm import base

    monkeypatch.setitem(base.DISABLED_PROVIDERS, "anthropic", REFUSED_REASON)
    return REFUSED_REASON


@pytest.fixture
def refusing_schema(refused_backend) -> dict:
    """`mnp-story schema --json` as the CLI prints it with `anthropic` refused."""
    import json

    from typer.testing import CliRunner

    from mnp_story.cli import app

    result = CliRunner().invoke(app, ["schema", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.fixture
def stub_refuses_a_backend(refusing_schema, stub_program) -> dict:
    """The stub child serves `refusing_schema`. Request it before the client."""
    import json
    import os

    Path(os.environ["MNP_STUB_SCHEMA"]).write_text(
        json.dumps(refusing_schema), encoding="utf-8"
    )
    return refusing_schema
