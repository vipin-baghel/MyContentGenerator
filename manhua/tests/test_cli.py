"""CLI smoke tests.

These exist because the suite once passed with a syntax error sitting in
`cli.py`: nothing imported it. A module no test touches is a module that can
be broken without anyone noticing until a real run fails minutes in.

No API calls — only the commands that are documented as making none.
"""

from __future__ import annotations

import json
import logging

import pytest
from typer.testing import CliRunner

from mnp_story.cli import app

runner = CliRunner()


def test_module_imports() -> None:
    """The check the suite was missing entirely."""
    import mnp_story.cli  # noqa: F401


COMMANDS = ("estimate", "outline", "generate", "validate", "audit", "show", "schema")


def test_help_lists_every_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.output


@pytest.mark.parametrize("command", COMMANDS)
def test_each_command_has_help(command: str) -> None:
    result = runner.invoke(app, [command, "--help"])
    assert result.exit_code == 0


class TestEstimate:
    """Documented as making no API calls, so it is safe to invoke directly."""

    def test_reports_the_plan(self) -> None:
        result = runner.invoke(app, ["estimate", "--duration", "3h"])
        assert result.exit_code == 0
        assert "chapters" in result.output
        assert "15" in result.output

    def test_shows_the_assembly_overhead(self) -> None:
        """The figure that was once wrong by five minutes and the wrong sign."""
        result = runner.invoke(app, ["estimate", "--duration", "3h"])
        assert "overhead" in result.output
        assert "+" in result.output, "overhead is positive at defaults"

    def test_rejects_an_unparseable_duration(self) -> None:
        result = runner.invoke(app, ["estimate", "--duration", "soon"])
        assert result.exit_code != 0


class TestArgumentGuards:
    """Failures that must happen before anything is spent."""

    def test_generate_without_a_premise_exits_early(self) -> None:
        result = runner.invoke(app, ["generate"])
        assert result.exit_code == 2
        assert "premise" in result.output

    def test_outline_without_a_premise_exits_early(self) -> None:
        result = runner.invoke(app, ["outline"])
        assert result.exit_code == 2

    def test_resume_without_an_output_directory_is_refused(self) -> None:
        """Without --output the bundle path is timestamped.

        A second invocation would look in a directory the first never wrote
        to, find no checkpoint, and silently start the whole run again — two
        hours and eleven dollars to discover a missing flag.
        """
        result = runner.invoke(
            app, ["generate", "--premise", "a courier of borrowed time", "--resume"]
        )
        assert result.exit_code == 2
        assert "--output" in result.output

    def test_a_finished_bundle_is_not_overwritten(self, tmp_path) -> None:
        """Hours of work and real money, and no undo."""
        bundle = tmp_path / "done"
        bundle.mkdir()
        (bundle / "script.json").write_text("{}", encoding="utf-8")
        result = runner.invoke(app, ["generate", "--premise", "a courier", "-o", str(bundle)])
        assert result.exit_code == 2
        assert "already holds a finished bundle" in result.output

    def test_a_half_finished_directory_is_not_a_collision(self, tmp_path) -> None:
        """An interrupted run leaves no script.json; that is what --resume is for."""
        bundle = tmp_path / "partial"
        (bundle / ".work").mkdir(parents=True)
        (bundle / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        result = runner.invoke(
            app,
            [
                "generate",
                "--premise",
                "a courier",
                "-o",
                str(bundle),
                "--protected-names",
                str(tmp_path / "nope.txt"),
            ],
        )
        # Fails on the missing names file, which is the *next* guard — proof
        # the collision check let it through.
        assert "already holds a finished bundle" not in result.output

    def test_effort_on_a_backend_that_would_ignore_it_is_refused(self, monkeypatch) -> None:
        """Silently ignoring it would report a run as pinned when it was not.

        Exercised on a registered stand-in: every real backend takes an effort.
        """
        from mnp_core.infra.errors import ConfigError
        from mnp_story.cli import _backend
        from mnp_story.providers.llm import base

        monkeypatch.setitem(base._REGISTRY, "elsewhere", lambda **kw: object())
        with pytest.raises(ConfigError, match="--effort applies to the anthropic, antigr"):
            _backend("elsewhere", timeout=10, effort="medium")

    def test_an_effort_typo_is_refused_without_building_a_provider(self) -> None:
        result = runner.invoke(app, ["estimate", "--effort", "hihg"])
        assert result.exit_code == 2
        assert "effort must be one of" in result.output

    def test_effort_defaults_to_high_on_every_backend_that_takes_it(self) -> None:
        """Pinned: unset, the CLI would inherit the operator's own setting, and
        the Claude API would run Opus 5.5 at its own default, `medium`."""
        from mnp_story.cli import _effort_for

        assert _effort_for("claude_cli", "") == "high"
        assert _effort_for("claude_cli", "medium") == "medium"
        assert _effort_for("anthropic", "") == "high"
        assert _effort_for("anthropic", "xhigh") == "xhigh"
        assert _effort_for("elsewhere", "") == ""

    def test_missing_protected_names_file_is_a_config_error(self, tmp_path) -> None:
        result = runner.invoke(
            app,
            [
                "generate",
                "--premise",
                "a courier who trades memories for speed",
                "--protected-names",
                str(tmp_path / "nope.txt"),
            ],
        )
        assert result.exit_code == 2
        assert "not found" in result.output

    def test_the_escape_hatch_the_error_names_actually_exists(self, tmp_path) -> None:
        """The message used to point at a config key that is not wired up.

        An empty protected-names list stops a run, and an operator who reads
        the error has to be able to act on it.

        The empty list is written here rather than relying on the shipped one.
        An earlier version of this test read the packaged file, which is empty
        by default — populating it for a real run turned this assertion into a
        `generate` that ran off the end of the guards and billed real calls
        from inside pytest.
        """
        empty = tmp_path / "empty_names.txt"
        empty.write_text("# no entries\n", encoding="utf-8")

        refused = runner.invoke(
            app,
            ["generate", "-p", "a courier of borrowed time", "--protected-names", str(empty)],
        )
        assert refused.exit_code == 2
        assert "--no-name-gate" in refused.output

        allowed = runner.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "--protected-names",
                str(empty),
                "--no-name-gate",
                "--provider",
                "nonsense",
            ],
        )
        assert "contains no entries" not in allowed.output


class TestPartsReachBothCommands:
    """`--parts` has to be reviewable, not just runnable.

    It landed on `generate` first and not on `outline`, which is backwards:
    the review gate matters more at three parts, where the prose bill is
    roughly $34 rather than $12.
    """

    @pytest.mark.parametrize("command", ["outline", "generate"])
    def test_parts_is_offered(self, command: str) -> None:
        result = runner.invoke(app, [command, "--help"])
        assert "--parts" in result.output

    @pytest.mark.parametrize("command", ["outline", "generate"])
    def test_duration_is_documented_as_per_part(self, command: str) -> None:
        result = runner.invoke(app, [command, "--help"])
        assert "ONE part" in result.output

    def test_the_plan_line_shows_the_whole_story(self) -> None:
        from mnp_story.cli import _plan_line
        from mnp_story.duration import plan_duration

        line = _plan_line(plan_duration(10800, parts=3))
        assert "3 parts" in line
        assert "45 chapters" in line, "the whole story, not one part"
        assert "9h" in line

    def test_a_single_part_plan_line_is_unchanged(self) -> None:
        from mnp_story.cli import _plan_line
        from mnp_story.duration import plan_duration

        line = _plan_line(plan_duration(10800))
        assert "parts" not in line
        assert line.startswith("15 chapters")


class TestTheRemainingFlags:
    """The last of the PRD 11.2 surface."""

    def _names(self, tmp_path):
        p = tmp_path / "names.txt"
        p.write_text("title: Some Published Series\n", encoding="utf-8")
        return str(p)

    def _dry(self, tmp_path, *extra):
        return runner.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                self._names(tmp_path),
                "--dry-run",
                *extra,
            ],
        )

    @pytest.mark.parametrize(
        "flag",
        [
            "--max-principal",
            "--allow-unknown-model",
            "--chapter-workers",
            "--yes",
            "--log-json",
        ],
    )
    def test_the_flag_exists(self, flag: str) -> None:
        assert flag in runner.invoke(app, ["generate", "--help"]).output

    def test_the_dry_run_refuses_a_premise_too_long_to_ship(self, tmp_path) -> None:
        """Reproduced: 576 characters from --premise-file exited 0 here."""
        premise = tmp_path / "premise.txt"
        premise.write_text("a courier of borrowed time " * 22, encoding="utf-8")
        result = runner.invoke(
            app,
            [
                "generate",
                "--premise-file",
                str(premise),
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                self._names(tmp_path),
                "--dry-run",
            ],
        )
        assert result.exit_code != 0
        assert "at most 500" in result.output

    def test_an_unknown_model_is_refused(self, tmp_path) -> None:
        """A typo is not rejected by the provider — it is answered badly."""
        result = self._dry(tmp_path, "--model", "claude-sonnet-45")
        assert result.exit_code == 2
        assert "never run against" in result.output

    def test_an_unknown_model_can_be_allowed(self, tmp_path) -> None:
        result = self._dry(tmp_path, "--model", "claude-sonnet-45", "--allow-unknown-model")
        assert result.exit_code == 0, result.output

    def test_a_known_model_passes_without_the_flag(self, tmp_path) -> None:
        assert self._dry(tmp_path, "--model", "claude-opus-5").exit_code == 0

    def test_max_principal_reaches_the_cast_gate(self, tmp_path) -> None:
        from tests.conftest import make_script

        from mnp_story.gates import GateConfig, gate_cast_discipline

        script = make_script()
        assert gate_cast_discipline(script, GateConfig(max_principal=5)).passed
        assert not gate_cast_discipline(script, GateConfig(max_principal=0)).passed

    def test_log_json_emits_one_object_per_line(self) -> None:
        import io
        import json as jsonlib

        from mnp_core.infra.logs import JsonFormatter

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("mnp_test_json")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False

        logger.info("chapter done", extra={"chapter_id": "ch_03", "usd": 1.26})
        line = stream.getvalue().strip()
        payload = jsonlib.loads(line)
        assert "\n" not in line
        assert payload["message"] == "chapter done"
        assert payload["chapter_id"] == "ch_03"
        assert payload["level"] == "INFO"

    def test_json_logging_survives_an_unserialisable_extra(self) -> None:
        """A logging call must never be the thing that fails a run."""
        import io
        import json as jsonlib

        from mnp_core.infra.logs import JsonFormatter

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("mnp_test_json_odd")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False

        logger.info("odd", extra={"thing": object()})
        assert jsonlib.loads(stream.getvalue().strip())["thing"]


class TestShow:
    def test_missing_bundle_is_reported_not_traced(self, tmp_path) -> None:
        result = runner.invoke(app, ["show", str(tmp_path / "absent")])
        assert result.exit_code == 2
        assert "Traceback" not in result.output

    def test_an_unknown_what_is_refused_rather_than_guessed(self, tmp_path) -> None:
        """It used to fall through to the outline branch, so `--what cst`
        read a different file and reported that one as missing."""
        result = runner.invoke(app, ["show", str(tmp_path), "--what", "cst"])
        assert result.exit_code == 2
        assert "bible, cast, outline, threads" in result.output


# ---------------------------------------------------------------------------
# PRD 12.7 — what a supervising process has to be able to read.
#
# The web module drives these commands as subprocesses and sees only what
# they print, so each of these is a contract rather than a convenience. The
# test that matters in every case is `json.loads` on stdout: a payload that
# needs de-Rich-ing first is not machine-readable, however close it looks.
# ---------------------------------------------------------------------------


def parsed(result):
    __tracebackhide__ = True
    assert result.exit_code in (0, 11), result.output
    return json.loads(result.stdout)


class TestEstimateJson:
    def test_stdout_is_json_and_nothing_else(self) -> None:
        from mnp_story.cli import REPORT_SCHEMA

        payload = parsed(runner.invoke(app, ["estimate", "--duration", "2h", "--json"]))
        assert payload["schema_version"] == REPORT_SCHEMA

    def test_it_carries_the_plan_and_the_price(self) -> None:
        """Both, because the new-story form shows them together."""
        payload = parsed(runner.invoke(app, ["estimate", "--duration", "2h", "--json"]))
        assert payload["plan"]["chapter_count"] > 0
        for end in ("low", "high"):
            assert payload["estimate"][end]["usd"] > 0
            assert payload["estimate"][end]["calls"] > 0

    def test_whole_story_totals_are_present_for_one_part(self) -> None:
        """So a consumer reads one field instead of branching on part count."""
        single = parsed(runner.invoke(app, ["estimate", "--duration", "1h", "--json"]))
        assert single["plan"]["parts"] == 1
        assert single["plan"]["story_chapter_count"] == single["plan"]["chapter_count"]

    def test_parts_multiply_the_story_not_the_part(self) -> None:
        two = parsed(
            runner.invoke(app, ["estimate", "--duration", "1h", "--parts", "2", "--json"])
        )
        assert two["plan"]["story_chapter_count"] == 2 * two["plan"]["chapter_count"]

    def test_the_numbers_match_the_human_output(self) -> None:
        """Two renderings of one estimate must not quote different prices."""
        payload = parsed(runner.invoke(app, ["estimate", "--duration", "2h", "--json"]))
        human = runner.invoke(app, ["estimate", "--duration", "2h"])
        assert f"${payload['estimate']['low']['usd']:.0f}" in human.output

    def test_it_says_whether_the_figures_were_measured(self) -> None:
        """A cost shown to a person should say when it is extrapolated."""
        payload = parsed(runner.invoke(app, ["estimate", "--duration", "2h", "--json"]))
        assert isinstance(payload["estimate"]["measured"], bool)


class TestValidateJson:
    def test_stdout_is_json_and_nothing_else(self, story_bundle) -> None:
        from mnp_story.cli import REPORT_SCHEMA

        payload = parsed(
            runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
        )
        assert payload["schema_version"] == REPORT_SCHEMA
        assert payload["dry_run"] is True

    def test_every_gate_is_reported_not_only_the_failures(self, story_bundle) -> None:
        """The screen shows what was checked, not just what broke."""
        payload = parsed(
            runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
        )
        gates = payload["bundles"][0]["gates"]
        assert len(gates) > 1
        assert all({"name", "passed", "severity", "findings"} <= set(g) for g in gates)

    def test_a_gate_that_could_not_run_is_its_own_category(self, story_bundle) -> None:
        """Neither a pass nor a failure; flattening it overstates the check."""
        payload = parsed(
            runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
        )
        assert "not_checked" in payload["bundles"][0]

    def test_the_exit_code_is_in_the_payload(self, story_bundle) -> None:
        """So a consumer never maps a verdict back onto one itself."""
        payload = parsed(
            runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
        )
        assert payload["exit_code"] == 0
        assert payload["verdict"] in ("pass", "pass_with_warnings")

    def test_a_failure_still_prints_the_payload_before_exiting(self, story_bundle) -> None:
        """Exiting 11 with nothing on stdout would tell the caller nothing.

        `--strict` is the cheap way to force a real failure: it promotes the
        soft gates, and the fixture's stub prose is uniform enough to trip
        them. The point under test is the ordering, not the gate.
        """
        result = runner.invoke(
            app, ["validate", str(story_bundle), "--dry-run", "--strict", "--json"]
        )
        assert result.exit_code == 11, result.output
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "fail"
        assert payload["exit_code"] == 11
        assert [g["name"] for g in payload["bundles"][0]["gates"] if not g["passed"]]

    def test_content_change_detection_comes_through(self, story_bundle) -> None:
        """Which scenes went stale is what drives a re-render, and a cost."""
        payload = parsed(
            runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
        )
        content = payload["bundles"][0]["content"]
        # Grown on purpose (story-bundle-21, -25): which half of each changed
        # scene is stale, and the scenes added and removed.
        assert set(content) == {
            "unchanged",
            "changed_scenes",
            "changed_variants",
            "style_changed",
            "changed_audio",
            "changed_images",
            "hashes_split",
            "added_scenes",
            "removed_scenes",
        }


class TestShowJson:
    def test_the_cast_is_a_list_of_objects(self, story_bundle) -> None:
        payload = parsed(
            runner.invoke(app, ["show", str(story_bundle), "--what", "cast", "--json"])
        )
        assert payload["cast"]
        assert {"character_id", "name", "appearance"} <= set(payload["cast"][0])

    def test_threads_carry_their_deadline(self, story_bundle) -> None:
        """`must_close_by_arc` is what makes a thread list actionable."""
        payload = parsed(
            runner.invoke(app, ["show", str(story_bundle), "--what", "threads", "--json"])
        )
        assert "must_close_by_arc" in payload["threads"][0]

    def test_the_bible_is_the_stored_model(self, story_bundle) -> None:
        payload = parsed(runner.invoke(app, ["show", str(story_bundle), "--json"]))
        assert payload["bible"]["title"]
        assert payload["bible"]["characters"]

    def test_the_outline_is_the_stored_model(self, story_bundle) -> None:
        payload = parsed(
            runner.invoke(app, ["show", str(story_bundle), "--what", "outline", "--json"])
        )
        assert payload["outline"]["arcs"]

    @pytest.mark.parametrize("what", ["bible", "cast", "outline", "threads"])
    def test_every_view_carries_the_report_version(self, story_bundle, what) -> None:
        """The outline carried none, and the bible's was its model's own —
        which would have moved the day the model did."""
        from mnp_story.cli import REPORT_SCHEMA

        payload = parsed(
            runner.invoke(app, ["show", str(story_bundle), "--what", what, "--json"])
        )
        assert payload["schema_version"] == REPORT_SCHEMA
        assert set(payload) == {"schema_version", what}

    def test_a_missing_file_is_a_json_error_under_json(self, tmp_path) -> None:
        result = runner.invoke(app, ["show", str(tmp_path), "--json"])
        assert result.exit_code == 2
        payload = json.loads(result.stdout)
        assert payload["exit_code"] == 2
        assert "story_bible.json" in payload["detail"]

    @pytest.mark.parametrize(
        ("what", "name"), [("cast", "story_bible.json"), ("threads", "outline.json")]
    )
    def test_a_file_that_will_not_parse_is_a_json_error(self, story_bundle, what, name) -> None:
        """A hand edit gone wrong was a traceback and an empty stdout, so the
        web module's Story screen got no answer at all (PRD 12.7 item 6)."""
        (story_bundle / name).write_text("{not json", encoding="utf-8")
        result = runner.invoke(app, ["show", str(story_bundle), "--what", what, "--json"])
        assert result.exit_code == 12
        payload = json.loads(result.stdout)
        assert payload["error"] == "BundleError"
        assert name in payload["detail"]


@pytest.fixture
def stream(capsys):
    """Read back what a supervising process would actually receive.

    Deliberately not `caplog`: `_setup_logging` calls `basicConfig(force=True)`,
    which removes pytest's capture handler, so the records never reach it.
    Reading stderr is also the more honest test — the contract is a stream of
    newline-delimited JSON on a pipe, not a list of `LogRecord` objects, and
    a formatter that emitted something unparseable would pass the other one.
    """

    def read(as_json: bool, *calls: tuple[str, str], costs=None) -> list[dict]:
        from mnp_story.cli import _progress, _setup_logging

        _setup_logging("WARNING", as_json=as_json)
        capsys.readouterr()
        for stage, detail in calls:
            _progress(stage, detail, costs)
        err = capsys.readouterr().err
        return [json.loads(line) for line in err.splitlines() if line.strip()]

    yield read
    # The event level outlives the test; leaving it on would leak progress
    # records into every later test that configures logging.
    from mnp_core.infra.logs import enable_events

    enable_events(False)


class TestTheEventStream:
    """`--log-json` has to carry progress, not only warnings.

    It did not: `on_progress` went to `console.print` and the logger saw
    nothing, so the one consumer the flag exists for could not follow a run
    without parsing Rich output (PRD 12.7, NFR19).
    """

    def test_progress_reaches_the_stream(self, stream) -> None:
        events = stream(True, ("bible", "world, cast, power system"))
        assert [e["event"] for e in events] == ["progress"]
        assert events[0]["stage"] == "bible"
        assert events[0]["detail"] == "world, cast, power system"

    def test_progress_carries_the_spend_so_far(self, stream) -> None:
        """The Run screen shows spend against the ceiling while a run goes
        (PRD 12.5). With spend only on `run.finish`, a supervisor saw
        nothing for forty minutes, or had to compute it — PRD 12.3's
        boundary violation."""
        from mnp_core.infra.costs import CostTracker
        from mnp_core.models.results import Usage

        costs = CostTracker(max_usd=10)
        costs.add(Usage(cost_usd=0.34, model="m"))
        costs.add_failure(None)
        (event,) = stream(True, ("outline", "arcs"), costs=costs)
        assert event["spent_usd"] == 0.34
        assert (event["calls"], event["failed_calls"], event["unknown_cost_calls"]) == (2, 1, 1)
        (bare,) = stream(True, ("bible", "no tracker"))
        assert "spent_usd" not in bare

    def test_the_stream_is_one_object_per_line(self, stream) -> None:
        """Newline-delimited, so a reader can act on a run in progress
        rather than waiting for the process to exit."""
        events = stream(True, ("bible", "a"), ("outline", "b"), ("chapter", "c"))
        assert [e["stage"] for e in events] == ["bible", "outline", "chapter"]

    def test_it_stays_quiet_without_the_flag(self, stream) -> None:
        """A terminal run must not grow a second copy of every line."""
        assert stream(False, ("bible", "world, cast, power system")) == []

    def test_reconfiguring_for_a_terminal_turns_events_back_off(self, stream) -> None:
        """The level outlives the call, so it is set both ways every time."""
        stream(True, ("bible", "on"))
        assert stream(False, ("bible", "off")) == []

    def test_run_start_counts_the_whole_story(self, tmp_path, monkeypatch) -> None:
        """`chapters` was one part's count, so a two-part run announced
        "generate 5 chapters" to its supervisor and then wrote ten."""
        from mnp_core.infra.errors import ConfigError
        from mnp_story.runner import StoryRunner

        seen: list[tuple[str, str, dict]] = []
        monkeypatch.setattr(
            "mnp_story.cli.emit",
            lambda event, message="", **fields: seen.append((event, message, fields)),
        )

        def stop(self, *a, **k):
            raise ConfigError("stopped before any paid call")

        monkeypatch.setattr(StoryRunner, "run", stop)
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        runner.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "--duration",
                "1h",
                "--parts",
                "2",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--yes",
            ],
        )
        _, message, fields = next(e for e in seen if e[0] == "run.start")
        assert fields["parts"] == 2
        assert fields["chapters"] == 2 * fields["chapters_per_part"]
        assert f"generate {fields['chapters']} chapters in 2 parts" in message

    def test_text_a_story_actually_contains_survives(self, stream) -> None:
        """Em dashes and curly quotes are in every chapter title.

        A logging call must never be the thing that fails a run, and an
        encoding error here would take out the supervisor, not just a line.
        """
        detail = "ch_01 — a dash and a curly ’quote’"  # noqa: RUF001 — the point
        events = stream(True, ("chapter", detail))
        assert events[0]["detail"] == detail
