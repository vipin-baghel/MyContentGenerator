"""`mnp-story schema` — the CLI describing itself. PRD 12.3, 12.7.

mnp-web cannot import mnp_story, so without this it would build its forms
from a hand-copied list of flags, and the first flag added to the CLI would be
the first one the web module silently lacked. These tests pin the properties
that make the description trustworthy rather than merely present: it is the
whole of stdout, it covers every command and option, and the config keys it
publishes are exactly the ones `generate` reads.
"""

from __future__ import annotations

import json

import pytest
import typer
from typer.testing import CliRunner

from mnp_story.cli import COMMAND_COST, REPORT_SCHEMA, SHOW_WHAT, app
from mnp_story.config import FLAG_KEYS, NEGATING_KEYS, SCHEMA, unhonoured_keys
from mnp_story.gates import GATE_POLICIES
from mnp_story.providers.llm.base import DISABLED_PROVIDERS
from mnp_story.providers.llm.claude_cli import EFFORT_LEVELS
from mnp_story.runner import DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_MODELS

cli = CliRunner()


@pytest.fixture(scope="module")
def doc() -> dict:
    result = cli.invoke(app, ["schema", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def command(doc: dict, name: str) -> dict:
    return next(c for c in doc["commands"] if c["name"] == name)


def param(doc: dict, cmd: str, name: str) -> dict:
    return next(p for p in command(doc, cmd)["params"] if p["name"] == name)


def click_commands():
    group = typer.main.get_command(app)
    ctx = typer.Context(group)
    return {name: group.get_command(ctx, name) for name in group.list_commands(ctx)}


class TestThePayload:
    def test_it_is_the_whole_of_stdout(self) -> None:
        """Parsed straight from stdout: a stray progress line would break it."""
        out = cli.invoke(app, ["schema", "--json"]).stdout
        json.loads(out)
        assert out.lstrip().startswith("{")

    def test_it_is_versioned_like_every_other_payload(self, doc) -> None:
        assert doc["schema_version"] == REPORT_SCHEMA
        assert doc["program"] == "mnp-story"


class TestCoverage:
    def test_every_command_is_described(self, doc) -> None:
        assert {c["name"] for c in doc["commands"]} == set(click_commands())

    def test_every_command_says_whether_it_spends_money(self, doc) -> None:
        """A new command fails here until it declares its cost."""
        assert set(COMMAND_COST) == set(click_commands())
        for c in doc["commands"]:
            assert c["cost"], c["name"]

    def test_every_parameter_of_every_command_survives(self, doc) -> None:
        for name, cmd in click_commands().items():
            described = {p["name"] for p in command(doc, name)["params"]}
            assert described == {p.name for p in cmd.params}, name

    @pytest.mark.parametrize(
        "flag",
        [
            "--premise",
            "--duration",
            "--parts",
            "--through-part",
            "--effort",
            "--model",
            "--max-cost",
            "--config",
            "--resume",
            "--force",
            "--dry-run",
            "--json",
            "--log-json",
            "--chapter-workers",
            "--gate-failure",
            "--no-audit",
        ],
    )
    def test_generate_carries_the_flags_an_operator_sets(self, doc, flag) -> None:
        flags = {f for p in command(doc, "generate")["params"] for f in p["flags"]}
        assert flag in flags

    @pytest.mark.parametrize(
        ("name", "kind"),
        [
            ("parts", "integer"),
            ("through_part", "integer"),
            ("max_cost", "number"),
            ("output", "path"),
            ("dry_run", "boolean"),
            ("premise", "string"),
            ("gate_failure", "choice"),
        ],
    )
    def test_types_are_what_a_form_needs(self, doc, name, kind) -> None:
        assert param(doc, "generate", name)["type"] == kind

    def test_a_positional_argument_is_described_as_one(self, doc) -> None:
        bundle = param(doc, "validate", "bundle")
        assert bundle["kind"] == "argument"
        assert bundle["type"] == "path"
        assert bundle["required"]

    def test_short_flags_are_kept(self, doc) -> None:
        assert "-p" in param(doc, "generate", "premise")["flags"]

    def test_every_option_says_what_it_does(self, doc) -> None:
        """A form built from the schema shows `help` beside each input (PRD
        12.5); an option with none reaches the New story screen unexplained."""
        silent = [
            f"{c['name']} {p['name']}"
            for c in doc["commands"]
            for p in c["params"]
            if p["kind"] == "option" and not (p.get("help") or "").strip()
        ]
        assert silent == []


class TestChoices:
    """Values checked in code are published from the same names."""

    def test_gate_failure(self, doc) -> None:
        assert param(doc, "generate", "gate_failure")["choices"] == list(GATE_POLICIES)

    def test_effort(self, doc) -> None:
        assert param(doc, "generate", "effort")["choices"] == list(EFFORT_LEVELS)

    def test_show_what(self, doc) -> None:
        assert param(doc, "show", "what")["choices"] == list(SHOW_WHAT)

    def test_every_backend_is_a_choice(self, doc) -> None:
        """No backend is refused today: `anthropic` is rebuilt, and offered."""
        assert DISABLED_PROVIDERS == {}
        provider = param(doc, "generate", "provider")
        assert {"claude_cli", "anthropic"} <= set(provider["choices"])
        listed = {p["name"]: p for p in doc["providers"]}
        assert listed["anthropic"]["enabled"] is True
        assert listed["anthropic"]["reason"] is None
        assert listed["claude_cli"]["enabled"] is True

    def test_a_refused_backend_is_not_a_choice_but_is_explained(
        self, refusing_schema, refused_backend
    ) -> None:
        provider = param(refusing_schema, "generate", "provider")
        assert "anthropic" not in provider["choices"]
        assert provider["disabled_choices"] == {"anthropic": refused_backend}
        listed = {p["name"]: p for p in refusing_schema["providers"]}
        assert listed["anthropic"]["enabled"] is False
        assert listed["anthropic"]["reason"] == refused_backend
        assert listed["claude_cli"]["enabled"] is True


class TestConfigKeys:
    """The table `generate` resolves through is the table `schema` publishes."""

    def test_every_mapped_flag_is_a_real_generate_option(self) -> None:
        options = {p.name for p in click_commands()["generate"].params}
        assert set(FLAG_KEYS) | set(NEGATING_KEYS) <= options

    def test_every_mapped_key_is_one_the_file_may_carry(self) -> None:
        for block, key in [*FLAG_KEYS.values(), *NEGATING_KEYS.values()]:
            assert key in SCHEMA[block], f"{block}.{key}"

    def test_the_published_key_is_the_resolved_one(self, doc) -> None:
        for name, (block, key) in FLAG_KEYS.items():
            assert param(doc, "generate", name)["config_key"] == f"{block}.{key}"
        assert param(doc, "generate", "no_name_gate")["config_negates"] is True

    def test_every_key_the_file_may_carry_is_listed(self, doc) -> None:
        listed = {(k["block"], k["key"]) for k in doc["config"]["keys"]}
        assert listed == {(b, k) for b, keys in SCHEMA.items() for k in keys}

    def test_keys_nothing_reads_are_marked_so(self, doc) -> None:
        """A form must not offer a setting that changes nothing.

        Changed on purpose: three keys (`story.target_duration_s`,
        `llm.audit_model`, `quality.duration_tolerance`) used to be accepted
        and never read. They are honoured now, so nothing is unread — and a
        key added without a flag behind it fails here.
        """
        unread = {k["path"] for k in doc["config"]["keys"] if not k["honoured"]}
        assert unread == {f"{b}.{k}" for b, k in unhonoured_keys()}
        assert unread == set()

    def test_the_commands_that_read_a_config_file(self, doc) -> None:
        """Changed on purpose: `outline` and `estimate` take the file
        `generate` reads, so a preset shapes an outline and its price."""
        assert sorted(doc["config"]["read_by"]) == ["estimate", "generate", "outline"]

    def test_a_key_in_the_file_actually_changes_the_run(self, tmp_path) -> None:
        """Behaviour, not bookkeeping: the table is what `generate` applies."""
        config = tmp_path / "run.yaml"
        config.write_text("story:\n  parts: 2\n", encoding="utf-8")
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        base = [
            "generate",
            "-p",
            "a courier who trades memories for speed",
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            str(names),
            "--config",
            str(config),
            "--dry-run",
            "--json",
        ]

        from_file = json.loads(cli.invoke(app, base).stdout)
        assert from_file["plan"]["parts"] == 2

        flag_wins = json.loads(cli.invoke(app, [*base, "--parts", "3"]).stdout)
        assert flag_wins["plan"]["parts"] == 3


class TestDefaults:
    def test_they_are_the_runners(self, doc) -> None:
        assert doc["defaults"]["model"] == DEFAULT_MODEL
        assert doc["defaults"]["models"] == DEFAULT_MODELS
        assert doc["defaults"]["effort"] == DEFAULT_EFFORT
        assert doc["defaults"]["provider"] == "claude_cli"

    def test_the_known_models_include_the_default(self, doc) -> None:
        assert DEFAULT_MODEL in doc["known_models"]


def test_the_human_rendering_names_every_command() -> None:
    """Both renderings or neither (CLAUDE.md)."""
    result = cli.invoke(app, ["schema"])
    assert result.exit_code == 0
    for name in click_commands():
        assert name in result.output
