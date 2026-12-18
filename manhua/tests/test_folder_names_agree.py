"""mnp-story and mnp-web refuse the same output folder names.

Both check that a bundle folder is a name every platform can create: the CLI
in its free pre-flight (`cli._name_problem`, for each component), the web
before it passes a path on (`commands.name_problem`). The web's list was the
longer one — the console handles and the superscript ports — so a name it
refused, the CLI run from a shell accepted. This holds the two to one answer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mnp_story.cli import _folder_problem, _name_problem
from mnp_web.commands import name_problem

NAMES = [
    # accepted
    "saga",
    "saga.v2",
    "night-market_03",
    "con_artist",
    "nulled",
    "com10",
    " leading space",
    # device names, bare and with an extension
    "nul",
    "NUL",
    "con.txt",
    "Aux.tar.gz",
    "com1",
    "LPT9.log",
    "conin$",
    "CONOUT$",
    "com¹",
    "LPT³.txt",
    "nul .txt",
    # trailing dot or space
    "draft.",
    "draft..",
    "draft ",
    # characters Windows refuses
    "a?b",
    "a:b",
    "a|b",
    "a*b",
    'a"b',
    "a<b>",
    "tab\there",
]


@pytest.mark.parametrize("name", NAMES, ids=repr)
def test_both_give_the_same_answer(name) -> None:
    cli_refuses = bool(_name_problem(name))
    web_refuses = name_problem(name) is not None
    assert cli_refuses == web_refuses, (
        f"{name!r}: mnp-story {'refuses' if cli_refuses else 'accepts'}, "
        f"mnp-web {'refuses' if web_refuses else 'accepts'}"
    )


@pytest.mark.parametrize("name", ["conin$", "CONOUT$", "com¹", "lpt².txt"])
def test_the_cli_refuses_the_devices_the_web_did(name) -> None:
    assert "device" in _folder_problem(Path("stories") / name)
