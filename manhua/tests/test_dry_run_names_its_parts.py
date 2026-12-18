"""The pre-flight names the part folders a run writes, and the ones it keeps.

`generate --dry-run`'s `writes` joined `<bundle>/part_NN/`, and the web's
review showed the placeholder as it was: "courier_of_secrets/part_NN". It now
lists each part folder the run writes — through `--through-part`, less the
parts an earlier call gated — and, under `keeps`, the written parts a resume
leaves exactly as they are, in both renderings and on the review.
"""

from __future__ import annotations

import json

import pytest
from tests.test_cli_json import dry_run
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate, ran


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def _tail(paths: list[str]) -> list[str]:
    return [p.replace("\\", "/").rsplit("/out/", 1)[-1] for p in paths]


class TestANewRun:
    def test_every_part_folder_by_name(self, tmp_path, names) -> None:
        payload = json.loads(dry_run(tmp_path, names, "--parts", "3", "--json").stdout)
        assert _tail(payload["writes"]) == ["part_01/", "part_02/", "part_03/", "story.json"]
        assert payload["keeps"] == []
        assert "part_NN" not in json.dumps(payload)

    def test_only_the_parts_it_buys(self, tmp_path, names) -> None:
        payload = json.loads(
            dry_run(tmp_path, names, "--parts", "3", "--through-part", "1", "--json").stdout
        )
        assert _tail(payload["writes"]) == ["part_01/", "story.json"]

    def test_the_human_rendering_names_them_too(self, tmp_path, names) -> None:
        out = " ".join(dry_run(tmp_path, names, "--parts", "2").output.split())
        assert "part_01/" in out and "part_02/" in out and "part_NN" not in out

    def test_a_single_video_is_its_folder(self, tmp_path, names) -> None:
        payload = json.loads(dry_run(tmp_path, names, "--json").stdout)
        assert payload["writes"] == [f"{tmp_path / 'out'}/"]
        assert payload["keeps"] == []


class TestBuyingTheNextPart:
    def test_it_writes_part_two_and_keeps_part_one(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "out"
        first = generate(
            monkeypatch, parts_provider(), out, names, "--through-part", "1", "--yes"
        )
        assert ran(first), first.output
        result = generate(
            monkeypatch, parts_provider(), out, names, "--resume", "--dry-run", "--json"
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert _tail(payload["writes"]) == ["part_02/", "story.json"]
        assert _tail(payload["keeps"]) == ["part_01/"]
        human = generate(monkeypatch, parts_provider(), out, names, "--resume", "--dry-run")
        text = " ".join(human.output.split())
        assert "keeps" in text and "left exactly as they are" in text
