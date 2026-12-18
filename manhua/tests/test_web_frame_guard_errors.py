"""A crash's 500 carries the framing headers too (web-4).

`FrameGuard` was added with `app.add_middleware`, but Starlette always puts
its ServerErrorMiddleware outside every user middleware, and an unhandled
exception's 500 is sent through that outer layer: it went out with neither
`X-Frame-Options` nor `frame-ancestors`, though the contract says every
response carries them. The guard now wraps the whole stack.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from mnp_web.app import create_app
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def test_an_unhandled_exception_is_still_unframeable(tmp_path, monkeypatch):
    app = create_app(load_settings(stories_root=tmp_path, workspace=tmp_path / "ws"))

    def broken(*_a, **_k):
        raise RuntimeError("a template or filesystem error")

    monkeypatch.setattr(app.state.library, "stories", broken)
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    response = client.get("/")
    assert response.status_code == 500
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("content-security-policy") == "frame-ancestors 'none'"


def test_a_header_is_never_doubled(tmp_path):
    client = TestClient(
        create_app(load_settings(stories_root=tmp_path, workspace=tmp_path / "ws")),
        base_url=BASE,
    )
    response = client.get("/healthz")
    assert response.headers.get_list("x-frame-options") == ["DENY"]
