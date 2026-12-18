"""A preset the CLI refuses is named as the preset, not its temporary file. PRD 12.5.

A preset is checked by `generate --dry-run --config` on a pending file beside
the others, and the CLI names the file it refused: the editor showed
"...presets\\.pending-408a4bdce481.yaml.check: llm.max_cost: ...". It says
"this preset" instead, each of the file's problems on its own line, as the
New story form already says it for a pinned copy.
"""

from __future__ import annotations

import html
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap

from mnp_web import presets
from mnp_web.app import create_app
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


@pytest.fixture
def client(tmp_path, workspace, stub_program):
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def problems(response) -> list[str]:
    block = re.search(r'<div class="banner problem"[^>]*>(.*?)</div>', response.text, re.S)
    assert block is not None, response.text[:2000]
    items = re.findall(r"<li>(.*?)</li>", block.group(1), re.S)
    return [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", i)).split()) for i in items]


def assert_no_pending_path(response, workspace: Path) -> None:
    text = html.unescape(response.text)
    assert ".pending-" not in text
    assert ".yaml.check" not in text
    assert str(workspace) not in text
    assert workspace.as_posix() not in text


def test_one_problem_is_the_preset_s(client, workspace):
    response = client.post("/presets", data={"name": "bad", "llm.model": "a-refused-model"})
    assert response.status_code == 422
    assert "mnp-story refused this preset: the stub refuses this config" in problems(response)
    assert_no_pending_path(response, workspace)


def test_each_problem_of_the_file_is_its_own_line(client, workspace):
    response = client.post("/presets", data={"name": "typed", "llm.model": "badvalues"})
    assert response.status_code == 422
    lines = problems(response)
    assert (
        "mnp-story refused this preset: story.parts: Input should be a valid integer (got '3')"
        in lines
    )
    assert (
        "mnp-story refused this preset: llm.max_cost: Input should be a valid number "
        "(got 'five dollars')" in lines
    )
    assert_no_pending_path(response, workspace)


def test_an_edit_is_named_too(client, workspace):
    assert (
        client.post("/presets", data={"name": "keep", "llm.effort": "low"}).status_code == 200
    )
    response = client.post("/presets/keep", data={"llm.model": "badvalues"})
    assert response.status_code == 422
    assert_no_pending_path(response, workspace)


def test_a_path_named_mid_sentence_becomes_the_preset(tmp_path):
    pending = tmp_path / "presets" / ".pending-0123456789ab.yaml.check"
    detail = f"could not read {pending} as YAML"
    assert presets.refusal_lines(detail, pending, "night") == [
        "could not read the preset “night” as YAML"
    ]
    assert presets.refusal_lines("nothing about a file", pending, "night") == [
        "nothing about a file"
    ]
