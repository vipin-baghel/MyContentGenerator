"""No page of mnp-web can be framed by another site (clickjacking). PRD 12.6.

`CrossSiteGuard` refuses a request another site sends, but a page of this
server loaded in a hidden frame sends its own forms, same-origin, and passes
it: two clicks on a decoy stop a run or delete a preset. Every response —
pages, JSON, static files, errors, the guard's own refusals and auth's
challenge — tells the browser never to frame it.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from tests.test_web_hardening import routes

from mnp_web.app import FRAME_HEADERS, create_app
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def assert_unframeable(response) -> None:
    assert response.headers.get("x-frame-options") == "DENY", response.request.url
    assert response.headers.get("content-security-policy") == "frame-ancestors 'none'"


@pytest.fixture
def client(tmp_path):
    return TestClient(
        create_app(load_settings(stories_root=tmp_path, workspace=tmp_path / "ws")),
        base_url=BASE,
    )


def test_the_headers_are_the_two_a_browser_obeys():
    assert dict(FRAME_HEADERS) == {
        b"x-frame-options": b"DENY",
        b"content-security-policy": b"frame-ancestors 'none'",
    }


def test_every_page_route_and_file_carries_them(client):
    urls = [
        "/",
        "/new",
        "/runs",
        "/presets",
        "/healthz",
        "/static/app.css",
        "/static/run.js",
        "/story/nothing-here",
        "/runs/r_nope",
        "/api/runs",
        "/no-such-page",
    ]
    # Every GET route without a parameter, so one added later is covered —
    # through the included routers too, which `app.routes` alone does not
    # list in this FastAPI (`test_web_hardening.routes`). The routes with
    # parameters are covered there, filled in.
    for path, methods in routes(client.app):
        if "GET" in methods and "{" not in path:
            urls.append(path)
    for url in dict.fromkeys(urls):
        assert_unframeable(client.get(url))


def test_a_refusal_carries_them_too(client):
    """The guard's 403 and a JSON error are answers a frame could show."""
    refused = client.post("/runs/r_nope/stop", headers={"Sec-Fetch-Site": "cross-site"})
    assert refused.status_code == 403
    assert_unframeable(refused)
    rebound = TestClient(client.app, base_url="http://attacker.example")
    assert rebound.get("/").status_code == 403
    assert_unframeable(rebound.get("/"))
    assert_unframeable(client.post("/api/runs", json={"command": "generate", "nope": 1}))


def test_auth_s_challenge_carries_them(tmp_path):
    app = create_app(
        load_settings(
            stories_root=tmp_path, workspace=tmp_path / "ws", auth_password="correct-horse"
        )
    )
    challenge = TestClient(app, base_url=BASE).get("/")
    assert challenge.status_code == 401
    assert_unframeable(challenge)


def test_a_header_a_route_set_itself_is_not_doubled(client):
    response = client.get("/")
    assert response.headers.get_list("x-frame-options") == ["DENY"]
