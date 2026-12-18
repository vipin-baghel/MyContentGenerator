"""A screen given a bad query value answers with a page, the API with JSON. PRD 12.5, 12.6.

`/story/x?part=0` showed the operator FastAPI's JSON. A screen now answers
with an HTML page that says what was wrong; `/api/...` keeps the JSON a
program reads. Neither echoes the value it refused.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from tests.test_web_screens import InProcessCLI, single, words

from mnp_web.app import create_app
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"
#: Shaped like a key, so the redactor would catch it if it were printed;
#: asserted absent from the answer either way.
PLANTED = "sk-ant-api03-PLANTEDvalue0000000000000000000000000000"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


@pytest.fixture
def client(tmp_path, story_schema) -> TestClient:
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    single(stories)
    app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
    app.state.story_cli = InProcessCLI(story_schema)
    return TestClient(app, base_url=BASE)


@pytest.mark.parametrize("value", ["0", "100", "two", PLANTED])
def test_a_story_screen_part_out_of_range_is_a_page(client, value):
    response = client.get(f"/story/solo?part={value}")
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    text = words(response)
    assert "This address could not be read" in text
    assert "part" in text
    assert "Back to the Library" in text
    assert PLANTED not in response.text
    assert '"error"' not in response.text


def test_the_page_carries_the_anti_framing_headers(client):
    response = client.get("/story/solo?part=0")
    assert response.headers["x-frame-options"] == "DENY"


def test_the_api_still_answers_in_json(client):
    response = client.get(f"/api/runs?limit={PLANTED}")
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "InvalidRequest"
    assert any("limit" in p for p in body["problems"])
    assert PLANTED not in response.text
