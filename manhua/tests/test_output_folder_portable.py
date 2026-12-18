"""An output folder must be a name every system can create. NFR12.

Bundles move between machines. On Windows `mkdir nul` "succeeds" and creates
nothing, and `mkdir draft..` creates `draft`; the first file written inside
either fails — and nothing is written before the blueprint is paid for, so
the dry run's "output directory: passed" was followed by a lost $0.33 (or,
for an outline, $0.57). The pre-flight now refuses such a name, by name, for
free, on every system.

All offline.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mnp_story.cli import _folder_problem, app

cli = CliRunner()
PREMISE = "a weaver whose tapestries show the next morning"

REFUSED = [
    "nul",
    "NUL",
    "con.txt",
    "aux",
    "com1",
    "LPT9.old",
    "draft..",
    "draft.",
    "draft ",
    "a?b",
    "a|b",
    "a*b",
    "a<b",
    'a"b',
    "x\x01y",
    "\tlead",
]
ALLOWED = ["draft", "my story", "story.v2", "console", "com10", "nulled", "a.b.c", "part_01"]


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class TestTheRule:
    @pytest.mark.parametrize("name", REFUSED)
    def test_refused(self, tmp_path, name) -> None:
        assert _folder_problem(tmp_path / name)

    @pytest.mark.parametrize("name", ALLOWED)
    def test_allowed(self, tmp_path, name) -> None:
        assert _folder_problem(tmp_path / name) == ""

    def test_every_folder_it_would_create_is_checked(self, tmp_path) -> None:
        assert _folder_problem(tmp_path / "nul" / "story")

    def test_dot_and_dot_dot_are_navigation(self) -> None:
        assert _folder_problem(Path(".") / ".." / "stories" / "x") == ""


class TestThePreFlight:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    @pytest.mark.parametrize("name", ["nul", "draft..", "con.txt"])
    def test_refused_for_free_as_json(self, tmp_path, names, command, name) -> None:
        result = cli.invoke(
            app,
            [
                command,
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / name),
                "--protected-names",
                names,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        body = json.loads(result.stdout)
        assert body["error"] == "UsageError"
        assert name.strip() in body["detail"]

    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_an_ordinary_name_passes(self, tmp_path, names, command) -> None:
        result = cli.invoke(
            app,
            [
                command,
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "harbour story"),
                "--protected-names",
                names,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        assert "output directory" in json.loads(result.stdout)["checks"]

    def test_the_paid_run_buys_nothing(self, monkeypatch, tmp_path, names) -> None:
        from tests.test_parts import provider as parts_provider
        from tests.test_resume_scope import inject

        provider = parts_provider()
        inject(monkeypatch, provider)
        result = cli.invoke(
            app,
            ["outline", "-p", PREMISE, "-o", str(tmp_path / "nul"), "--protected-names", names],
        )
        assert result.exit_code == 2
        assert provider.calls == []
