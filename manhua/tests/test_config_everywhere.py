"""`estimate` and `outline` read the `--config` file `generate` reads.

Only `generate` did, so a preset shaped neither an outline nor the web's
live estimate: a preset saying `parts: 3` was quoted as one part on the New
story screen and as three on the review that followed, and an outline
reviewed from it was not the outline its story would be written from. Each
command now resolves the keys it takes through the one table (`FLAG_KEYS`),
flags still winning, and `schema --json` says which commands read which key.

All offline; nothing here is a paid run.
"""

from __future__ import annotations

import json

import pytest
import typer
from typer.testing import CliRunner

from mnp_story.cli import app
from mnp_story.config import FLAG_KEYS, NEGATING_KEYS

cli = CliRunner()
PREMISE = "a lamplighter whose lamps show the street as it was a hundred years ago"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def preset(tmp_path, text: str) -> str:
    path = tmp_path / "preset.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


PRESET = (
    "story:\n  duration: 1h\n  parts: 2\n  chapter_length: 10m\n  arcs: 4-5\n"
    "llm:\n  model: claude-opus-5\n  audit_model: claude-sonnet-5\n  max_cost: 7.5\n"
    "originality:\n  audit: false\n"
)


class TestEstimate:
    def _run(self, tmp_path, *flags):
        result = cli.invoke(
            app, ["estimate", "--config", preset(tmp_path, PRESET), *flags, "--json"]
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def test_the_preset_shapes_the_price(self, tmp_path) -> None:
        body = self._run(tmp_path)
        assert body["plan"]["target_duration_s"] == 3600
        assert body["plan"]["parts"] == 2
        assert body["estimate"]["models"]["chapter"] == "claude-opus-5"
        assert body["estimate"]["models"]["audit"] == "claude-sonnet-5"
        assert body["estimate"]["scope"]["originality_audit"] is False

    def test_it_is_the_price_generate_quotes(self, tmp_path, names) -> None:
        """The live estimate and the review agree on a preset."""
        body = self._run(tmp_path)
        review = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--config",
                preset(tmp_path, PRESET),
                "--dry-run",
                "--json",
            ],
        )
        assert json.loads(review.stdout)["estimate"] == body["estimate"]

    def test_a_flag_still_wins(self, tmp_path) -> None:
        assert self._run(tmp_path, "--parts", "1")["plan"]["parts"] == 1

    def test_a_bad_file_is_refused_as_json(self, tmp_path) -> None:
        result = cli.invoke(
            app, ["estimate", "--config", preset(tmp_path, 'story:\n  parts: "2"\n'), "--json"]
        )
        assert result.exit_code == 2
        assert "story.parts" in json.loads(result.stdout)["detail"]


class TestOutline:
    def _run(self, tmp_path, names, *flags, text=PRESET):
        result = cli.invoke(
            app,
            [
                "outline",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--config",
                preset(tmp_path, text),
                *flags,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def test_the_preset_shapes_the_outline(self, tmp_path, names) -> None:
        body = self._run(tmp_path, names)
        assert body["plan"]["parts"] == 2
        assert body["plan"]["target_duration_s"] == 3600
        assert body["estimate"]["models"]["bible"] == "claude-opus-5"
        assert body["estimate"]["models"]["audit"] == "claude-sonnet-5"
        assert body["estimate"]["scope"]["originality_audit"] is False
        assert body["ceiling"]["max_cost"] == 7.5

    def test_a_flag_still_wins(self, tmp_path, names) -> None:
        assert self._run(tmp_path, names, "--max-cost", "3")["ceiling"]["max_cost"] == 3

    def test_the_name_gate_can_be_switched_off_in_the_file(self, tmp_path) -> None:
        empty = tmp_path / "empty.txt"
        empty.write_text("# nothing\n", encoding="utf-8")
        body = self._run(tmp_path, str(empty), text="originality:\n  name_gate: false\n")
        assert "protected names" in body["not_checked"]


def _commands() -> dict:
    group = typer.main.get_command(app)
    ctx = typer.Context(group)
    return {name: group.get_command(ctx, name) for name in group.list_commands(ctx)}


@pytest.fixture(scope="module")
def doc() -> dict:
    return json.loads(cli.invoke(app, ["schema", "--json"]).stdout)


class TestTheSchemaSaysWhoReadsWhat:
    def test_every_config_reading_command_publishes_its_keys(self, doc) -> None:
        for command in doc["commands"]:
            if not command["reads_config"]:
                continue
            for p in command["params"]:
                if p["name"] in FLAG_KEYS:
                    assert p["config_key"] == ".".join(FLAG_KEYS[p["name"]]), p["name"]
                elif p["name"] in NEGATING_KEYS:
                    assert p["config_negates"] is True

    def test_each_key_names_the_commands_that_read_it(self, doc) -> None:
        keys = {k["path"]: k for k in doc["config"]["keys"]}
        assert sorted(keys["story.parts"]["read_by"]) == ["estimate", "generate", "outline"]
        assert keys["quality.max_gate_rounds"]["read_by"] == ["generate"]
        assert keys["story.target_duration_s"]["alias_of"] == "story.duration"
        assert keys["story.target_duration_s"]["flag"] == "--duration"
        assert keys["originality.premise_audit"]["alias_of"] == "originality.audit"

    def test_every_flag_a_config_reading_command_takes_is_one_it_resolves(self) -> None:
        """A command that took `--config` and a mapped flag without resolving
        it would ignore the file for that flag. Read from the code: every
        such parameter must be named in the command's own resolution."""
        import inspect

        from mnp_story import cli as module

        for name, command in _commands().items():
            params = {p.name for p in command.params}
            if "config" not in params:
                continue
            source = inspect.getsource(getattr(module, name))
            for flag in params & (set(FLAG_KEYS) | set(NEGATING_KEYS)):
                assert f'"{flag}")' in source, f"{name} takes --{flag} and never resolves it"
