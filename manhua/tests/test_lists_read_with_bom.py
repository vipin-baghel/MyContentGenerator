"""A list or premise saved with a byte-order mark reads as if it had none.

Notepad writes a UTF-8 BOM. Read as `utf-8` it stayed on the first line, so a
protected-names list lost its first entry — `character: <name>` there never
matched the prefix, and the name was checked as "\\ufeffcharacter: <name>",
which no script contains — and a `--premise-file` premise kept it, reached the
prompt, and made a resume from the same text refuse as a different premise.
Every list and the premise file are read as `utf-8-sig`.
"""

from __future__ import annotations

from mnp_core.infra.env import _parse
from mnp_story.gates import load_banned_phrases
from mnp_story.originality import ProtectedNames

BOM = "﻿"


def test_the_first_protected_name_survives_a_bom(tmp_path) -> None:
    names = tmp_path / "names.txt"
    names.write_text(f"{BOM}character: Vorran Keth\ntitle: Ashen Lantern\n", encoding="utf-8")
    loaded = ProtectedNames.load(names)
    assert loaded.entries == ("Vorran Keth", "Ashen Lantern")


def test_the_first_allowlisted_name_survives_a_bom(tmp_path) -> None:
    names = tmp_path / "names.txt"
    names.write_text("character: Vorran Keth\n", encoding="utf-8")
    allow = tmp_path / "allow.txt"
    allow.write_text(f"{BOM}character: Vorran Keth\n", encoding="utf-8")
    loaded = ProtectedNames.load(names, allowlist_path=allow)
    assert loaded.allowlist == ("Vorran Keth",)


def test_the_first_banned_phrase_survives_a_bom(tmp_path) -> None:
    phrases = tmp_path / "banned.txt"
    phrases.write_text(f"{BOM}a shiver ran down\nthe air grew thick\n", encoding="utf-8")
    assert load_banned_phrases(phrases) == ("a shiver ran down", "the air grew thick")


def test_the_first_env_key_survives_a_bom(tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"{BOM}MNP_TEST_KEY=value\n", encoding="utf-8")
    assert _parse(env) == {"MNP_TEST_KEY": "value"}


def test_a_premise_file_loses_its_bom(tmp_path) -> None:
    from mnp_story.cli import _read_premise

    premise = tmp_path / "premise.txt"
    premise.write_text(f"{BOM}A lamplighter who can snuff out memories\n", encoding="utf-8")
    assert _read_premise("", premise) == "A lamplighter who can snuff out memories"
