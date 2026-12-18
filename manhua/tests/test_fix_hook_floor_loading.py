"""A short hook is repaired where it is written, and still loads where it is kept.

AC9 added a ten-character floor to `StoryBible.hook` as a field bound, so a
checkpoint (`.work/story_state.json`, `StoryState.bible`) or a
`story_bible.json` written before it — whose hook may be empty — no longer
loaded: a resume, `show --what bible` or `--what cast` of that story raised.
The floor now holds only for a bible the bible pass has just been sent
(`models.FRESH_BIBLE`, the validation context `bible._one_attempt` passes),
where a violation feeds the repair prompt; every stored bible goes on loading.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError
from tests.test_bible import AUDIT_CLEAN, StubProvider, bible_payload, run
from typer.testing import CliRunner

from mnp_core.infra.errors import StoryGenerationError
from mnp_story.cli import app
from mnp_story.models import FRESH_BIBLE, MIN_HOOK_CHARS, StoryBible
from mnp_story.state import StoryState

cli = CliRunner()


class TestAStoredBibleLoads:
    @pytest.mark.parametrize("hook", ["", "   ", "Go."])
    def test_a_bible_with_a_short_hook(self, hook: str) -> None:
        bible = StoryBible.model_validate(bible_payload(hook=hook))
        assert bible.hook == hook.strip()

    def test_an_old_checkpoint_with_an_empty_hook(self) -> None:
        bible = StoryBible.model_validate(bible_payload()).finalise()
        document = json.loads(StoryState(premise="p", bible=bible).model_dump_json())
        document["bible"]["hook"] = ""
        state = StoryState.model_validate_json(json.dumps(document))
        assert state.bible is not None and state.bible.hook == ""

    def test_show_reads_an_old_story_bible_json(self, tmp_path) -> None:
        bible = StoryBible.model_validate(bible_payload(hook="")).finalise()
        (tmp_path / "story_bible.json").write_text(bible.model_dump_json(), encoding="utf-8")
        result = cli.invoke(app, ["show", str(tmp_path), "--what", "bible", "--json"])
        assert result.exit_code == 0, result.stdout
        assert json.loads(result.stdout)["bible"]["hook"] == ""


class TestAFreshBibleIsHeldToTheFloor:
    @pytest.mark.parametrize("hook", ["", "   ", "x" * (MIN_HOOK_CHARS - 1)])
    def test_under_the_floor_is_refused(self, hook: str) -> None:
        with pytest.raises(ValidationError, match="hook"):
            StoryBible.model_validate(bible_payload(hook=hook), context=FRESH_BIBLE)

    def test_at_the_floor_passes(self) -> None:
        hook = "x" * MIN_HOOK_CHARS
        assert StoryBible.model_validate(bible_payload(hook=hook), context=FRESH_BIBLE)

    def test_an_empty_hook_is_repaired_by_the_bible_pass(self) -> None:
        provider = StubProvider(bible_payload(hook=""), bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert result.bible.hook == bible_payload()["hook"]
        repair = provider.calls[1]["user"].split("FAILED VALIDATION", 1)[1]
        assert "hook" in repair and "cold open" in repair

    def test_twice_short_is_a_generation_failure(self) -> None:
        provider = StubProvider(bible_payload(hook="Go."), bible_payload(hook=""))
        with pytest.raises(StoryGenerationError, match="hook"):
            run(provider)
