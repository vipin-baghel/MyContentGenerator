"""Requests checked against `mnp-story schema --json`. PRD 3.5, 12.3, 12.6.

Against the real CLI's schema, so an option the CLI gains or loses changes
what these accept without a change to mnp-web — which is the property the
schema exists for.
"""

from __future__ import annotations

import json
import os

import pytest

from mnp_web.commands import (
    RequestError,
    Roots,
    build,
    build_free,
    command_spec,
    has_param,
    is_paid,
)


@pytest.fixture
def roots(tmp_path) -> Roots:
    stories = (tmp_path / "stories").resolve()
    workspace = (tmp_path / "ws").resolve()
    stories.mkdir()
    workspace.mkdir()
    return Roots(stories, workspace)


def problems(schema, command, options, roots, **kw) -> list[str]:
    with pytest.raises(RequestError) as caught:
        build(schema, command, options, roots=roots, **kw)
    assert caught.value.status == 422
    return caught.value.problems


class TestArgv:
    def test_options_become_flag_equals_value_in_schema_order(self, story_schema, roots):
        built = build(
            story_schema,
            "generate",
            {
                "max_cost": 12,
                "premise": "a courier finds a key",
                "output": "courier",
                "parts": 2,
                "no_audit": True,
                "no_name_gate": False,
            },
            roots=roots,
        )
        out = str(roots.stories_root / "courier")
        assert built.args == [
            "generate",
            "--premise=a courier finds a key",
            f"--output={out}",
            "--parts=2",
            "--no-audit",
            "--max-cost=12.0",
        ]
        assert built.bundle == roots.stories_root / "courier"
        assert built.options["output"] == out
        assert built.paid

    def test_a_premise_that_starts_with_a_dash_stays_a_value(self, story_schema, roots):
        built = build(story_schema, "outline", {"premise": "--force the door"}, roots=roots)
        assert "--premise=--force the door" in built.args
        assert "--force" not in built.args

    def test_positional_arguments_come_first(self, story_schema, roots):
        built = build(
            story_schema,
            "validate",
            {"bundle": "courier", "dry_run": True},
            roots=roots,
            managed={"as_json": True},
        )
        assert built.args == [
            "validate",
            str(roots.stories_root / "courier"),
            "--dry-run",
            "--json",
        ]

    def test_managed_options_are_added_only_where_the_command_has_them(
        self, story_schema, roots
    ):
        """--log-json goes to every command that takes it, and no other."""
        outline = build(
            story_schema, "outline", {"premise": "p"}, roots=roots, managed={"log_json": True}
        )
        estimate = build(story_schema, "estimate", {}, roots=roots, managed={"log_json": True})
        assert "--log-json" in outline.args
        assert "--log-json" not in estimate.args

    def test_blank_values_are_unset(self, story_schema, roots):
        built = build(
            story_schema, "estimate", {"effort": "", "model": None, "parts": ""}, roots=roots
        )
        assert built.args == ["estimate"]

    def test_form_strings_are_accepted_when_they_parse(self, story_schema, roots):
        built = build(
            story_schema,
            "generate",
            {"parts": "3", "max_cost": "7.5", "no_audit": "true", "premise": "p"},
            roots=roots,
        )
        assert "--parts=3" in built.args
        assert "--max-cost=7.5" in built.args
        assert "--no-audit" in built.args


class TestRefusals:
    def test_an_unknown_option_is_refused_with_a_suggestion(self, story_schema, roots):
        [problem] = problems(story_schema, "generate", {"premis": "x"}, roots)
        assert "no option 'premis'" in problem
        assert "did you mean 'premise'" in problem

    def test_an_unknown_command_is_refused(self, story_schema, roots):
        with pytest.raises(RequestError, match="UnknownCommand"):
            build(story_schema, "publish", {}, roots=roots)

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("parts", "abc"),
            ("parts", 2.5),
            ("parts", True),
            ("max_cost", "lots"),
            ("max_cost", float("inf")),
            ("no_audit", "maybe"),
            ("no_audit", 1.0),
            ("gate_failure", "shrug"),
            ("effort", "turbo"),
            ("premise", 42),
            ("premise", "a\x00b"),
        ],
    )
    def test_a_mistyped_value_is_refused(self, story_schema, roots, name, value):
        [problem] = problems(story_schema, "generate", {name: value}, roots)
        assert problem

    @pytest.mark.parametrize("name", ["yes", "log_json", "as_json"])
    def test_what_mnp_web_sets_a_request_may_not(self, story_schema, roots, name):
        """There is no web equivalent of --yes (PRD 12.6)."""
        [problem] = problems(story_schema, "generate", {name: True}, roots)
        assert "set by mnp-web" in problem

    def test_a_required_argument_is_required(self, story_schema, roots):
        [problem] = problems(story_schema, "validate", {}, roots)
        assert "needs bundle" in problem

    def test_a_disabled_provider_is_refused_with_its_reason(self, refusing_schema, roots):
        [problem] = problems(refusing_schema, "generate", {"provider": "anthropic"}, roots)
        assert "disabled" in problem
        assert "refused for this test" in problem

    def test_the_anthropic_provider_is_accepted(self, story_schema, roots):
        built = build(
            story_schema,
            "generate",
            {"premise": "a courier finds a key", "output": "courier", "provider": "anthropic"},
            roots=roots,
        )
        assert "--provider=anthropic" in built.args

    def test_every_problem_is_reported_at_once(self, story_schema, roots):
        found = problems(story_schema, "generate", {"parts": "x", "bogus": 1}, roots)
        assert len(found) == 2


class TestPaths:
    """PRD 3.5: resolved under the stories root, or rejected — never clamped."""

    @pytest.mark.parametrize(
        "given",
        ["../outside", "a/../../outside", "..\\..\\outside" if os.name == "nt" else "../../x"],
    )
    def test_an_escaping_output_is_rejected(self, story_schema, roots, given):
        [problem] = problems(story_schema, "generate", {"output": given}, roots)
        assert "outside" in problem
        assert not (roots.stories_root.parent / "outside").exists()

    def test_an_absolute_output_elsewhere_is_rejected(self, story_schema, roots, tmp_path):
        [problem] = problems(
            story_schema, "outline", {"output": str(tmp_path / "elsewhere")}, roots
        )
        assert "outside" in problem

    def test_an_absolute_output_inside_is_accepted(self, story_schema, roots):
        target = roots.stories_root / "deep" / "x"
        built = build(story_schema, "outline", {"output": str(target)}, roots=roots)
        assert built.bundle == target

    def test_the_root_itself_is_not_a_bundle(self, story_schema, roots):
        [problem] = problems(
            story_schema, "validate", {"bundle": str(roots.stories_root)}, roots
        )
        assert "stories root itself" in problem

    def test_a_bundle_in_the_workspace_is_rejected(self, story_schema, roots):
        """Only a config-like input may live in the workspace; bundles may not."""
        [problem] = problems(
            story_schema, "validate", {"bundle": str(roots.workspace / "b")}, roots
        )
        assert "outside" in problem

    def test_other_paths_may_be_in_the_workspace(self, story_schema, roots):
        config = roots.workspace / "run.yaml"
        built = build(
            story_schema, "generate", {"config": str(config), "premise": "p"}, roots=roots
        )
        assert f"--config={config}" in built.args

    def test_other_paths_may_not_be_anywhere(self, story_schema, roots, tmp_path):
        [problem] = problems(
            story_schema, "generate", {"premise_file": str(tmp_path / "p.txt")}, roots
        )
        assert "outside" in problem


class TestTheSchemaDecides:
    def test_cost_comes_from_the_schema(self, story_schema):
        assert not is_paid(command_spec(story_schema, "estimate"), {})
        assert is_paid(command_spec(story_schema, "outline"), {})
        generate = command_spec(story_schema, "generate")
        assert is_paid(generate, {})
        assert not is_paid(generate, {"dry_run": True})

    def test_parameters_come_from_the_schema(self, story_schema):
        assert has_param(command_spec(story_schema, "generate"), "resume")
        assert not has_param(command_spec(story_schema, "outline"), "resume")


class TestBuildFree:
    """What the web runs without a confirmation must be free as built, not as
    intended: a managed `--dry-run` is dropped for a command without one."""

    def test_a_dry_run_is_free(self, story_schema, roots):
        built = build_free(
            story_schema,
            "outline",
            {"premise": "p"},
            roots=roots,
            managed={"dry_run": True, "as_json": True},
        )
        assert "--dry-run" in built.args and not built.paid

    def test_a_command_without_a_dry_run_is_refused_not_run(self, story_schema, roots):
        """An mnp-story from before `outline --dry-run`: the same request
        would be the paid outline itself."""
        schema = json.loads(json.dumps(story_schema))
        spec = command_spec(schema, "outline")
        spec["params"] = [p for p in spec["params"] if p["name"] != "dry_run"]
        spec["cost"] = "paid"
        with pytest.raises(RequestError) as caught:
            build_free(
                schema,
                "outline",
                {"premise": "p"},
                roots=roots,
                managed={"dry_run": True, "as_json": True},
            )
        assert caught.value.error == "NotFree"
        assert "has no free --dry-run" in caught.value.detail

    def test_a_paid_command_is_refused(self, story_schema, roots):
        with pytest.raises(RequestError, match="would spend money"):
            build_free(story_schema, "audit", {"bundle": "b"}, roots=roots)
