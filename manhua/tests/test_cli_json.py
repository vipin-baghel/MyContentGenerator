"""The CLI surface a supervising process drives. PRD 11.2, 12.7.

`mnp-web` runs these commands as subprocesses and sees only what they print
(PRD 12.3), so every assertion here is `json.loads` on a stream. The gaps
these close were each found by running the command and reading the output:

* `estimate` could not price the run the form described, and the dry run
  that could had no `--json`;
* `outline` and `audit` had no machine output at all;
* under `--log-json` an error was still a Rich line, so the stream a
  supervisor parses ended in something it could not parse;
* `--resume` on a directory with no checkpoint bought a whole new story
  without the cost prompt;
* `audit --max-cost` was accepted and never checked;
* the `anthropic` backend was offered, and priced, although no call on it
  can succeed.

All offline. Paid commands run against stub providers injected where the
CLI builds its backend.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_core.models.results import LLMResult, Usage
from mnp_story.cli import REPORT_SCHEMA, app

runner = CliRunner()
PREMISE = "a soldier who inherits the memories of everyone he kills"


@pytest.fixture(autouse=True)
def _events_off():
    """The event level outlives a command; leaving it on leaks into later tests."""
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path):
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def lines(stream: str) -> list[dict]:
    """Every non-empty line must parse. That is the contract, not a nicety."""
    return [json.loads(line) for line in stream.splitlines() if line.strip()]


def events(result, name: str) -> list[dict]:
    return [e for e in lines(result.stderr) if e.get("event") == name]


class Queued:
    """Answers each call from a queue, keeping the last answer for the rest."""

    name = "stub"

    def __init__(self, *payloads, cost: float = 0.01) -> None:
        self.queue = list(payloads)
        self.cost = cost
        self.calls = 0

    def complete_json(self, *, system, user, schema, model, **kw) -> LLMResult:
        self.calls += 1
        payload = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        return LLMResult(data=payload, usage=Usage(cost_usd=self.cost, model=model))


def inject(monkeypatch, provider) -> None:
    """Where the CLI builds its backend. conftest's guard patches the same name."""
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: provider)


# ---------------------------------------------------------------------------
# A refused backend
# ---------------------------------------------------------------------------


class TestARefusedBackendIsRefused:
    """A backend no call on can succeed is refused in every command, before
    anything is built, priced or spent. None is refused today — `anthropic`,
    the one that was, is rebuilt — so `refused_backend` marks it refused for
    each test here. `test_anthropic_sdk.py` holds what it does when offered."""

    def test_estimate_refuses_to_price_it(self, refused_backend) -> None:
        result = runner.invoke(app, ["estimate", "--provider", "anthropic"])
        assert result.exit_code == 2
        assert refused_backend in " ".join(result.output.split())
        assert "total" not in result.output, "no price for an unusable backend"

    def test_the_dry_run_refuses_it(self, tmp_path, names, refused_backend) -> None:
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--provider",
                "anthropic",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2
        assert json.loads(result.stdout)["detail"] == refused_backend

    def test_the_yaml_key_is_refused_too(self, tmp_path, names, refused_backend) -> None:
        config = tmp_path / "run.yaml"
        config.write_text("llm:\n  provider: anthropic\n", encoding="utf-8")
        result = runner.invoke(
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
                str(config),
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2
        assert json.loads(result.stdout)["detail"] == refused_backend

    @pytest.mark.parametrize("command", ["outline", "audit"])
    def test_the_paid_commands_refuse_it_before_any_call(
        self, command, tmp_path, monkeypatch, refused_backend
    ) -> None:
        provider = Queued({})
        inject(monkeypatch, provider)
        argv = (
            ["outline", "-p", PREMISE, "--no-name-gate", "-o", str(tmp_path / "o")]
            if command == "outline"
            else ["audit", str(tmp_path)]
        )
        result = runner.invoke(app, [*argv, "--provider", "anthropic"])
        assert result.exit_code == 2
        assert refused_backend in " ".join(result.output.split())
        assert provider.calls == 0

    def test_the_library_refuses_it_as_well(self, refused_backend) -> None:
        """Not only the CLI: `get_provider` is where any caller builds one."""
        from mnp_core.infra.errors import ConfigError
        from mnp_story.providers.llm.base import check_provider

        with pytest.raises(ConfigError, match="refused for this test"):
            check_provider("anthropic")
        check_provider("claude_cli")


class TestTheAnthropicBackendIsOffered:
    """Rebuilt for the current API: priced (as derived, not measured) and
    accepted by every command that takes `--provider`."""

    def test_estimate_prices_it(self) -> None:
        payload = estimate_json("--provider", "anthropic")
        assert payload["estimate"]["backend"] == "anthropic"
        assert payload["estimate"]["measured"] is False

    @pytest.mark.parametrize("command", ["outline", "audit"])
    def test_the_paid_commands_build_it(self, command, tmp_path, monkeypatch) -> None:
        built = []

        def factory(name, **kwargs):
            built.append((name, kwargs))
            return Queued({})

        monkeypatch.setattr("mnp_story.cli.get_provider", factory)
        argv = (
            ["outline", "-p", PREMISE, "--no-name-gate", "-o", str(tmp_path / "o"), "--dry-run"]
            if command == "outline"
            else ["audit", str(tmp_path)]
        )
        runner.invoke(app, [*argv, "--provider", "anthropic", "--json"])
        assert built and built[0][0] == "anthropic"
        assert built[0][1]["effort"] == "high", "pinned: Opus 5.5 would run at medium"


# ---------------------------------------------------------------------------
# estimate prices the form; the dry run reports the whole pre-flight
# ---------------------------------------------------------------------------


def estimate_json(*flags) -> dict:
    result = runner.invoke(app, ["estimate", *flags, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


class TestEstimatePricesTheForm:
    def test_through_part_prices_only_the_prose_bought(self) -> None:
        """The reproduction: $84 quoted for a run costing about $29."""
        whole = estimate_json("--duration", "3h", "--parts", "3")["estimate"]
        first = estimate_json("--duration", "3h", "--parts", "3", "--through-part", "1")[
            "estimate"
        ]
        assert first["scope"]["chapters_priced"] == 15
        assert whole["scope"]["chapters_priced"] == 45
        assert first["high"]["usd"] < 0.45 * whole["high"]["usd"]

    def test_both_ends_are_reported_and_the_prompt_uses_the_high_one(self) -> None:
        estimate = estimate_json("--duration", "3h", "--arcs", "5-8")["estimate"]
        assert estimate["low"]["arcs"] == 5
        assert estimate["high"]["arcs"] == 8
        assert estimate["high"]["usd"] > estimate["low"]["usd"]
        assert estimate["confirmation_uses"] == "high"

    @pytest.mark.parametrize("flag", ["--no-audit", "--no-originality-audit"])
    def test_skipping_a_pass_lowers_the_price(self, flag) -> None:
        full = estimate_json()["estimate"]
        lighter = estimate_json(flag)["estimate"]
        assert lighter["low"]["usd"] < full["low"]["usd"]
        key = "audit" if flag == "--no-audit" else "originality_audit"
        assert lighter["scope"][key] is False

    def test_it_names_the_configuration_it_priced(self) -> None:
        estimate = estimate_json()["estimate"]
        assert estimate["backend"] == "claude_cli"
        assert estimate["model"] == "claude-opus-5-5"
        assert estimate["effort"] == "high"
        assert estimate["measured"] is True

    @pytest.mark.parametrize(
        "flags",
        [("--model", "claude-sonnet-5"), ("--effort", "medium")],
        ids=["model", "effort"],
    )
    def test_another_configuration_is_marked_unmeasured(self, flags) -> None:
        estimate = estimate_json(*flags)["estimate"]
        assert estimate["measured"] is False
        assert flags[1] in (estimate["model"], estimate["effort"])

    def test_an_unknown_model_is_refused_as_generate_would(self) -> None:
        result = runner.invoke(app, ["estimate", "--model", "claude-sonnet-45", "--json"])
        assert result.exit_code == 2
        payload = json.loads(result.stdout)
        assert payload["exit_code"] == 2
        assert "never run against" in payload["detail"]
        assert (
            estimate_json("--model", "claude-sonnet-45", "--allow-unknown-model")["estimate"][
                "measured"
            ]
            is False
        )

    @pytest.mark.parametrize("part", ["-1", "4"])
    def test_a_part_that_does_not_exist_is_refused(self, part) -> None:
        """Priced as given, -1 came out as negative chapters."""
        result = runner.invoke(
            app, ["estimate", "--parts", "3", "--through-part", part, "--json"]
        )
        assert result.exit_code == 2
        assert "--through-part" in json.loads(result.stdout)["detail"]

    def test_a_bad_arc_range_is_a_usage_error(self) -> None:
        result = runner.invoke(app, ["estimate", "--arcs", "five", "--json"])
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"] == "UsageError"

    @pytest.mark.parametrize(
        "flags", [("--parts", "abc"), ("--bogus",)], ids=["wrong type", "unknown"]
    )
    def test_a_flag_click_rejects_is_json_too(self, flags) -> None:
        """Rejected before the command body ran, it exited 2 with nothing on
        stdout and a Rich box on stderr."""
        result = runner.invoke(app, ["estimate", "--json", *flags])
        assert result.exit_code == 2
        payload = json.loads(result.stdout)
        assert payload["error"] == "UsageError"
        assert payload["exit_code"] == 2
        assert flags[0] in payload["detail"]

    def test_without_json_click_keeps_its_usage_line(self) -> None:
        result = runner.invoke(app, ["estimate", "--parts", "abc"])
        assert result.exit_code == 2
        assert "Usage:" in result.output

    def test_the_human_rendering_carries_the_same_scope(self) -> None:
        human = " ".join(
            runner.invoke(
                app, ["estimate", "--parts", "3", "--through-part", "1", "--no-audit"]
            ).output.split()
        )
        assert "part 1 of 3 (15 chapters)" in human
        assert "consistency audit" in human
        assert "claude_cli" in human


def dry_run(tmp_path, names, *flags):
    return runner.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            "--dry-run",
            *flags,
        ],
    )


def checkpoint_for(out, premise: str = PREMISE, **fields) -> None:
    """A checkpoint a default `generate` of `premise` would resume, holding
    `fields`: its identity is the run's (`open_checkpoint`)."""
    from mnp_story.cli import _run_shape
    from mnp_story.state import StoryState, fingerprint

    shape = _run_shape(
        duration="3h",
        parts=1,
        chapter_length="12m",
        wpm=150,
        arcs="5-8",
        provider="claude_cli",
        model="",
        effort="",
        through_part=0,
        no_audit=False,
        no_originality_audit=False,
        allow_unknown_model=False,
    )
    StoryState(
        fingerprint=fingerprint(premise, shape.plan, None, shape.arcs),
        premise=premise,
        **fields,
    ).save(out / ".work" / "story_state.json")


class TestTheDryRunAsJson:
    def test_stdout_is_one_object(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["schema_version"] == REPORT_SCHEMA
        assert payload["dry_run"] is True
        assert payload["exit_code"] == 0
        assert not (tmp_path / "out").exists(), "a dry run writes nothing"

    def test_it_is_the_estimate_estimate_would_give(self, tmp_path, names) -> None:
        """One definition of the price-moving options, so one number."""
        flags = (
            "--duration",
            "3h",
            "--parts",
            "3",
            "--through-part",
            "2",
            "--no-audit",
            "--effort",
            "medium",
            "--arcs",
            "6-9",
        )
        payload = json.loads(dry_run(tmp_path, names, *flags, "--json").stdout)
        assert payload["estimate"] == estimate_json(*flags)["estimate"]
        assert payload["plan"] == estimate_json(*flags)["plan"]

    def test_it_carries_the_rest_of_the_preflight(self, tmp_path, names) -> None:
        payload = json.loads(
            dry_run(tmp_path, names, "--parts", "2", "--max-cost", "5", "--json").stdout
        )
        assert payload["ceiling"] == {
            "max_cost": 5.0,
            "projection": "over",
            "compared_with": "high",
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }
        assert payload["writes"][-1].endswith("story.json")
        assert [w.rsplit("out/", 1)[-1] for w in payload["writes"][:-1]] == [
            "part_01/",
            "part_02/",
        ]
        assert payload["repairs"]["max_regenerations"] >= payload["repairs"]["priced_in"]
        assert "premise guard" in payload["checks"]

    def test_it_says_which_files_already_there_it_overwrites(self, tmp_path, names) -> None:
        """The collision guard refuses a finished bundle, not an outline's:
        pointed at the folder an outline was reviewed in, generate writes its
        own blueprint and arc outline over the ones that were read there."""
        out = tmp_path / "out"
        out.mkdir()
        for name in ("story_bible.json", "outline.json", "plan.json"):
            (out / name).write_text("{}", encoding="utf-8")
        payload = json.loads(dry_run(tmp_path, names, "--json").stdout)
        assert payload["replaces"] == [str(out / "story_bible.json"), str(out / "outline.json")]
        human = " ".join(dry_run(tmp_path, names).output.split())
        assert "replaces story_bible.json, outline.json — already there" in human
        assert payload["checkpoint_replaced"] is False
        # A resume's files are its own run's. (A checkpoint this run would
        # resume: one that is not is refused by the pre-flight now, as by
        # the run.)
        checkpoint_for(out)
        resumed = json.loads(dry_run(tmp_path, names, "--resume", "--json").stdout)
        assert resumed["replaces"] == []
        assert resumed["checkpoint_replaced"] is False

    def test_it_says_when_it_would_start_over_on_an_unfinished_run(
        self, tmp_path, names
    ) -> None:
        """A half-finished directory is not a collision: without --resume the
        run starts over and checkpoints over the chapters it held."""
        state = tmp_path / "out" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text("{}", encoding="utf-8")
        payload = json.loads(dry_run(tmp_path, names, "--json").stdout)
        assert payload["replaces"] == [str(state)]
        assert payload["checkpoint_replaced"] is True
        human = " ".join(dry_run(tmp_path, names).output.split())
        assert "replaces .work/story_state.json" in human
        assert "starts over and replaces it. --resume continues it instead" in human

    def test_the_files_it_checks_are_the_files_a_bundle_holds(self, story_bundle) -> None:
        from mnp_story.bundle import BUNDLE_FILES

        assert {p.name for p in story_bundle.iterdir() if p.is_file()} == set(BUNDLE_FILES)

    def test_a_guard_that_did_not_run_is_not_listed_as_passed(self, tmp_path) -> None:
        """Under --no-name-gate the name gate read as checked and passed."""
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--no-name-gate",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert "protected names" not in payload["checks"]
        assert "checkpoint" not in payload["checks"], "nothing to resume"
        assert payload["not_checked"] == ["checkpoint", "protected names"]
        human = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--no-name-gate",
                "--dry-run",
            ],
        )
        assert "not run" in human.output and "protected names" in human.output

    def test_a_failed_check_is_still_json_and_still_non_zero(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names, "--gate-failure", "bogus", "--json")
        assert result.exit_code == 2
        payload = json.loads(result.stdout)
        assert payload["error"] == "UsageError"
        assert payload["exit_code"] == 2

    def test_the_premise_guard_failure_is_json(self, tmp_path) -> None:
        guarded = tmp_path / "guarded.txt"
        guarded.write_text("title: Some Published Series\n", encoding="utf-8")
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                "a recap of a popular published series",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(guarded),
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2
        assert json.loads(result.stdout)["exit_code"] == 2

    def test_json_without_a_dry_run_is_refused(self, tmp_path, names) -> None:
        """A real run's machine-readable form is the event stream."""
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--json",
            ],
        )
        assert result.exit_code == 2
        assert "--log-json" in json.loads(result.stdout)["detail"]

    def test_the_human_dry_run_names_the_checks_and_the_backend(self, tmp_path, names) -> None:
        text = " ".join(dry_run(tmp_path, names).output.split())
        assert "premise guard: passed" in text
        assert "claude_cli" in text

    def test_the_confirmation_quotes_the_end_the_payload_names(
        self, tmp_path, names, monkeypatch
    ) -> None:
        from mnp_core.infra.errors import ConfigError
        from mnp_story.runner import StoryRunner

        def stop(self, *a, **k):
            raise ConfigError("stopped before any paid call")

        monkeypatch.setattr(StoryRunner, "run", stop)
        high = estimate_json("--duration", "3h")["estimate"]["high"]
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--duration",
                "3h",
            ],
        )
        assert f"About to spend roughly ${high['usd']:.0f}" in result.output


# ---------------------------------------------------------------------------
# --resume with nothing to resume
# ---------------------------------------------------------------------------


class TestResumeNeedsACheckpoint:
    """A resume skips the cost prompt because its spend was agreed when the
    run began. With no checkpoint there is no such run, and a mistyped -o
    bought a whole new story unasked."""

    def _resume(self, tmp_path, names, monkeypatch, *extra):
        from mnp_story.runner import StoryRunner

        started: list = []
        monkeypatch.setattr(
            StoryRunner, "run", lambda self, *a, **k: started.append(1) or 1 / 0
        )
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "typo"),
                "--protected-names",
                names,
                "--resume",
                *extra,
            ],
        )
        return result, started

    def test_it_is_refused_and_nothing_starts(self, tmp_path, names, monkeypatch) -> None:
        result, started = self._resume(tmp_path, names, monkeypatch)
        assert result.exit_code == 2
        assert "no checkpoint" in result.output
        assert "story_state.json" in result.output
        assert not started

    def test_the_dry_run_refuses_it_too(self, tmp_path, names, monkeypatch) -> None:
        result, _ = self._resume(tmp_path, names, monkeypatch, "--dry-run")
        assert result.exit_code == 2
        assert "no checkpoint" in result.output

    def test_a_real_checkpoint_passes_the_guard(self, tmp_path, names) -> None:
        # A checkpoint of this run: one that is not — `{}` once passed here —
        # is refused by the pre-flight now, as the run refuses it.
        checkpoint_for(tmp_path / "typo")
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "typo"),
                "--protected-names",
                names,
                "--resume",
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output
        assert "continues the checkpoint" in result.output

    def test_the_pre_flight_says_what_the_checkpoint_has_spent(self, tmp_path, names) -> None:
        """A resume's ceiling counts the checkpoint's spend, so a resume at the
        ceiling a run stopped at would stop before its first chapter — said
        by the free pre-flight, in both renderings, rather than found out."""
        checkpoint_for(tmp_path / "typo", costs={"total_usd": 5.03, "calls": 30})
        args = [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "typo"),
            "--protected-names",
            names,
            "--resume",
            "--dry-run",
            "--max-cost",
            "5",
        ]
        body = json.loads(runner.invoke(app, [*args, "--json"]).stdout)
        held = body["checkpoint"]
        assert {k: held[k] for k in ("chapters_written", "spent_usd", "calls")} == {
            "chapters_written": 0,
            "spent_usd": 5.03,
            "calls": 30,
        }
        assert body["ceiling"]["spent_usd"] == 5.03
        assert body["ceiling"]["projection"] == "over"
        human = " ".join(runner.invoke(app, args).output.split())
        assert "$5.03 spent, which the ceiling counts" in human
        assert "already spent" in human and "Raise --max-cost" in human

    def test_a_new_run_has_no_checkpoint_to_count(self, tmp_path, names) -> None:
        body = json.loads(
            runner.invoke(
                app,
                [
                    "generate",
                    "-p",
                    PREMISE,
                    "-o",
                    str(tmp_path / "new"),
                    "--protected-names",
                    names,
                    "--dry-run",
                    "--json",
                ],
            ).stdout
        )
        assert body["checkpoint"] is None
        assert body["ceiling"]["spent_usd"] == 0.0


# ---------------------------------------------------------------------------
# --log-json: stderr is JSON to the last line
# ---------------------------------------------------------------------------


class TestTheStreamStaysJson:
    def test_a_usage_error_is_a_run_error_record(self, tmp_path, names) -> None:
        """The reproduction: `--gate-failure bogus --log-json` ended in Rich."""
        result = dry_run(tmp_path, names, "--gate-failure", "bogus", "--log-json")
        assert result.exit_code == 2
        [error] = events(result, "run.error")
        assert error["exit_code"] == 2
        assert "--gate-failure" in error["detail"]
        assert error["command"] == "generate"

    def test_a_missing_premise_before_run_start_is_recorded(self) -> None:
        result = runner.invoke(app, ["generate", "--log-json"])
        assert result.exit_code == 2
        assert events(result, "run.error"), "a supervisor needs a record of it"

    def test_a_flag_click_rejects_is_a_run_error_record(self, tmp_path) -> None:
        """It was a Rich box, the one line a stream parser could not read."""
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--log-json",
                "--max-cost",
                "abc",
            ],
        )
        assert result.exit_code == 2
        [error] = events(result, "run.error")
        assert error["command"] == "generate"
        assert error["error"] == "UsageError"
        assert "--max-cost" in error["detail"]
        lines(result.stderr)  # every line parses, or this raises

    def test_a_failed_run_emits_one_run_error_with_its_spend(
        self, tmp_path, names, monkeypatch
    ) -> None:
        from mnp_core.infra.errors import ProviderServerError
        from mnp_story.runner import StoryRunner

        def dies(self, *a, **k):
            self.costs.add(Usage(cost_usd=1.37, model="m"), stage="chapter")
            raise ProviderServerError("529 overloaded")

        monkeypatch.setattr(StoryRunner, "run", dies)
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--yes",
                "--log-json",
            ],
        )
        assert result.exit_code == 4
        [error] = events(result, "run.error")
        assert error["spent_usd"] == pytest.approx(1.37)
        assert error["error"] == "ProviderServerError"

    def test_the_closing_verdict_line_is_json_too(self, capsys) -> None:
        """The exit-11 explanation was the last Rich line on a JSON stream."""
        from mnp_story.cli import _begin, _say_error

        _begin("generate", log_json=True)
        capsys.readouterr()
        _say_error("[bold red]x[/]", "StoryStructureError: gates", exit_code=11)
        [record] = lines(capsys.readouterr().err)
        assert record["exit_code"] == 11
        assert record["level"] == "ERROR"


# ---------------------------------------------------------------------------
# outline: --json and --log-json
# ---------------------------------------------------------------------------


@pytest.fixture
def outline_provider(monkeypatch):
    from tests.test_bible import AUDIT_CLEAN, bible_payload
    from tests.test_outline import outline_payload

    provider = Queued(bible_payload(), AUDIT_CLEAN, outline_payload())
    inject(monkeypatch, provider)
    return provider


def outline(tmp_path, *flags):
    # `--yes`: a paid command with no terminal spends nothing without it.
    return runner.invoke(
        app,
        [
            "outline",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "o"),
            "--no-name-gate",
            "--arcs",
            "4-4",
            "--yes",
            *flags,
        ],
    )


class TestOutlineMachineOutput:
    def test_json_carries_what_the_review_prints(self, tmp_path, outline_provider) -> None:
        result = outline(tmp_path, "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["schema_version"] == REPORT_SCHEMA
        assert payload["bible"]["title"]
        assert payload["bible"]["originality"]["overlap_type"] == "tropes_only"
        assert [a["arc_id"] for a in payload["outline"]["arcs"]] == [
            "arc_1",
            "arc_2",
            "arc_3",
            "arc_4",
        ]
        assert payload["outline"]["threads"][0]["must_close_by_arc"] == 4
        assert payload["calls"] == 3
        assert payload["spent_usd"] == pytest.approx(0.03)
        assert (tmp_path / "o" / "outline.json").is_file()

    def test_plan_json_says_how_many_parts_its_figures_are_one_of(
        self, tmp_path, monkeypatch
    ) -> None:
        """Every figure in `plan.json` is one part's; without the count a
        reader could not tell a one-hour story from one hour of three."""
        from tests.test_bible import AUDIT_CLEAN, bible_payload
        from tests.test_outline import outline_payload, thread

        # A thread for each part: an earlier part that closes nothing is refused.
        payload = outline_payload(threads=[thread("first", 1, 2), thread("second", 1, 4)])
        inject(monkeypatch, Queued(bible_payload(), AUDIT_CLEAN, payload))
        result = outline(tmp_path, "--duration", "90m", "--parts", "2")
        assert result.exit_code == 0, result.output
        plan = json.loads((tmp_path / "o" / "plan.json").read_text(encoding="utf-8"))
        assert plan["parts"] == 2
        assert plan["story_chapter_count"] == plan["chapter_count"] * 2
        assert plan["costs"]["total_usd"] == pytest.approx(0.03)

    def test_the_event_stream_brackets_the_run(self, tmp_path, outline_provider) -> None:
        result = outline(tmp_path, "--log-json")
        assert result.exit_code == 0, result.output
        stream = lines(result.stderr)
        kinds = [e.get("event") for e in stream if e.get("event")]
        assert kinds[0] == "run.start"
        assert kinds[-1] == "run.finish"
        assert [e["stage"] for e in stream if e.get("event") == "progress"] == [
            "bible",
            "outline",
        ]
        finish = stream[-1]
        assert finish["exit_code"] == 0
        assert finish["command"] == "outline"
        assert finish["spent_usd"] == pytest.approx(0.03)

    def test_a_ceiling_stop_keeps_the_blueprint_and_says_so(
        self, tmp_path, outline_provider
    ) -> None:
        result = outline(tmp_path, "--max-cost", "0.015", "--log-json")
        assert result.exit_code == 9
        [error] = events(result, "run.error")
        assert error["error"] == "BudgetExceededError"
        assert error["spent_usd"] == pytest.approx(0.02)
        assert (tmp_path / "o" / "story_bible.json").is_file(), "it was paid for"
        assert outline_provider.calls == 2, "the outline call was not bought"


# ---------------------------------------------------------------------------
# audit: --json, --log-json, and a ceiling that is enforced
# ---------------------------------------------------------------------------

CLEAN = {"contradictions": [], "continuity_warnings": ["a wound stops being mentioned"]}
DIRTY = {
    "contradictions": [
        {
            "severity": "major",
            "scene_id": "0002",
            "claim": "A dead character speaks",
            "conflicts_with": "They died last chapter",
            "suggested_fix": "Use someone alive",
        }
    ],
    "continuity_warnings": [],
}


def audit(bundle, *flags):
    # `--yes`: a paid command with no terminal spends nothing without it.
    return runner.invoke(app, ["audit", str(bundle), "--yes", *flags])


class TestAuditMachineOutput:
    def test_json_reports_every_chapter(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = audit(story_bundle, "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "clean"
        assert [c["chapter_id"] for c in payload["chapters"]] == ["ch_01", "ch_02"]
        assert payload["chapters"][0]["warnings"] == ["a wound stops being mentioned"]
        assert payload["exit_code"] == 0

    def test_a_contradiction_is_in_the_payload_before_exit_11(
        self, story_bundle, monkeypatch
    ) -> None:
        inject(monkeypatch, Queued(DIRTY))
        result = audit(story_bundle, "--json")
        assert result.exit_code == 11
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "contradictions"
        assert payload["chapters"][0]["contradictions"][0]["claim"] == (
            "A dead character speaks"
        )

    def test_the_event_stream(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = audit(story_bundle, "--log-json")
        stream = lines(result.stderr)
        bracket = ("run.start", "run.finish")
        assert [e["event"] for e in stream if e.get("event") in bracket] == list(bracket)
        progress = [e["detail"] for e in stream if e.get("event") == "progress"]
        assert [d.split(":")[0] for d in progress] == ["ch_01", "ch_02"]


class TestAuditHonoursTheCeiling:
    """`--max-cost` was built into a tracker and never consulted."""

    def test_it_stops_between_chapters_and_keeps_what_it_bought(
        self, story_bundle, monkeypatch
    ) -> None:
        provider = Queued(CLEAN, cost=0.34)
        inject(monkeypatch, provider)
        result = audit(story_bundle, "--max-cost", "0.1", "--json")
        assert result.exit_code == 9
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "incomplete"
        assert [c["chapter_id"] for c in payload["chapters"]] == ["ch_01"]
        assert payload["not_audited"] == ["ch_02"]
        assert provider.calls == 1

    def test_a_contradiction_found_outranks_the_stop(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(DIRTY, cost=0.34))
        assert audit(story_bundle, "--max-cost", "0.1").exit_code == 11

    def test_the_human_report_says_what_was_not_read(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN, cost=0.34))
        text = " ".join(audit(story_bundle, "--max-cost", "0.1").output.split())
        assert "not audited: ch_02" in text
        assert "--chapters ch_02" in text

    def test_the_library_records_it_rather_than_raising(self, story_bundle) -> None:
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.retry import RetryConfig
        from mnp_story.recheck import audit_bundle

        outcome = audit_bundle(
            story_bundle,
            provider=Queued(CLEAN, cost=0.34),
            model="m",
            costs=CostTracker(max_usd=0.1),
            retry=RetryConfig(max_attempts=1),
        )
        assert list(outcome.reports) == ["ch_01"]
        assert outcome.not_audited == ["ch_02"]
        assert outcome.stopped_by_ceiling


# ---------------------------------------------------------------------------
# What a finished run reports about the ceiling and about unknown spend
# ---------------------------------------------------------------------------


def _finished_result(skipped: list[str], *, earlier: list[str] = ()):
    """Just enough of a StoryResult for the CLI's report and event.

    `earlier` are skips restored from the checkpoint, not made by this call.
    """
    return SimpleNamespace(
        bible=SimpleNamespace(title="The Test Title"),
        outline=SimpleNamespace(arcs=[1, 2]),
        chapters=[1, 2],
        total_words=3600,
        parts=[],
        pending_parts=[],
        is_multipart=False,
        gate_verdict="pass_with_warnings",
        contradictions_fixed=0,
        regenerations=0,
        warnings=[],
        skipped_repairs=[*earlier, *skipped],
        skipped_this_run=skipped,
        force_cleanup=None,
        ledger=SimpleNamespace(appearances={}),
        cast_demotions=[],
        cast_promotions=[],
        gate_stop=None,
        compactions=0,
        compactions_total=0,
        reconciliation=None,
    )


class TestTheRunReportsItsCeiling:
    """The gate rounds stop at `--max-cost` instead of raising, so the only
    trace was one warning among many — easily the ninth, and not shown."""

    def _generate(self, tmp_path, names, monkeypatch, result):
        from mnp_story.runner import StoryRunner

        monkeypatch.setattr(StoryRunner, "run", lambda self, *a, **k: result)
        monkeypatch.setattr("mnp_story.cli.write_story", lambda *a, **k: [])
        return runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--yes",
                "--log-json",
            ],
        )

    def test_it_is_in_run_finish_and_on_screen(self, tmp_path, names, monkeypatch) -> None:
        from mnp_story.runner import CEILING_REASON

        skipped = [f"gate: ch_02: {CEILING_REASON}"]
        result = self._generate(tmp_path, names, monkeypatch, _finished_result(skipped))
        assert result.exit_code == 0, result.output
        [finish] = events(result, "run.finish")
        assert finish["ceiling_reached"] is True
        assert finish["skipped_repairs"] == skipped
        assert "ceiling stopped the gate rounds" in " ".join(result.stdout.split())

    def test_an_earlier_calls_stop_is_not_this_ones(self, tmp_path, names, monkeypatch) -> None:
        """Read from the checkpoint's skips, a resume that finished well under
        a raised ceiling said the ceiling had stopped it."""
        from mnp_story.runner import CEILING_REASON

        earlier = [f"gate: ch_02: {CEILING_REASON}"]
        result = self._generate(
            tmp_path, names, monkeypatch, _finished_result([], earlier=earlier)
        )
        assert result.exit_code == 0, result.output
        [finish] = events(result, "run.finish")
        assert finish["ceiling_reached"] is False
        assert finish["skipped_repairs"] == earlier, "the report still lists it"
        assert "ceiling stopped" not in " ".join(result.stdout.split())


class TestTheRunReportsCompactionAndReconciliation:
    """PRD 6.6 and 6.9: both renderings carry them (PRD 12.7 item 15)."""

    def test_in_run_finish_and_on_screen(self, tmp_path, names, monkeypatch) -> None:
        result = _finished_result([])
        result.compactions, result.compactions_total = 2, 3
        result.reconciliation = {
            "arcs": ["arc_2"],
            "not_reconciled": [{"arc_id": "arc_3", "reason": "the ceiling"}],
            "rewritten": ["ch_02"],
            "unresolved": [],
        }
        ran = TestTheRunReportsItsCeiling()._generate(tmp_path, names, monkeypatch, result)
        assert ran.exit_code == 0, ran.output
        [finish] = events(ran, "run.finish")
        assert finish["compactions"] == 2
        assert finish["reconciliation"] == result.reconciliation
        screen = " ".join(ran.stdout.split())
        assert "compacted 2 time(s) this run" in screen and "(3 in all)" in screen
        assert "1 arc(s) checked against the arcs before them" in screen
        assert "1 chapter(s) rewritten" in screen
        assert "arc_3 not checked: the ceiling" in screen

    def test_a_sequential_run_says_nothing_of_reconciliation(
        self, tmp_path, names, monkeypatch
    ) -> None:
        ran = TestTheRunReportsItsCeiling()._generate(
            tmp_path, names, monkeypatch, _finished_result([])
        )
        [finish] = events(ran, "run.finish")
        assert finish["reconciliation"] is None and finish["compactions"] == 0
        assert "reconcile" not in ran.stdout


def test_the_bundle_is_handed_the_runs_spend(tmp_path, names, monkeypatch) -> None:
    """The writer records the story's spend, so it needs the tracker — the one
    a resume has already folded the checkpoint's spend into."""
    from mnp_core.infra.costs import CostTracker
    from mnp_story.runner import StoryRunner

    seen = {}
    monkeypatch.setattr(StoryRunner, "run", lambda self, *a, **k: _finished_result([]))

    def capture(*args, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr("mnp_story.cli.write_story", capture)
    result = runner.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert isinstance(seen.get("costs"), CostTracker)


def test_unknown_spend_is_admitted_not_hidden() -> None:
    from mnp_core.infra.costs import CostTracker
    from mnp_story.cli import _spend, _spend_line

    costs = CostTracker()
    costs.add(Usage(cost_usd=1.0, model="m"))
    costs.add_failure(None, stage="chapter")
    assert _spend_line(costs) == "$1.00 over 2 calls (1 of unknown cost)"
    assert _spend(costs)["unknown_cost_calls"] == 1
