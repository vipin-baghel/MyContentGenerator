"""`mnp-story schema` for a person carries what `schema --json` carries (PRD 12.7).

The human rendering printed the commands and their options and stopped: the
config keys, which of them are aliases and of what, which commands read each,
the defaults, the backends (and why one is disabled) and the known models were
in the payload alone.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import app

runner = CliRunner()


@pytest.fixture(scope="module")
def both() -> tuple[dict, str]:
    doc = json.loads(runner.invoke(app, ["schema", "--json"]).stdout)
    # Wide enough that no line wraps: a person's terminal may, a check must not.
    human = runner.invoke(app, ["schema"], env={"COLUMNS": "400"})
    assert human.exit_code == 0, human.output
    return doc, human.output


def test_every_config_key_and_what_it_is(both) -> None:
    doc, out = both
    for key in doc["config"]["keys"]:
        line = next((ln for ln in out.splitlines() if ln.strip().startswith(key["path"])), None)
        assert line is not None, f"{key['path']} is not listed"
        if key["alias_of"]:
            assert f"alias of {key['alias_of']}" in line
        if key["flag"]:
            assert key["flag"] in line
        for command in key["read_by"]:
            assert command in line


def test_the_config_flag_and_precedence(both) -> None:
    doc, out = both
    assert all(c in out for c in doc["config"]["read_by"])
    assert " > ".join(doc["config"]["precedence"]) in out


def test_the_defaults_providers_models_and_efforts(both) -> None:
    doc, out = both
    assert doc["defaults"]["model"] in out and doc["defaults"]["effort"] in out
    for provider in doc["providers"]:
        assert provider["name"] in out
        if provider["reason"]:
            assert provider["reason"][:40] in out
    for model in doc["known_models"]:
        assert model in out
    for level in doc["effort_levels"]:
        assert level in out


def test_help_text_is_not_eaten_as_markup(both) -> None:
    """`[default: the run's setting, else 0.07]` is not a Rich tag."""
    _, out = both
    assert "[default: the run's setting, else 0.07]" in out
