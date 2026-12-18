"""mnp-web application shell. PRD 12.2, 12.6, 12.9.

Route tests use FastAPI's TestClient. Nothing here starts a run or needs either
half installed.
"""

from __future__ import annotations

import base64
import os

import pytest
from fastapi.testclient import TestClient

from mnp_core.infra.errors import ConfigError
from mnp_web.app import create_app
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


#: The server answers loopback names only; TestClient's default is `testserver`.
BASE = "http://127.0.0.1:8080"


@pytest.fixture
def client(tmp_path) -> TestClient:
    return TestClient(create_app(load_settings(stories_root=tmp_path)), base_url=BASE)


def basic(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class TestShell:
    def test_the_landing_page_renders(self, client, tmp_path) -> None:
        response = client.get("/")
        assert response.status_code == 200
        assert "Library" in response.text
        assert str(tmp_path.resolve()) in response.text

    def test_health(self, client) -> None:
        assert client.get("/healthz").json()["status"] == "ok"

    def test_htmx_is_served_locally(self, client) -> None:
        """Vendored, so the UI works on localhost with no network."""
        assert client.get("/static/htmx.min.js").status_code == 200
        assert client.get("/static/sse.js").status_code == 200

    def test_no_generated_api_surface(self, client) -> None:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404

    def test_an_invalid_config_never_becomes_an_app(self, tmp_path) -> None:
        with pytest.raises(ConfigError):
            create_app(load_settings(stories_root=tmp_path / "missing"))


class TestSecrets:
    def test_a_key_is_never_shown(self, tmp_path, stub_program, monkeypatch) -> None:
        """PRD 12.6: report whether a provider can be used, never with what.
        Whether it can is mnp-story's answer (`providers --json`), not a
        variable in this server's environment."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-DO-NOT-RENDER")
        app = create_app(load_settings(stories_root=tmp_path), program=stub_program)
        page = TestClient(app, base_url=BASE).get("/settings").text
        assert "DO-NOT-RENDER" not in page
        assert "ANTHROPIC_API_KEY is set" not in page
        # The stub's mnp-story finds no credentials, whatever is set here.
        assert "no Claude API credentials were found" in page

    def test_the_backends_are_mnp_storys_answer(self, tmp_path, stub_program, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv(
            "MNP_STUB_PROVIDERS", '{"anthropic": {"ready": true, "detail": "creds found"}}'
        )
        app = create_app(load_settings(stories_root=tmp_path), program=stub_program)
        page = TestClient(app, base_url=BASE).get("/settings").text
        assert "creds found" in page and "ANTHROPIC_API_KEY is not set" not in page


class TestMissingHalves:
    def test_a_missing_program_is_a_status_not_an_error(self, client, monkeypatch) -> None:
        """NFR20: the Library and Settings are served with either half
        uninstalled; Settings says which is missing."""
        monkeypatch.setattr("mnp_web.routes.settings.find_program", lambda name: None)
        assert client.get("/").status_code == 200
        page = client.get("/settings")
        assert page.status_code == 200
        assert "not installed" in page.text

    @pytest.mark.skipif(os.name != "nt", reason="batch wrappers are a Windows lookup")
    def test_a_batch_wrapper_on_path_is_never_run(self, tmp_path, monkeypatch) -> None:
        """Windows runs a `.cmd` through cmd.exe, which would read the argv
        built from a request — a premise holding `" & ... "` — as a command
        line. Only an `.exe` is run."""
        from mnp_web.programs import find_program

        interpreter = tmp_path / "venv" / "python.exe"
        interpreter.parent.mkdir()
        on_path = tmp_path / "bin"
        on_path.mkdir()
        (on_path / "mnp-story.cmd").write_text("@echo off\r\n", encoding="ascii")
        monkeypatch.setattr("sys.executable", str(interpreter))
        monkeypatch.setenv("PATH", str(on_path))
        assert find_program("mnp-story") is None

        (on_path / "mnp-story.exe").write_bytes(b"")
        assert find_program("mnp-story") == on_path / "mnp-story.exe"


class TestAuth:
    @pytest.fixture
    def guarded(self, tmp_path, monkeypatch) -> TestClient:
        monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "s3cret")
        return TestClient(create_app(load_settings(stories_root=tmp_path)), base_url=BASE)

    def test_without_credentials_the_browser_is_asked(self, guarded) -> None:
        response = guarded.get("/")
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic")

    def test_wrong_credentials_are_refused(self, guarded) -> None:
        assert guarded.get("/", headers=basic("operator", "nope")).status_code == 401

    def test_malformed_credentials_are_refused(self, guarded) -> None:
        bad = {"Authorization": "Basic !!!not-base64!!!"}
        assert guarded.get("/", headers=bad).status_code == 401

    def test_right_credentials_pass(self, guarded) -> None:
        assert guarded.get("/", headers=basic("operator", "s3cret")).status_code == 200

    def test_static_files_are_guarded_too(self, guarded) -> None:
        assert guarded.get("/static/app.css").status_code == 401


class TestServeCommand:
    def test_serve_refuses_an_exposed_host_without_auth(self, tmp_path) -> None:
        """Exit 2 (ConfigError) before anything binds."""
        from typer.testing import CliRunner

        from mnp_web.cli import app

        result = CliRunner().invoke(
            app, ["serve", "--host", "0.0.0.0", "--stories-root", str(tmp_path)]
        )
        assert result.exit_code == 2
        assert "without authentication" in result.output
