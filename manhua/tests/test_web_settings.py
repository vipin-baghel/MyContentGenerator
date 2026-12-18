"""mnp-web settings. PRD 3.5 ("Web module"), 12.6.

The refusals here are the ones that stop a process holding API keys and able
to start billable runs from being reachable by anyone but its operator.
"""

from __future__ import annotations

import os

import pytest

from mnp_core.infra.errors import ConfigError
from mnp_web.settings import WebSettings, is_loopback, load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Settings read MNP_WEB_*; a developer's own shell must not leak in."""
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


class TestDefaults:
    def test_the_defaults_are_the_safe_ones(self) -> None:
        s = WebSettings()
        assert s.host == "127.0.0.1"
        assert s.max_concurrent_runs == 1
        assert s.require_max_cost is True
        assert not s.auth_enabled

    def test_paths_resolve_once_at_load(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        s = load_settings(stories_root="stories")
        assert s.stories_root == (tmp_path / "stories").resolve()
        assert s.workspace.is_absolute()

    def test_the_environment_is_read(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("MNP_WEB_PORT", "9123")
        assert load_settings(stories_root=tmp_path).port == 9123

    def test_a_flag_beats_the_environment(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("MNP_WEB_PORT", "9123")
        assert load_settings(port=9001, stories_root=tmp_path).port == 9001


class TestRefusals:
    def test_a_missing_stories_root_is_refused(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="stories_root"):
            load_settings(stories_root=tmp_path / "nope").check()

    def test_a_file_is_not_a_stories_root(self, tmp_path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("x", encoding="utf-8")
        with pytest.raises(ConfigError, match="stories_root"):
            load_settings(stories_root=f).check()

    def test_exposing_without_auth_aborts_at_startup(self, tmp_path) -> None:
        """PRD 12.9: a non-loopback host without authentication aborts."""
        with pytest.raises(ConfigError, match="without authentication"):
            load_settings(host="0.0.0.0", stories_root=tmp_path).check()

    def test_exposing_with_auth_is_allowed(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "s3cret")
        s = load_settings(host="0.0.0.0", stories_root=tmp_path)
        s.check()
        assert s.auth_enabled

    def test_an_empty_password_is_not_auth(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "")
        with pytest.raises(ConfigError, match="without authentication"):
            load_settings(host="192.168.1.20", stories_root=tmp_path).check()

    @pytest.mark.parametrize("runs", [0, 5])
    def test_concurrency_is_bounded(self, runs: int, tmp_path) -> None:
        """PRD 3.5: [1, 4]. A second concurrent run mostly doubles the bill."""
        with pytest.raises(ConfigError, match="max_concurrent_runs"):
            load_settings(max_concurrent_runs=runs, stories_root=tmp_path)

    def test_an_unknown_setting_is_refused(self, tmp_path) -> None:
        with pytest.raises(ConfigError):
            load_settings(stories_root=tmp_path, hots="0.0.0.0")


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.0.0.2", True),
        ("localhost", True),
        ("::1", True),
        ("[::1]", True),
        ("0.0.0.0", False),
        ("192.168.1.20", False),
        ("example.lan", False),
    ],
)
def test_loopback_detection(host: str, loopback: bool) -> None:
    assert is_loopback(host) is loopback
