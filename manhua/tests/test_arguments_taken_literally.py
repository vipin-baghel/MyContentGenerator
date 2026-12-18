"""Every console script takes its arguments exactly as it was given them.

On Windows Click expands `~`, `$VAR`, `${VAR}`, `%VAR%` and globs in
`sys.argv` unless told not to. A premise mentioning an environment variable
reached the model — and `script.json`, `story.json`, `plan.json` — with the
variable's value in it (a token, say), while the web's review and `argv.json`
showed the literal text: the premise that ran was not the premise reviewed.
No shell asked for any of it. Each entry point now turns it off, and the dry
run echoes the premise it received, so what ran can be compared with what was
sent.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import tomllib
import typer

REPO = Path(__file__).resolve().parents[2]
SOURCES = [
    REPO / "packages" / name / "src"
    for name in ("mnp-core", "mnp-story", "mnp-produce", "mnp-cli", "mnp-web")
]
SECRET = "expanded-value-7c1f"


def _console_scripts() -> list[tuple[str, str]]:
    found = []
    for pyproject in sorted((REPO / "packages").glob("mnp-*/pyproject.toml")):
        scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        for name, target in (scripts.get("project", {}).get("scripts") or {}).items():
            found.append((name, target))
    return found


@pytest.mark.parametrize(("name", "target"), _console_scripts())
def test_every_console_script_turns_expansion_off(name, target, monkeypatch) -> None:
    """Each `[project.scripts]` entry that exists is called with
    `windows_expand_args=False` — the console script calls the object
    directly, so the fix must be on the object, not in a `main()`."""
    module_name, _, attribute = target.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError:
        pytest.skip(f"{name}: {module_name} is not built yet")
    entry = getattr(module, attribute)
    seen: dict = {}

    class Command:
        def __call__(self, *args, **kwargs):
            seen.update(kwargs)
            return 0

    monkeypatch.setattr(typer.main, "get_command", lambda _app: Command())
    entry()
    assert seen.get("windows_expand_args") is False, name


def _story(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """The real console-script object, in a fresh interpreter, given `args`
    as a process is given them."""
    env = {
        **os.environ,
        "MNP_LITERAL_TEST": SECRET,
        "PYTHONPATH": os.pathsep.join(str(s) for s in SOURCES),
    }
    return subprocess.run(
        [sys.executable, "-c", "from mnp_story.cli import app; app()", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        env=env,
        timeout=180,
        check=False,
    )


PREMISES = [
    "A courier named $MNP_LITERAL_TEST crosses the harbour at dusk.",
    "A courier named ${MNP_LITERAL_TEST} crosses the harbour at dusk.",
    "A courier named %MNP_LITERAL_TEST% crosses the harbour at dusk.",
    "A courier from ~ crosses the harbour at dusk, carrying letters.",
    "A courier reads *.txt aloud as she crosses the harbour at dusk.",
]


@pytest.mark.parametrize("premise", PREMISES)
def test_a_premise_reaches_the_command_as_typed(premise, tmp_path) -> None:
    (tmp_path / "letters.txt").write_text("a file a glob would match", encoding="utf-8")
    names = tmp_path / "names.txt"
    names.write_text("title: Some Published Series\n", encoding="utf-8")
    result = _story(
        [
            "generate",
            "-p",
            premise,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            str(names),
            "--dry-run",
            "--json",
        ],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["premise"] == premise
    assert SECRET not in result.stdout
    assert "letters.txt" not in payload["premise"]


def test_the_outline_dry_run_echoes_it_too(tmp_path) -> None:
    names = tmp_path / "names.txt"
    names.write_text("title: Some Published Series\n", encoding="utf-8")
    premise = PREMISES[0]
    result = _story(
        [
            "outline",
            "-p",
            premise,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            str(names),
            "--dry-run",
            "--json",
        ],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["premise"] == premise


def test_the_human_dry_run_shows_the_premise_it_received(tmp_path) -> None:
    from typer.testing import CliRunner

    from mnp_story.cli import app

    names = tmp_path / "names.txt"
    names.write_text("title: Some Published Series\n", encoding="utf-8")
    premise = "A courier named [bold]$MNP_LITERAL_TEST[/bold] crosses the harbour."
    out = (
        CliRunner()
        .invoke(
            app,
            [
                "generate",
                "-p",
                premise,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--dry-run",
            ],
        )
        .output
    )
    assert premise in " ".join(out.split()), "markup in a premise is shown, not applied"
