"""A problem text is redacted before it is cut, and a contract error never
echoes the input (web-3).

The templates redact whole secrets, but several problem strings were cut to
length first: a password pasted into `plan.json`'s `parts` showed its first
eleven characters on the Library. Worse, `load_bundle` built its error from
`str(ValidationError)`, which quotes a long value cut in the middle — the
last nineteen characters of a key pasted into a premise, on the Library and
in the CLI's log alike, where no redactor recognises half a secret.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.test_web_screens import single

from mnp_core.infra.errors import BundleError
from mnp_core.infra.redaction import Redactor
from mnp_core.models.bundle import load_bundle
from mnp_web.library import Library

SECRET = "Tr0ub4dor-and-3-horses-XYZ-7781"


def fragments(text: str, n: int = 6) -> list[str]:
    """Every piece of the secret `n` characters or longer that `text` holds."""
    return [SECRET[i : i + n] for i in range(len(SECRET) - n + 1) if SECRET[i : i + n] in text]


@pytest.fixture
def library(tmp_path) -> Library:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return Library(root, redactor=Redactor([SECRET]))


def test_a_value_in_plan_json_is_redacted_before_it_is_shortened(library):
    folder = library.root / "draft"
    folder.mkdir()
    (folder / "story_bible.json").write_text(json.dumps({"title": "A Draft"}), encoding="utf-8")
    (folder / "plan.json").write_text(
        json.dumps({"premise": "p", "parts": "three, see note " + "x" * 30 + " " + SECRET}),
        encoding="utf-8",
    )
    problems = " ".join(library.story(folder).problems)
    assert "plan.json: parts is" in problems
    assert fragments(problems) == []


def over_long_premise(folder: Path) -> None:
    script = json.loads((folder / "script.json").read_text(encoding="utf-8"))
    script["premise"] = (
        "A lamplighter story. " + "Not a word of this matters. " * 20 + SECRET + " end"
    )
    (folder / "script.json").write_text(json.dumps(script), encoding="utf-8")


def test_the_library_names_a_contract_failure_without_its_input(library):
    folder = single(library.root, "solo")
    over_long_premise(folder)
    info = library.story(folder)
    problems = " ".join(p for b in info.bundles for p in b.problems) + " ".join(info.problems)
    assert "failed contract validation" in problems
    assert "premise" in problems
    assert fragments(problems) == []


def test_load_bundle_never_quotes_the_input(tmp_path):
    folder = single(tmp_path, "solo")
    over_long_premise(folder)
    with pytest.raises(BundleError) as refused:
        load_bundle(folder, require_validated=False)
    message = str(refused.value)
    assert "premise" in message and "500" in message
    assert fragments(message) == []


def test_validate_says_it_the_same_way(tmp_path):
    from typer.testing import CliRunner

    from mnp_story.cli import app

    folder = single(tmp_path, "solo")
    over_long_premise(folder)
    result = CliRunner().invoke(app, ["validate", str(folder), "--json", "--dry-run"])
    assert result.exit_code != 0
    assert fragments(result.output) == []
