"""The YAML config layer. PRD 3.2, 3.5.

Precedence is the whole feature: **flag → file → built-in default.** Get it
wrong in either direction and the operator's settings are silently ignored or
silently win over what they just typed.

The other half is refusing typos. A config file is written once and read for
months; `chapter_lenght: 12m` quietly doing nothing is the kind of bug that
gets discovered from an invoice.
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_story.cli import app
from mnp_story.config import SCHEMA, Config, load_config

cli = CliRunner()


def write(tmp_path, text: str):
    path = tmp_path / "story.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class TestLoading:
    def test_no_path_is_an_empty_config(self) -> None:
        assert load_config(None).story == {}

    def test_a_missing_file_is_an_error(self, tmp_path) -> None:
        """Running on defaults because a filename was mistyped is how a run
        costs what the config was written to prevent."""
        with pytest.raises(ConfigError, match="not found"):
            load_config(tmp_path / "absent.yaml")

    def test_an_empty_file_is_fine(self, tmp_path) -> None:
        assert load_config(write(tmp_path, "")).story == {}

    def test_blocks_are_read(self, tmp_path) -> None:
        cfg = load_config(
            write(tmp_path, "story:\n  duration: 2h\nllm:\n  provider: anthropic\n")
        )
        assert cfg.get("story", "duration") == "2h"
        assert cfg.get("llm", "provider") == "anthropic"

    def test_malformed_yaml_says_so(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="not valid YAML"):
            load_config(write(tmp_path, "story:\n  - [unclosed\n"))

    def test_a_scalar_document_is_refused(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="expected a mapping"):
            load_config(write(tmp_path, "just a string\n"))


class TestTyposAreRefused:
    def test_an_unknown_key_is_an_error(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match=r"unknown key story\.chapter_lenght"):
            load_config(write(tmp_path, "story:\n  chapter_lenght: 12m\n"))

    def test_it_suggests_the_right_spelling(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="did you mean 'chapter_length'"):
            load_config(write(tmp_path, "story:\n  chapter_lenght: 12m\n"))

    def test_an_unknown_block_is_an_error(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="unknown block 'storey'"):
            load_config(write(tmp_path, "storey:\n  duration: 2h\n"))

    def test_a_block_that_is_not_a_mapping_is_an_error(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="must be a mapping"):
            load_config(write(tmp_path, "story: 3h\n"))

    def test_an_empty_block_is_allowed(self, tmp_path) -> None:
        """Commenting a block out should not be an error."""
        assert load_config(write(tmp_path, "story:\n")).story == {}


class TestPrecedence:
    def _cfg(self) -> Config:
        return Config(story={"duration": "2h", "parts": 2})

    def test_the_file_beats_the_built_in_default(self) -> None:
        got = self._cfg().pick("3h", on_cli=False, block="story", key="duration")
        assert got == "2h"

    def test_a_flag_beats_the_file(self) -> None:
        got = self._cfg().pick("4h", on_cli=True, block="story", key="duration")
        assert got == "4h"

    def test_a_typed_flag_wins_even_when_it_equals_the_default(self) -> None:
        """`--parts 1` against a file saying 3 is a deliberate override.

        Comparing the value to its default cannot see this, which is why the
        answer comes from Click's parameter source instead.
        """
        assert self._cfg().pick(1, on_cli=True, block="story", key="parts") == 1

    def test_the_default_survives_when_nothing_says_otherwise(self) -> None:
        got = Config().pick("3h", on_cli=False, block="story", key="duration")
        assert got == "3h"

    def test_a_falsy_file_value_still_wins(self) -> None:
        """`0` and `False` are settings, not absences."""
        cfg = Config(llm={"max_cost": 0.0})
        assert cfg.pick(5.0, on_cli=False, block="llm", key="max_cost") == 0.0


class TestThroughTheCommand:
    """The file has to actually reach the run, not just parse."""

    def _dry_run(self, tmp_path, yaml_text: str, *extra):
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        cfg = write(tmp_path, yaml_text)
        return cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "out"),
                "--config",
                str(cfg),
                "--protected-names",
                str(names),
                "--dry-run",
                *extra,
            ],
        )

    def test_duration_from_the_file_changes_the_estimate(self, tmp_path) -> None:
        short = self._dry_run(tmp_path, "story:\n  duration: 1h\n")
        assert short.exit_code == 0, short.output
        assert "5" in short.output  # 1h is five chapters

    def test_parts_from_the_file_reach_the_plan(self, tmp_path) -> None:
        result = self._dry_run(tmp_path, "story:\n  duration: 3h\n  parts: 3\n")
        assert result.exit_code == 0, result.output
        assert "part_03/" in "".join(result.output.split())

    def test_a_flag_still_overrides_the_file(self, tmp_path) -> None:
        result = self._dry_run(tmp_path, "story:\n  duration: 3h\n  parts: 3\n", "--parts", "1")
        assert result.exit_code == 0, result.output
        assert "part_01/" not in "".join(result.output.split())

    def test_the_protected_names_path_comes_through_as_a_path(self, tmp_path) -> None:
        """YAML gives strings; `_banned_phrases` calls `.is_file()`."""
        names = tmp_path / "from_config.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        cfg = write(
            tmp_path,
            f"originality:\n  protected_names_file: {names.as_posix()}\n",
        )
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "out"),
                "--config",
                str(cfg),
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_a_blank_path_means_unset_not_the_current_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        """`Path("")` is `Path(".")`, a directory that is not a names list.

        Left alone, a key blanked to mean "use the default" resolves to the
        working directory, reports as a missing file, and counts as a path
        the operator asked for — which suppresses the discovery the blank
        was meant to invoke.
        """
        from mnp_story import originality

        local = tmp_path / "found.txt"
        local.write_text("title: Some Published Series\n", encoding="utf-8")
        monkeypatch.setattr(originality, "LOCAL_NAMES", (local,))

        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "out"),
                "--config",
                str(write(tmp_path, 'originality:\n  protected_names_file: ""\n')),
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_a_bad_config_stops_the_run_before_anything_else(self, tmp_path) -> None:
        result = self._dry_run(tmp_path, "story:\n  chapter_lenght: 12m\n")
        assert result.exit_code == 2
        assert "unknown key" in result.output

    def test_the_gate_policy_can_be_set_in_the_file(self, tmp_path) -> None:
        result = self._dry_run(tmp_path, "quality:\n  on_gate_failure: nonsense\n")
        assert result.exit_code == 2
        assert "regenerate, warn, fail" in result.output

    def test_the_name_gate_can_be_switched_off_in_the_file(self, tmp_path) -> None:
        """Equivalent to --no-name-gate; the PRD names it `name_gate: false`."""
        cfg = write(tmp_path, "originality:\n  name_gate: false\n")
        empty = tmp_path / "empty.txt"
        empty.write_text("# nothing\n", encoding="utf-8")
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "out"),
                "--config",
                str(cfg),
                "--protected-names",
                str(empty),
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output


def test_every_schema_block_is_documented_in_the_prd() -> None:
    """The file is operator-facing; an undocumented key is a private API."""
    from pathlib import Path

    prd = Path("prd.md").read_text(encoding="utf-8")
    for block in SCHEMA:
        assert f"{block}:" in prd, f"{block} is not in the PRD config section"
