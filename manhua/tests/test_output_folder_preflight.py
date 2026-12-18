"""`-o` is refused in the free pre-flight when no story could live there.

* An `-o` that is an existing file passed `generate --dry-run` and `outline
  --dry-run` ("output directory: passed") and failed only when the first paid
  pass wrote into it.
* An `-o` inside another story — `saga/part_03`, `solo/sub`, `generate
  --force -o saga/part_01` — was accepted by the pre-flight and by the web's
  review. After the run the Library showed a phantom part or the wrong
  blueprint, and the story written was never listed, since a story's inside
  is not walked. Both the CLI and the web refuse it now, by one rule
  (`mnp_core.models.parts.enclosing_story`).
"""

from __future__ import annotations

import json

import pytest
from tests.test_renumber_citations import _story
from typer.testing import CliRunner

from mnp_core.models.parts import enclosing_story
from mnp_story.cli import app
from mnp_web.commands import Roots

cli = CliRunner()


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def preflight(command: str, out, names, *flags):
    return cli.invoke(
        app,
        [
            command,
            "-p",
            "A lamplighter keeps the harbour lights.",
            "-o",
            str(out),
            "--protected-names",
            names,
            "--dry-run",
            "--json",
            *flags,
        ],
    )


def refusal(result) -> str:
    assert result.exit_code == 2, result.output
    return json.loads(result.stdout)["detail"]


class TestAnOutputThatIsAFile:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_it_is_refused_for_free(self, command, tmp_path, names) -> None:
        out = tmp_path / "notes.txt"
        out.write_text("not a folder", encoding="utf-8")
        assert "is a file, not a folder" in refusal(preflight(command, out, names))
        assert out.read_text(encoding="utf-8") == "not a folder"


class TestAnOutputInsideAnotherStory:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_a_new_part_folder_of_a_story_in_parts(self, command, tmp_path, names) -> None:
        root = _story(tmp_path)
        detail = refusal(preflight(command, root / "part_03", names))
        assert "inside" in detail and "a story in parts" in detail
        assert not (root / "part_03").exists()

    def test_force_into_a_written_part(self, tmp_path, names) -> None:
        root = _story(tmp_path)
        before = (root / "part_01" / "script.json").read_bytes()
        detail = refusal(preflight("generate", root / "part_01", names, "--force"))
        assert "inside" in detail
        assert (root / "part_01" / "script.json").read_bytes() == before

    def test_a_folder_inside_a_single_bundle(self, tmp_path, names) -> None:
        root = _story(tmp_path)
        detail = refusal(preflight("generate", root / "part_02" / "sub", names))
        assert "part_02, which is a bundle (it holds bundle.json)" in detail

    def test_a_folder_inside_an_outline_or_a_run(self, tmp_path, names) -> None:
        run = tmp_path / "running"
        (run / ".work").mkdir(parents=True)
        (run / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        assert "a run's checkpoint" in refusal(preflight("outline", run / "x", names))
        draft = tmp_path / "draft"
        draft.mkdir()
        (draft / "story_bible.json").write_text("{}", encoding="utf-8")
        assert "an outline" in refusal(preflight("generate", draft / "x", names))

    def test_the_story_folder_itself_is_not_inside_one(self, tmp_path, names) -> None:
        root = _story(tmp_path)
        result = preflight("generate", root, names, "--force", "--parts", "2")
        assert result.exit_code == 0, result.output
        beside = preflight("generate", tmp_path / "saga_two", names)
        assert beside.exit_code == 0, beside.output


class TestTheWebRefusesItToo:
    def test_roots_refuse_an_output_inside_a_story(self, tmp_path) -> None:
        stories = (tmp_path / "stories").resolve()
        stories.mkdir()
        _story(stories)  # stories/saga
        roots = Roots(stories, (tmp_path / "ws").resolve())
        for inside in ("saga/part_03", "saga/part_01", "saga/part_02/sub"):
            with pytest.raises(ValueError, match="inside saga") as caught:
                roots.resolve("output", inside)
            assert "choose a folder beside it" in str(caught.value)
        assert roots.resolve("output", "saga") == stories / "saga"
        assert roots.resolve("output", "saga_two") == stories / "saga_two"

    def test_a_request_says_so_before_any_preflight(self, story_schema, tmp_path) -> None:
        from mnp_web.commands import RequestError, build

        stories = (tmp_path / "stories").resolve()
        stories.mkdir()
        _story(stories)
        roots = Roots(stories, (tmp_path / "ws").resolve())
        with pytest.raises(RequestError) as caught:
            build(
                story_schema,
                "generate",
                {"premise": "p", "output": "saga/part_01", "force": True},
                roots=roots,
            )
        assert any("inside saga/" in p for p in caught.value.problems)

    def test_the_stories_root_itself_is_not_a_story_that_encloses(self, tmp_path) -> None:
        stories = (tmp_path / "stories").resolve()
        stories.mkdir()
        (stories / "story.json").write_text("{}", encoding="utf-8")
        assert enclosing_story(stories / "new", stop=stories) is None
