"""A missing names or phrases list never silently turns a gate off.

`--banned-phrases typo.txt` (or a preset's `banned_phrases_file`) returned an
empty list, so the gate passed anything and reported `passed`, in `generate`
and `validate` alike (story-run-8, story-bundle-9). `validate --protected-names
typo.txt`, or plain `validate` from a directory where no list is discovered,
ran the name gate against nothing and stamped a bare `pass` with nothing under
`not_checked` (web-screens-docs-1).

Now an explicit path that is not a file is refused in every command, and a
name gate with no list is reported as not checked — never as passed — with the
verdict degraded as for any check that could not run.
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_story.bundle import write_bundle, write_story
from mnp_story.cli import app
from mnp_story.gates import (
    NAME_GATE_NOT_RUN,
    PACKAGED_BANNED_PHRASES,
    GateConfig,
    load_banned_phrases,
    run_gates,
)
from mnp_story.validate import validate_bundle

cli = CliRunner()


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "abundle"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


@pytest.fixture
def names(tmp_path):
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return path


class TestAnExplicitPathMustExist:
    def test_the_loader_refuses_a_typo(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="banned-phrases list not found"):
            load_banned_phrases(tmp_path / "typo_phrases.txt")

    def test_no_path_is_the_packaged_list(self) -> None:
        assert len(load_banned_phrases(None)) > 10
        assert load_banned_phrases(None) == load_banned_phrases(PACKAGED_BANNED_PHRASES)

    @pytest.mark.parametrize("flag", ["--banned-phrases", "--protected-names"])
    def test_validate_refuses_either(self, bundle, tmp_path, flag) -> None:
        result = cli.invoke(
            app,
            ["validate", str(bundle), "--dry-run", flag, str(tmp_path / "typo.txt"), "--json"],
        )
        assert result.exit_code == 2, result.output
        payload = json.loads(result.stdout)
        assert payload["error"] == "ConfigError"
        assert "not found" in payload["detail"]

    def test_generate_refuses_a_typo_in_the_dry_run(self, tmp_path, names) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier who trades memories for speed",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--banned-phrases",
                str(tmp_path / "typo.txt"),
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert "banned-phrases list not found" in json.loads(result.stdout)["detail"]

    def test_so_does_a_preset_naming_one(self, tmp_path, names) -> None:
        config = tmp_path / "preset.yaml"
        config.write_text(
            f"quality:\n  banned_phrases_file: {tmp_path / 'typo.txt'}\n".replace("\\", "/"),
            encoding="utf-8",
        )
        result = cli.invoke(
            app,
            [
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
            ],
        )
        assert result.exit_code == 2, result.output


class TestANameGateWithNoListIsNotAPass:
    def test_it_is_left_out_of_the_report_and_named(self) -> None:
        from tests.test_gates import _clean_script

        report = run_gates(_clean_script(), GateConfig())
        assert "name_collision" not in {r.name for r in report.results}
        assert report.not_run == (NAME_GATE_NOT_RUN,)
        assert report.verdict == "pass_with_warnings"

    def test_with_a_list_it_runs_and_can_pass(self) -> None:
        from tests.test_gates import _clean_script

        report = run_gates(_clean_script(), GateConfig(protected_names=("Kael Ashborne",)))
        assert "name_collision" in {r.name for r in report.results}
        assert report.verdict == "pass"

    def test_validate_reports_it_under_not_checked(self, bundle) -> None:
        result = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--json"])
        payload = json.loads(result.stdout)["bundles"][0]
        assert NAME_GATE_NOT_RUN in payload["not_checked"]
        assert "name_collision" not in {g["name"] for g in payload["gates"]}
        assert payload["verdict"] != "pass"

    def test_a_discovered_list_is_used(self, bundle, names, monkeypatch) -> None:
        monkeypatch.setenv("MNP_PROTECTED_NAMES", str(names))
        result = validate_bundle(bundle, write=False)
        assert NAME_GATE_NOT_RUN not in result.not_checked
        assert "name_collision" in {g.name for g in result.gates.results}

    def test_the_run_records_it_too(self, tmp_path) -> None:
        """`generate --no-name-gate`: the run's own report says not run."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")  # GateConfig() carries no names
        write_story(
            tmp_path / "solo", result, make_plan(2), premise="p", generator="g", models={}
        )
        report = json.loads((tmp_path / "solo" / "quality_report.json").read_text("utf-8"))
        assert report["gates_not_run"] == [NAME_GATE_NOT_RUN]
        assert "name_collision" not in {g["name"] for g in report["gates"]}
        manifest = json.loads((tmp_path / "solo" / "bundle.json").read_text("utf-8"))
        assert manifest["gates"]["quality"] != "pass"


class TestAnotherWorkingDirectory:
    def test_validate_still_checks_the_packaged_phrases(
        self, bundle, tmp_path, monkeypatch
    ) -> None:
        data = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = (
            "Little did he know the gate had already chosen him and counted the cost."
        )
        (bundle / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        result = validate_bundle(bundle, write=False)
        banned = next(g for g in result.gates.results if g.name == "banned_phrases")
        assert not banned.passed
        assert result.gate_settings.banned_phrases > 10
