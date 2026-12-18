"""A config file is typed and range-checked before any call. PRD 3.2, 3.5.

Only the key names used to be checked. `max_gate_rounds: "2"` passed every
pre-flight and raised a `TypeError` once a part's prose had been bought;
`max_cost: "five dollars"` left `--json` with an empty stdout; negative
budgets and PRD 3.2's own `arcs: [5, 8]` were taken as given or crashed. And
three keys the file accepted were never read — among them the duration key
PRD 3.2 documents — while `premise_audit` switched off the originality audit
under a name that sounds like the premise guard.

All offline; runs use the scripted stub at $0.01 a call.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate, ran
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_story.cli import app
from mnp_story.config import load_config, unhonoured_keys

cli = CliRunner()
PREMISE = "a bell-founder whose bells ring only for the dead"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def config(tmp_path, text: str) -> str:
    path = tmp_path / "preset.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def dry_run(tmp_path, names, text: str, *flags):
    return cli.invoke(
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
            config(tmp_path, text),
            *flags,
            "--dry-run",
            "--json",
        ],
    )


#: A value of the wrong type, and the field path the refusal must name.
WRONG_TYPES = [
    ('quality:\n  max_gate_rounds: "2"\n', "quality.max_gate_rounds"),
    ('story:\n  max_principal: "5"\n', "story.max_principal"),
    ('quality:\n  max_total_regenerations: "6"\n', "quality.max_total_regenerations"),
    ('llm:\n  max_cost: "five dollars"\n', "llm.max_cost"),
    ('story:\n  parts: "3"\n', "story.parts"),
    ("llm:\n  timeout_s: soon\n", "llm.timeout_s"),
    ("story:\n  duration: true\n", "story.duration"),
    ('originality:\n  name_gate: "false"\n', "originality.name_gate"),
]

#: In type and out of range (PRD 3.5).
OUT_OF_RANGE = [
    ("quality:\n  max_gate_rounds: 9\n", "quality.max_gate_rounds"),
    ("quality:\n  max_total_regenerations: -4\n", "quality.max_total_regenerations"),
    ("llm:\n  max_cost: -10\n", "llm.max_cost"),
    ("story:\n  words_per_minute: 250\n", "story.words_per_minute"),
    ("quality:\n  duration_tolerance: 0\n", "quality.duration_tolerance"),
    ("story:\n  arcs: [8, 5]\n", "story.arcs"),
]


class TestTheFileIsTyped:
    @pytest.mark.parametrize(("text", "path"), WRONG_TYPES + OUT_OF_RANGE)
    def test_refused_in_the_free_pre_flight_as_json(self, tmp_path, names, text, path) -> None:
        result = dry_run(tmp_path, names, text)
        assert result.exit_code == 2, result.output
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError"
        assert path in body["detail"]

    @pytest.mark.parametrize(("text", "path"), WRONG_TYPES[:3])
    def test_the_paid_run_buys_nothing(self, monkeypatch, tmp_path, names, text, path) -> None:
        provider = parts_provider()
        result = generate(
            monkeypatch,
            provider,
            tmp_path / "out",
            names,
            "--yes",
            "--config",
            config(tmp_path, text),
            "--log-json",
        )
        assert result.exit_code == 2
        assert provider.calls == []
        last = json.loads(result.stderr.strip().splitlines()[-1])
        assert last["event"] == "run.error"
        assert path in last["detail"]

    def test_every_problem_is_named_at_once(self, tmp_path) -> None:
        path = tmp_path / "two.yaml"
        path.write_text('quality:\n  max_gate_rounds: "2"\nllm:\n  max_cost: -1\n', "utf-8")
        with pytest.raises(ConfigError) as caught:
            load_config(path)
        assert "quality.max_gate_rounds" in str(caught.value)
        assert "llm.max_cost" in str(caught.value)

    def test_prds_list_form_of_the_arc_range_is_read(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "story:\n  arcs: [6, 7]\n")
        assert result.exit_code == 0, result.output
        body = json.loads(result.stdout)
        assert (body["estimate"]["low"]["arcs"], body["estimate"]["high"]["arcs"]) == (6, 7)

    def test_a_null_budget_still_means_sized_to_the_story(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "quality:\n  max_total_regenerations: null\n")
        assert result.exit_code == 0, result.output


class TestTheFlagsAreHeldToTheSameRanges:
    @pytest.mark.parametrize(
        ("flags", "named"),
        [
            (("--max-gate-rounds", "99"), "--max-gate-rounds"),
            (("--max-cost", "-1"), "--max-cost"),
            (("--max-regenerations", "-2"), "--max-regenerations"),
            (("--timeout", "0"), "--timeout"),
            (("--duration-tolerance", "1.5"), "--duration-tolerance"),
            (("--max-principal", "0"), "--max-principal"),
        ],
    )
    def test_refused(self, tmp_path, names, flags, named) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                *flags,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert named in json.loads(result.stdout)["detail"]

    def test_no_gate_rounds_is_still_a_setting(self, tmp_path, names) -> None:
        """0 means gate once, rewrite nothing — relied on across the suite."""
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--max-gate-rounds",
                "0",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output


class TestNoKeyIsIgnored:
    def test_nothing_the_file_accepts_goes_unread(self) -> None:
        assert unhonoured_keys() == set()

    def test_prds_duration_key_sets_the_duration(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "story:\n  target_duration_s: 1200\n")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["plan"]["target_duration_s"] == 1200

    def test_both_duration_keys_must_agree(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "story:\n  target_duration_s: 1200\n  duration: 2h\n")
        assert result.exit_code == 2
        assert "same setting" in json.loads(result.stdout)["detail"]

    def test_the_flag_still_wins_over_the_alias(self, tmp_path, names) -> None:
        result = dry_run(
            tmp_path, names, "story:\n  target_duration_s: 1200\n", "--duration", "1h"
        )
        assert json.loads(result.stdout)["plan"]["target_duration_s"] == 3600

    def test_the_audit_model_key_sets_the_audit_model(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "llm:\n  audit_model: claude-haiku-4-5-20251001\n")
        assert result.exit_code == 0, result.output
        models = json.loads(result.stdout)["estimate"]["models"]
        assert models["audit"] == "claude-haiku-4-5-20251001"
        assert models["chapter"] != "claude-haiku-4-5-20251001"

    def test_and_so_does_the_flag(self, tmp_path, names) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--audit-model",
                "claude-sonnet-5",
                "--dry-run",
                "--json",
            ],
        )
        assert json.loads(result.stdout)["estimate"]["models"]["audit"] == "claude-sonnet-5"

    def test_an_unknown_audit_model_is_refused(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "llm:\n  audit_model: claude-sonet-5\n")
        assert result.exit_code == 2
        assert "never run against" in json.loads(result.stdout)["detail"]

    def test_the_duration_tolerance_key_reaches_the_gate(
        self, monkeypatch, tmp_path, names
    ) -> None:
        """Behaviour, not bookkeeping: the bundle records what gated it."""
        out = tmp_path / "out"
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--yes",
            "--config",
            config(tmp_path, "quality:\n  duration_tolerance: 0.5\n"),
        )
        assert ran(result), result.output
        manifest = json.loads((out / "part_01" / "bundle.json").read_text(encoding="utf-8"))
        assert manifest["gate_settings"]["duration_tolerance"] == 0.5

    def test_so_does_the_flag(self, monkeypatch, tmp_path, names) -> None:
        out = tmp_path / "out"
        result = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--duration-tolerance", "0.2"
        )
        assert ran(result), result.output
        manifest = json.loads((out / "part_01" / "bundle.json").read_text(encoding="utf-8"))
        assert manifest["gate_settings"]["duration_tolerance"] == 0.2


class TestTheOriginalityAuditKey:
    """Named for what it switches off; the old name still works."""

    @pytest.mark.parametrize("key", ["audit", "premise_audit"])
    def test_false_skips_the_originality_audit(self, tmp_path, names, key) -> None:
        result = dry_run(tmp_path, names, f"originality:\n  {key}: false\n")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["estimate"]["scope"]["originality_audit"] is False

    def test_the_two_names_must_agree(self, tmp_path, names) -> None:
        result = dry_run(
            tmp_path, names, "originality:\n  audit: true\n  premise_audit: false\n"
        )
        assert result.exit_code == 2

    def test_the_premise_guard_is_not_mistaken_for_it(self, tmp_path, names) -> None:
        """PRD 3.2's `premise_guard` used to be steered to `premise_audit`,
        which switches off a different check altogether."""
        result = dry_run(tmp_path, names, "originality:\n  premise_guard: false\n")
        assert result.exit_code == 2
        detail = json.loads(result.stdout)["detail"]
        assert "has no switch" in detail
        assert "did you mean" not in detail

    def test_a_typo_is_pointed_at_the_current_name(self, tmp_path) -> None:
        path = tmp_path / "typo.yaml"
        path.write_text("originality:\n  audti: false\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="did you mean 'audit'"):
            load_config(path)
